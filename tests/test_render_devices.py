import json
import shlex
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from berd.blender_executable import why_it_cannot_draw
from berd.core.job import (
    NO_GPU,
    Chunk,
    JobSpec,
    RenderedOn,
    devices_prefix,
    frame_key,
    frames_prefix,
    rendered_on,
    spec_key,
)
from berd.core.job import Device as RecordedDevice
from berd.core.local_storage import LocalFolderStorage
from berd.core.storage import Storage
from berd.worker.render_chunk import (
    RENDER_SCRIPT,
    RenderError,
    render_chunk,
    scene_key,
)

JOB_ID = "3f9a1c0b77e2"
SNAPSHOT_ID = "launch-20261125"
BLENDER_TIMEOUT_SECONDS = 120
FAKED_DEVICES = Path(__file__).resolve().parent / "blender_scripts" / "faked_devices"
MACHINE_VARIABLE = "BERD_TEST_MACHINE"
METAL_GPU = ("Metal GPU of the tests", "METAL", "METAL_GPU of the tests")
OPTIX_GPU = ("NVIDIA GPU of the tests", "OPTIX", "CUDA_GPU of the tests_OptiX")
CUDA_GPU = ("NVIDIA GPU of the tests", "CUDA", "CUDA_GPU of the tests")
SECOND_OPTIX_GPU = (
    "Second NVIDIA GPU of the tests",
    "OPTIX",
    "CUDA_second GPU of the tests_OptiX",
)
CPU = ("CPU of the tests", "CPU", "CPU")
NEW_ON_LINUX = {"compute_device_type": "NONE", "devices": []}
NEW_ON_A_MAC = {"compute_device_type": "METAL", "devices": []}
CUDA_IN_USE = {"compute_device_type": "CUDA", "devices": [[*CUDA_GPU, True]]}
OPTIX_SWITCHED_OFF = {
    "compute_device_type": "OPTIX",
    "devices": [[*OPTIX_GPU, False], [*SECOND_OPTIX_GPU, False]],
}
SET_THE_ENGINE = """
import sys

import bpy

*_, engine, path = sys.argv
bpy.context.scene.render.engine = engine
bpy.ops.wm.save_as_mainfile(filepath=path)
"""
SET_EEVEE_AND_ITS_SAMPLES = """
import sys

import bpy

*_, samples, path = sys.argv
bpy.context.scene.render.engine = "BLENDER_EEVEE"
bpy.context.scene.eevee.taa_render_samples = int(samples)
bpy.ops.wm.save_as_mainfile(filepath=path)
"""
MODAL_CARD_WITH_OPENGL = "NVIDIA RTX PRO 6000 Blackwell Server Edition/PCIe/SSE2"
MODAL_CARD_WITH_VULKAN = "NVIDIA RTX PRO 6000 Blackwell Server Edition"
MODAL_SOFTWARE = "llvmpipe (LLVM 19.1.7, 256 bits)"
DRAWN_WITH = "drawn-with "
SAY_WHAT_DRAWS_A_FRAME = f"""
import json

import bpy
from gpu import platform

bpy.ops.render.render()
drawn_with = [
    platform.device_type_get(),
    platform.backend_type_get(),
    platform.renderer_get(),
]
print("{DRAWN_WITH}" + json.dumps(drawn_with), flush=True)
"""
ASK_WHAT_DREW_BEFORE_ANYTHING_DID = f"""
import runpy

of_the_worker = runpy.run_path({str(RENDER_SCRIPT)!r})
print("{DRAWN_WITH}" + repr(of_the_worker["drawing_device"]()), flush=True)
"""
COMPOSITE_ON_THE_GPU = """
import sys

import bpy

scene = bpy.context.scene
tree = bpy.data.node_groups.new("composite", "CompositorNodeTree")
tree.interface.new_socket("Image", in_out="OUTPUT", socket_type="NodeSocketColor")
layers = tree.nodes.new("CompositorNodeRLayers")
blur = tree.nodes.new("CompositorNodeBlur")
output = tree.nodes.new("NodeGroupOutput")
tree.links.new(layers.outputs["Image"], blur.inputs["Image"])
tree.links.new(blur.outputs["Image"], output.inputs["Image"])
scene.compositing_node_group = tree
scene.render.compositor_device = "GPU"
bpy.ops.wm.save_as_mainfile(filepath=sys.argv[-1])
"""
LIST_THE_GPUS_AND_SAVE = """
import bpy

bpy.context.preferences.addons["cycles"].preferences.refresh_devices()
bpy.ops.wm.save_userpref()
"""

OF_THE_SCENE = ("scene_device", "denoises_on_the_gpu")
SET_THE_DENOISER = """
import sys

import bpy

*_, on_the_gpu, path = sys.argv
bpy.context.scene.cycles.denoising_use_gpu = on_the_gpu == "on-the-gpu"
bpy.ops.wm.save_as_mainfile(filepath=path)
"""

Device = tuple[str, str, str]
Preferences = dict[str, Any]


@dataclass(frozen=True)
class Machine:
    blender: Path
    settings: Path
    seen: Path

    def renders(self) -> list[dict[str, Any]]:
        if not self.seen.exists():
            return []
        return [json.loads(render) for render in self.seen.read_text().splitlines()]

    def given_to_cycles(self) -> list[dict[str, Any]]:
        return [
            {name: held for name, held in render.items() if name not in OF_THE_SCENE}
            for render in self.renders()
        ]

    def scene_devices(self) -> list[str]:
        return [render["scene_device"] for render in self.renders()]

    def denoises_on_the_gpu(self) -> list[bool]:
        return [render["denoises_on_the_gpu"] for render in self.renders()]


def used(device: Device) -> list[str | bool]:
    return [*device[:2], True]


def unused(device: Device) -> list[str | bool]:
    return [*device[:2], False]


@pytest.fixture
def machine(blender: Path, tmp_path: Path) -> Callable[..., Machine]:
    def machine_with(
        *gpus: Device, preferences: Preferences, draws_with: Device | None = None
    ) -> Machine:
        settings, seen = tmp_path / "settings", tmp_path / "seen.jsonl"
        described = {"gpus": gpus, "preferences": preferences, "seen": str(seen)}
        if draws_with:
            described["draws_with"] = draws_with
        variables = {
            "BLENDER_SYSTEM_SCRIPTS": str(FAKED_DEVICES),
            "BLENDER_USER_RESOURCES": str(settings),
            MACHINE_VARIABLE: json.dumps(described),
        }
        exports = "".join(
            f"export {name}={shlex.quote(value)}\n" for name, value in variables.items()
        )
        stand_in = tmp_path / "blender-of-the-machine"
        stand_in.write_text(
            f'#!/bin/sh\n{exports}exec {shlex.quote(str(blender))} "$@"\n'
        )
        stand_in.chmod(0o755)
        settings.mkdir()
        return Machine(stand_in, settings, seen)

    return machine_with


@pytest.fixture(
    params=[NEW_ON_LINUX, NEW_ON_A_MAC],
    ids=["no-backend-as-new-on-linux", "metal-as-new-on-a-mac"],
)
def new_preferences(request: pytest.FixtureRequest) -> Preferences:
    return request.param


@pytest.fixture
def storage(tmp_path: Path, gpu_scene_file: Path, blender_version: str) -> Storage:
    storage = LocalFolderStorage(tmp_path / "storage")
    storage.put_file(scene_key(SNAPSHOT_ID), gpu_scene_file)
    spec = JobSpec(
        snapshot_id=SNAPSHOT_ID,
        blender_version=blender_version,
        frame_start=1,
        frame_end=4,
        frame_rate=24,
    )
    storage.put(spec_key(JOB_ID), spec.to_json().encode())
    return storage


def changed_by(
    blender: Path, scene: Path, script: str, changed: Path, *arguments: str
) -> Path:
    subprocess.run(
        [
            blender,
            "--background",
            scene,
            "--python-exit-code",
            "1",
            "--python-expr",
            script,
            "--",
            *arguments,
            changed,
        ],
        check=True,
        capture_output=True,
        timeout=BLENDER_TIMEOUT_SECONDS,
    )
    return changed


@pytest.fixture(scope="module")
def workbench_scene(
    blender: Path, scene_file: Path, tmp_path_factory: pytest.TempPathFactory
) -> Path:
    drawn = tmp_path_factory.mktemp("workbench") / "scene.blend"
    return changed_by(blender, scene_file, SET_THE_ENGINE, drawn, "BLENDER_WORKBENCH")


@pytest.fixture(scope="module")
def draws_here(blender: Path, workbench_scene: Path) -> RecordedDevice:
    """What the Blender of this machine says it drew a frame with, asked by itself."""
    cannot_draw = why_it_cannot_draw(blender)
    if cannot_draw:
        pytest.skip(f"Blender cannot draw a frame here: {cannot_draw}")
    said = subprocess.run(
        [
            blender,
            "--background",
            workbench_scene,
            "--python-exit-code",
            "1",
            "--python-expr",
            SAY_WHAT_DRAWS_A_FRAME,
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=BLENDER_TIMEOUT_SECONDS,
    ).stdout
    kind, backend, name = json.loads(said.partition(DRAWN_WITH)[2].splitlines()[0])
    return RecordedDevice("CPU" if kind == "SOFTWARE" else backend, name)


def device_records(storage: Storage) -> list[RenderedOn]:
    records = [stored.key for stored in storage.list(devices_prefix(JOB_ID))]
    return rendered_on(JOB_ID, records, storage.get)


def stored_for_the_job(storage: Storage) -> list[str]:
    job = [*storage.list(frames_prefix(JOB_ID)), *storage.list(devices_prefix(JOB_ID))]
    return [stored.key for stored in job]


def files_in(folder: Path) -> dict[Path, tuple[bytes, int]]:
    return {
        path: (path.read_bytes(), path.stat().st_mtime_ns)
        for path in folder.rglob("*")
        if path.is_file()
    }


def test_gpu_of_a_mac_that_no_preferences_list_yet_is_listed_and_used(
    storage: Storage, machine: Callable[..., Machine]
) -> None:
    mac = machine(METAL_GPU, preferences=NEW_ON_A_MAC)

    render_chunk(storage, JOB_ID, Chunk(1, 2), blender=mac.blender)

    given = {
        "compute_device_type": "METAL",
        "devices": [used(METAL_GPU), unused(CPU)],
        "asked_for": ["METAL"],
    }
    assert mac.given_to_cycles() == [given, given]


def test_gpu_of_a_mac_is_used_with_metal_where_the_preferences_select_no_backend(
    storage: Storage, machine: Callable[..., Machine]
) -> None:
    mac = machine(METAL_GPU, preferences=NEW_ON_LINUX)

    render_chunk(storage, JOB_ID, Chunk(1, 1), blender=mac.blender)

    (given,) = mac.given_to_cycles()
    assert given["compute_device_type"] == "METAL"
    assert given["devices"] == [unused(CPU), used(METAL_GPU)]


def test_nvidia_gpu_is_used_with_optix_where_optix_lists_it(
    storage: Storage, machine: Callable[..., Machine], new_preferences: Preferences
) -> None:
    nvidia = machine(CUDA_GPU, OPTIX_GPU, preferences=new_preferences)

    render_chunk(storage, JOB_ID, Chunk(1, 1), blender=nvidia.blender)

    (given,) = nvidia.given_to_cycles()
    assert given["compute_device_type"] == "OPTIX"
    assert given["devices"] == [unused(CPU), used(OPTIX_GPU)]
    assert "CUDA" not in given["asked_for"]


def test_nvidia_gpu_is_used_with_cuda_where_optix_lists_none(
    storage: Storage, machine: Callable[..., Machine], new_preferences: Preferences
) -> None:
    nvidia = machine(CUDA_GPU, preferences=new_preferences)

    render_chunk(storage, JOB_ID, Chunk(1, 1), blender=nvidia.blender)

    (given,) = nvidia.given_to_cycles()
    assert given["compute_device_type"] == "CUDA"
    assert given["devices"] == [unused(CPU), used(CUDA_GPU)]


def test_gpu_scene_renders_on_the_cpu_of_a_machine_without_a_gpu_and_says_so(
    storage: Storage, machine: Callable[..., Machine], new_preferences: Preferences
) -> None:
    without_a_gpu = machine(preferences=new_preferences)

    rendered = render_chunk(storage, JOB_ID, Chunk(1, 2), blender=without_a_gpu.blender)

    assert rendered == [1, 2]
    (record,) = device_records(storage)
    (device,) = record.devices
    assert device.type == "CPU"
    assert record == RenderedOn(1, 2, "GPU", [device], NO_GPU)
    (given, _) = without_a_gpu.given_to_cycles()
    assert given["compute_device_type"] == new_preferences["compute_device_type"]
    assert given["devices"] == [unused(CPU)]


def test_record_tells_what_cycles_rendered_on_and_not_what_was_enabled(
    storage: Storage, machine: Callable[..., Machine], new_preferences: Preferences
) -> None:
    lists_a_gpu_cycles_does_not_find = machine(OPTIX_GPU, preferences=new_preferences)

    render_chunk(
        storage, JOB_ID, Chunk(1, 1), blender=lists_a_gpu_cycles_does_not_find.blender
    )

    (given,) = lists_a_gpu_cycles_does_not_find.given_to_cycles()
    assert given["devices"] == [unused(CPU), used(OPTIX_GPU)]
    (record,) = device_records(storage)
    assert [device.type for device in record.devices] == ["CPU"]
    assert record.note == NO_GPU


def test_scene_on_the_cpu_leaves_the_preferences_alone_and_lists_no_device(
    storage: Storage,
    scene_file: Path,
    machine: Callable[..., Machine],
    new_preferences: Preferences,
) -> None:
    storage.put_file(scene_key(SNAPSHOT_ID), scene_file)
    with_gpus = machine(METAL_GPU, CUDA_GPU, OPTIX_GPU, preferences=new_preferences)

    render_chunk(storage, JOB_ID, Chunk(1, 1), blender=with_gpus.blender)

    assert with_gpus.given_to_cycles() == [{**new_preferences, "asked_for": []}]
    (record,) = device_records(storage)
    assert (record.scene_device, record.note) == ("CPU", None)


def test_gpu_the_preferences_use_already_stays_as_the_user_set_it(
    storage: Storage, machine: Callable[..., Machine]
) -> None:
    nvidia = machine(CUDA_GPU, OPTIX_GPU, preferences=CUDA_IN_USE)

    render_chunk(storage, JOB_ID, Chunk(1, 1), blender=nvidia.blender)

    assert nvidia.given_to_cycles() == [
        {
            "compute_device_type": "CUDA",
            "devices": [used(CUDA_GPU), unused(CPU)],
            "asked_for": ["CUDA"],
        }
    ]


def test_gpus_the_preferences_switched_off_are_used_and_the_cpu_stays_as_it_was(
    storage: Storage, machine: Callable[..., Machine]
) -> None:
    switched_off = {
        "compute_device_type": "OPTIX",
        "devices": [[*OPTIX_GPU, False], [*SECOND_OPTIX_GPU, False], [*CPU, True]],
    }
    nvidia = machine(CUDA_GPU, OPTIX_GPU, SECOND_OPTIX_GPU, preferences=switched_off)

    render_chunk(storage, JOB_ID, Chunk(1, 1), blender=nvidia.blender)

    (given,) = nvidia.given_to_cycles()
    assert given["compute_device_type"] == "OPTIX"
    assert given["devices"] == [used(OPTIX_GPU), used(SECOND_OPTIX_GPU), used(CPU)]


def test_job_leaves_new_preferences_without_a_file(
    storage: Storage, machine: Callable[..., Machine], new_preferences: Preferences
) -> None:
    nvidia = machine(CUDA_GPU, OPTIX_GPU, preferences=new_preferences)

    render_chunk(storage, JOB_ID, Chunk(1, 2), blender=nvidia.blender)

    assert nvidia.given_to_cycles()[0]["compute_device_type"] == "OPTIX"
    assert files_in(nvidia.settings) == {}


def test_job_leaves_the_saved_preferences_of_the_user_as_they_are(
    storage: Storage, machine: Callable[..., Machine], new_preferences: Preferences
) -> None:
    nvidia = machine(CUDA_GPU, OPTIX_GPU, preferences=new_preferences)
    subprocess.run(
        [nvidia.blender, "--background", "--python-expr", LIST_THE_GPUS_AND_SAVE],
        check=True,
        capture_output=True,
        timeout=BLENDER_TIMEOUT_SECONDS,
    )
    saved = files_in(nvidia.settings)

    render_chunk(storage, JOB_ID, Chunk(1, 2), blender=nvidia.blender)

    (given, _) = nvidia.given_to_cycles()
    assert given["compute_device_type"] == "OPTIX"
    assert [path.name for path in saved] == ["userpref.blend"]
    assert files_in(nvidia.settings) == saved


@pytest.mark.parametrize(
    "preferences",
    [NEW_ON_LINUX, NEW_ON_A_MAC, CUDA_IN_USE, OPTIX_SWITCHED_OFF],
    ids=[
        "no-backend-as-new-on-linux",
        "metal-as-new-on-a-mac",
        "cuda-in-use",
        "optix-switched-off",
    ],
)
def test_job_with_a_gpu_takes_every_optix_gpu_whatever_the_preferences_use(
    storage: Storage, machine: Callable[..., Machine], preferences: Preferences
) -> None:
    nvidia = machine(CUDA_GPU, OPTIX_GPU, SECOND_OPTIX_GPU, preferences=preferences)

    with pytest.raises(RenderError):
        render_chunk(
            storage, JOB_ID, Chunk(1, 1), blender=nvidia.blender, gpu_backend="OPTIX"
        )

    (given,) = nvidia.given_to_cycles()
    assert given["compute_device_type"] == "OPTIX"
    used_by_cycles = [device for device in given["devices"] if device[2]]
    assert sorted(used_by_cycles) == sorted(
        [used(OPTIX_GPU), used(SECOND_OPTIX_GPU)]
        + ([used(CUDA_GPU)] if preferences is CUDA_IN_USE else [])
    )


def test_frame_of_a_job_with_a_gpu_that_cycles_did_not_render_with_optix_is_not_stored(
    storage: Storage, machine: Callable[..., Machine], new_preferences: Preferences
) -> None:
    lists_a_gpu_cycles_does_not_find = machine(OPTIX_GPU, preferences=new_preferences)

    with pytest.raises(RenderError) as refusal:
        render_chunk(
            storage,
            JOB_ID,
            Chunk(1, 2),
            blender=lists_a_gpu_cycles_does_not_find.blender,
            gpu_backend="OPTIX",
        )

    assert str(refusal.value).startswith(
        "The job renders on a GPU with OPTIX, and Cycles rendered frame 1 on CPU "
    )
    assert str(refusal.value).endswith(". The frame is not stored.")
    assert stored_for_the_job(storage) == []


@pytest.mark.parametrize(
    ("gpus", "listed"),
    [
        ([CUDA_GPU], 'METAL lists no GPU; CUDA lists "NVIDIA GPU of the tests".'),
        ([], "METAL lists no GPU; CUDA lists no GPU."),
    ],
    ids=["cuda-alone", "no-gpu"],
)
def test_job_with_a_gpu_renders_nothing_where_blender_finds_no_optix_device(
    storage: Storage,
    machine: Callable[..., Machine],
    new_preferences: Preferences,
    gpus: list[Device],
    listed: str,
) -> None:
    without_optix = machine(*gpus, preferences=new_preferences)

    with pytest.raises(RenderError) as refusal:
        render_chunk(
            storage,
            JOB_ID,
            Chunk(1, 2),
            blender=without_optix.blender,
            gpu_backend="OPTIX",
        )

    assert str(refusal.value).startswith("Blender exited with status 1:")
    assert str(refusal.value).endswith(
        "The job renders on a GPU with OPTIX, and Blender finds no OPTIX device on "
        f"this worker, so it renders nothing here. {listed}"
    )
    assert without_optix.renders() == []
    assert stored_for_the_job(storage) == []


def test_scene_on_the_cpu_is_rendered_on_the_gpu_by_a_job_with_a_gpu(
    storage: Storage,
    scene_file: Path,
    machine: Callable[..., Machine],
    new_preferences: Preferences,
) -> None:
    storage.put_file(scene_key(SNAPSHOT_ID), scene_file)
    nvidia = machine(OPTIX_GPU, preferences=new_preferences)

    with pytest.raises(RenderError):
        render_chunk(
            storage, JOB_ID, Chunk(1, 1), blender=nvidia.blender, gpu_backend="OPTIX"
        )

    assert nvidia.scene_devices() == ["GPU"]
    assert nvidia.given_to_cycles() == [
        {
            "compute_device_type": "OPTIX",
            "devices": [used(OPTIX_GPU), unused(CPU)],
            "asked_for": ["OPTIX"],
        }
    ]


def test_scene_on_the_cpu_stays_on_the_cpu_in_a_job_without_a_gpu(
    storage: Storage, scene_file: Path, machine: Callable[..., Machine]
) -> None:
    storage.put_file(scene_key(SNAPSHOT_ID), scene_file)
    nvidia = machine(OPTIX_GPU, preferences=NEW_ON_LINUX)

    render_chunk(storage, JOB_ID, Chunk(1, 1), blender=nvidia.blender)

    assert nvidia.scene_devices() == ["CPU"]


def test_scene_of_another_engine_than_cycles_is_asked_for_no_device_by_a_job_with_a_gpu(
    storage: Storage,
    workbench_scene: Path,
    draws_here: RecordedDevice,
    machine: Callable[..., Machine],
    new_preferences: Preferences,
) -> None:
    storage.put_file(scene_key(SNAPSHOT_ID), workbench_scene)
    card = ("NVIDIA", "OPENGL", MODAL_CARD_WITH_OPENGL)
    without_optix = machine(preferences=new_preferences, draws_with=card)

    rendered = render_chunk(
        storage, JOB_ID, Chunk(1, 1), blender=without_optix.blender, gpu_backend="OPTIX"
    )

    assert rendered == [1]
    assert without_optix.given_to_cycles() == [{**new_preferences, "asked_for": []}]
    assert device_records(storage) == [
        RenderedOn(1, 1, None, [RecordedDevice("OPENGL", MODAL_CARD_WITH_OPENGL)], None)
    ]


def test_job_with_a_gpu_stores_no_frame_of_a_drawn_scene_that_software_drew(
    storage: Storage,
    workbench_scene: Path,
    draws_here: RecordedDevice,
    machine: Callable[..., Machine],
) -> None:
    storage.put_file(scene_key(SNAPSHOT_ID), workbench_scene)
    software = ("SOFTWARE", "OPENGL", MODAL_SOFTWARE)
    without_a_card = machine(preferences=NEW_ON_LINUX, draws_with=software)

    with pytest.raises(RenderError) as refused:
        render_chunk(
            storage,
            JOB_ID,
            Chunk(1, 2),
            blender=without_a_card.blender,
            gpu_backend="OPTIX",
        )

    assert str(refused.value) == (
        "The job was given a GPU, and Blender drew frame 1 in software, on CPU "
        f'"{MODAL_SOFTWARE}", and not with the card. The frame is not stored.'
    )
    assert stored_for_the_job(storage) == []


def test_job_that_names_samples_draws_an_eevee_scene_as_the_scene_with_that_number_does(
    storage: Storage,
    blender: Path,
    blender_version: str,
    scene_file: Path,
    tmp_path: Path,
    read_pixels: Callable[[Path], bytes],
    draws_here: RecordedDevice,
) -> None:
    for samples in (8, 1):
        drawn = changed_by(
            blender,
            scene_file,
            SET_EEVEE_AND_ITS_SAMPLES,
            tmp_path / f"{samples}.blend",
            str(samples),
        )
        storage.put_file(scene_key(f"eevee-with-{samples}"), drawn)

    def frame_one_of(job_id: str, snapshot_id: str, samples: int | None) -> bytes:
        job = JobSpec(
            snapshot_id=snapshot_id,
            blender_version=blender_version,
            frame_start=1,
            frame_end=1,
            frame_rate=24,
            samples=samples,
        )
        storage.put(spec_key(job_id), job.to_json().encode())
        render_chunk(storage, job_id, Chunk(1, 1), blender=blender)
        image = tmp_path / f"{job_id}.png"
        storage.get_file(frame_key(job_id, 1), image)
        return read_pixels(image)

    asked_for_one = frame_one_of("0000000000a1", "eevee-with-8", 1)

    assert asked_for_one == frame_one_of("0000000000a2", "eevee-with-1", None)
    assert asked_for_one != frame_one_of("0000000000a3", "eevee-with-8", None)


def test_job_that_names_samples_for_a_scene_whose_engine_has_none_renders_nothing(
    storage: Storage, blender: Path, blender_version: str, workbench_scene: Path
) -> None:
    storage.put_file(scene_key("drawn-with-workbench"), workbench_scene)
    job = JobSpec(
        snapshot_id="drawn-with-workbench",
        blender_version=blender_version,
        frame_start=1,
        frame_end=1,
        frame_rate=24,
        samples=250,
    )
    storage.put(spec_key("0000000000b1"), job.to_json().encode())

    with pytest.raises(RenderError) as failed:
        render_chunk(storage, "0000000000b1", Chunk(1, 1), blender=blender)

    assert (
        "The job asks for 250 samples, and its scene renders with BLENDER_WORKBENCH, "
        "whose samples a job does not set."
    ) in str(failed.value)
    assert list(storage.list(frames_prefix("0000000000b1"))) == []


@pytest.mark.parametrize("engine", ["BLENDER_EEVEE", "BLENDER_WORKBENCH"])
def test_record_of_a_scene_that_blender_draws_names_what_this_machine_draws_with(
    storage: Storage,
    blender: Path,
    scene_file: Path,
    tmp_path: Path,
    draws_here: RecordedDevice,
    engine: str,
) -> None:
    drawn = changed_by(
        blender, scene_file, SET_THE_ENGINE, tmp_path / "s.blend", engine
    )
    storage.put_file(scene_key(SNAPSHOT_ID), drawn)

    assert render_chunk(storage, JOB_ID, Chunk(1, 2), blender=blender) == [1, 2]

    assert draws_here.name
    assert device_records(storage) == [RenderedOn(1, 2, None, [draws_here], None)]


@pytest.mark.parametrize(
    ("says_it_draws_with", "recorded"),
    [
        (
            ("NVIDIA", "OPENGL", MODAL_CARD_WITH_OPENGL),
            RecordedDevice("OPENGL", MODAL_CARD_WITH_OPENGL),
        ),
        (
            ("NVIDIA", "VULKAN", MODAL_CARD_WITH_VULKAN),
            RecordedDevice("VULKAN", MODAL_CARD_WITH_VULKAN),
        ),
        (
            ("SOFTWARE", "OPENGL", MODAL_SOFTWARE),
            RecordedDevice("CPU", MODAL_SOFTWARE),
        ),
    ],
    ids=["a-card-with-opengl", "a-card-with-vulkan", "software"],
)
def test_record_of_a_drawn_scene_names_a_card_by_the_way_blender_draws_with_it(
    storage: Storage,
    workbench_scene: Path,
    draws_here: RecordedDevice,
    machine: Callable[..., Machine],
    says_it_draws_with: Device,
    recorded: RecordedDevice,
) -> None:
    storage.put_file(scene_key(SNAPSHOT_ID), workbench_scene)
    of_modal = machine(preferences=NEW_ON_LINUX, draws_with=says_it_draws_with)

    assert render_chunk(storage, JOB_ID, Chunk(1, 2), blender=of_modal.blender) == [
        1,
        2,
    ]

    assert device_records(storage) == [RenderedOn(1, 2, None, [recorded], None)]


def test_blender_that_drew_nothing_names_no_device(blender: Path) -> None:
    said = subprocess.run(
        [
            blender,
            "--background",
            "--python-exit-code",
            "1",
            "--python-expr",
            ASK_WHAT_DREW_BEFORE_ANYTHING_DID,
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=BLENDER_TIMEOUT_SECONDS,
    ).stdout

    assert f"{DRAWN_WITH}None" in said.splitlines()


def test_record_of_a_cycles_scene_leaves_out_what_drew_its_compositing(
    storage: Storage,
    blender: Path,
    scene_file: Path,
    tmp_path: Path,
    draws_here: RecordedDevice,
) -> None:
    composited = changed_by(
        blender, scene_file, COMPOSITE_ON_THE_GPU, tmp_path / "composited.blend"
    )
    storage.put_file(scene_key(SNAPSHOT_ID), composited)

    assert render_chunk(storage, JOB_ID, Chunk(1, 1), blender=blender) == [1]

    (record,) = device_records(storage)
    (device,) = record.devices
    assert (device.type, device != draws_here) == ("CPU", True)
    assert record == RenderedOn(1, 1, "CPU", [device], None)


@pytest.fixture
def scene_that_denoises(
    blender: Path, gpu_scene_file: Path, tmp_path: Path
) -> Callable[[str], Path]:
    def scene(where: str) -> Path:
        path = tmp_path / f"denoises-{where}.blend"
        with_the_denoiser_set = ["--python-expr", SET_THE_DENOISER, "--", where, path]
        subprocess.run(
            [blender, "--background", gpu_scene_file, *with_the_denoiser_set],
            check=True,
            capture_output=True,
            timeout=BLENDER_TIMEOUT_SECONDS,
        )
        return path

    return scene


def test_job_with_a_gpu_denoises_on_the_gpu_a_scene_that_denoises_on_the_cpu(
    storage: Storage,
    scene_that_denoises: Callable[[str], Path],
    machine: Callable[..., Machine],
) -> None:
    storage.put_file(scene_key(SNAPSHOT_ID), scene_that_denoises("on-the-cpu"))
    nvidia = machine(OPTIX_GPU, preferences=NEW_ON_LINUX)

    with pytest.raises(RenderError):
        render_chunk(
            storage, JOB_ID, Chunk(1, 1), blender=nvidia.blender, gpu_backend="OPTIX"
        )

    assert nvidia.denoises_on_the_gpu() == [True]


@pytest.mark.parametrize(
    ("where", "on_the_gpu"), [("on-the-cpu", False), ("on-the-gpu", True)]
)
def test_job_without_a_gpu_denoises_where_the_scene_says(
    storage: Storage,
    scene_that_denoises: Callable[[str], Path],
    machine: Callable[..., Machine],
    where: str,
    on_the_gpu: bool,
) -> None:
    storage.put_file(scene_key(SNAPSHOT_ID), scene_that_denoises(where))
    nvidia = machine(OPTIX_GPU, preferences=NEW_ON_LINUX)

    render_chunk(storage, JOB_ID, Chunk(1, 1), blender=nvidia.blender)

    assert nvidia.denoises_on_the_gpu() == [on_the_gpu]
