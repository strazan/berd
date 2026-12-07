import json
import shlex
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from berd.core.job import Chunk, JobSpec, frame_key, spec_key
from berd.core.local_storage import LocalFolderStorage
from berd.worker.render_chunk import RENDER_SCRIPT, render_chunk, scene_key

JOB_ID = "3f9a1c0b77e2"
SNAPSHOT_ID = "launch-20261130"
BLENDER_TIMEOUT_SECONDS = 180
BLENDER_SCRIPTS = Path(__file__).resolve().parent / "blender_scripts"
BUILD_SCENE_WITH_PASSES = BLENDER_SCRIPTS / "build_scene_with_passes.py"
TELLS_THE_PASSES = BLENDER_SCRIPTS / "passes_of_a_render"
SEEN_VARIABLE = "BERD_TEST_PASSES_SEEN"
FRAMES = (1, 2)
WIDTH, HEIGHT = 96, 72
BYTES_OF_A_PIXEL = 8
LIGHT_GROUPS = ["key", "fill", "sky"]
AOVS = ["mask"]
THE_IMAGE = "use_pass_combined"
SETTINGS_OF_PASSES = [
    "denoising_pass_follow_reflections",
    "denoising_pass_use_albedo_roughness_weighting",
    "use_pass_cryptomatte_accurate",
]
CHANGE_THE_IMAGE = [
    "use_pass_environment",
    "use_pass_shadow_catcher",
    "use_pass_vector",
    "use_pass_z",
]
LEFT_OUT = [
    "denoising_store_passes",
    "pass_debug_sample_count",
    "pass_render_time",
    "use_pass_ambient_occlusion",
    "use_pass_bloom",
    "use_pass_cryptomatte_asset",
    "use_pass_cryptomatte_material",
    "use_pass_cryptomatte_object",
    "use_pass_diffuse_color",
    "use_pass_diffuse_direct",
    "use_pass_diffuse_indirect",
    "use_pass_emit",
    "use_pass_glossy_color",
    "use_pass_glossy_direct",
    "use_pass_glossy_indirect",
    "use_pass_grease_pencil",
    "use_pass_material_index",
    "use_pass_mist",
    "use_pass_normal",
    "use_pass_object_index",
    "use_pass_position",
    "use_pass_shadow",
    "use_pass_subsurface_color",
    "use_pass_subsurface_direct",
    "use_pass_subsurface_indirect",
    "use_pass_transmission_color",
    "use_pass_transmission_direct",
    "use_pass_transmission_indirect",
    "use_pass_transparent",
    "use_pass_uv",
    "use_pass_volume_direct",
    "use_pass_volume_indirect",
    "use_pass_volume_majorant",
    "use_pass_volume_scatter",
    "use_pass_volume_transmit",
]
STAYS_ON = sorted([THE_IMAGE, *SETTINGS_OF_PASSES, *CHANGE_THE_IMAGE])
EVERY_PASS = sorted({*STAYS_ON, *LEFT_OUT})
RENDER_AS_THE_SCENE_IS_SET = """
import sys
from pathlib import Path

import bpy

folder, *settings = sys.argv[sys.argv.index("--") + 1 :]
scene = bpy.context.scene
layer = scene.view_layers[0]
for setting in settings:
    for of in (layer, layer.cycles, layer.eevee):
        if hasattr(of, setting):
            setattr(of, setting, False)
scene.render.image_settings.media_type = "IMAGE"
scene.render.image_settings.file_format = "PNG"
scene.render.use_file_extension = False
for frame in range(scene.frame_start, scene.frame_end + 1):
    scene.frame_set(frame)
    scene.render.filepath = str(Path(folder) / f"{frame}.png")
    bpy.ops.render.render(write_still=True)
"""
SAY_WHAT_THE_WORKER_LEAVES_OUT = f"""
import json
import runpy

import bpy

is_left_out = runpy.run_path({str(RENDER_SCRIPT)!r})["is_left_out"]
layer = bpy.context.scene.view_layers[0]
of_passes = {{
    held.identifier: is_left_out(held.identifier)
    for settings in (layer, layer.cycles, layer.eevee)
    for held in settings.bl_rna.properties
    if held.type == "BOOLEAN" and "pass" in held.identifier
}}
print("settings-of-passes " + json.dumps(of_passes), flush=True)
"""

Pixels = list[bytes]


@dataclass(frozen=True)
class Scene:
    file: Path
    engine: str

    def __str__(self) -> str:
        return str(self.file)


@pytest.fixture
def scene_with_passes(blender: Path, tmp_path: Path) -> Callable[..., Scene]:
    def build(engine: str, *features: str) -> Scene:
        path = tmp_path / f"{'-'.join([engine, *features])}.blend"
        subprocess.run(
            [
                blender,
                "--background",
                "--factory-startup",
                "--python-exit-code",
                "1",
                "--python",
                BUILD_SCENE_WITH_PASSES,
                "--",
                path,
                engine,
                *features,
            ],
            check=True,
            capture_output=True,
            timeout=BLENDER_TIMEOUT_SECONDS,
        )
        return Scene(path, engine)

    return build


@pytest.fixture
def pixels_of(ffmpeg: Path) -> Callable[[Path], bytes]:
    """The pixels of an image as 16 bits a channel, so no difference is rounded away."""

    def read(image: Path) -> bytes:
        pixels = subprocess.run(
            [
                ffmpeg,
                "-v",
                "error",
                "-i",
                image,
                "-f",
                "rawvideo",
                "-pix_fmt",
                "rgba64le",
                "-",
            ],
            check=True,
            capture_output=True,
        ).stdout
        assert len(pixels) == WIDTH * HEIGHT * BYTES_OF_A_PIXEL
        return pixels

    return read


@pytest.fixture
def as_blender_renders_it(
    blender: Path, tmp_path: Path, pixels_of: Callable[[Path], bytes]
) -> Callable[..., Pixels]:
    """The frames of a scene as Blender renders them with the passes the scene has on.

    `without` names passes that are switched off first.
    """

    def render(scene: Scene, without: Sequence[str] = ()) -> Pixels:
        folder = tmp_path / f"as-blender-renders-{scene.file.stem}-{len(without)}"
        folder.mkdir()
        subprocess.run(
            [
                blender,
                "--background",
                scene.file,
                "--python-exit-code",
                "1",
                "--python-expr",
                RENDER_AS_THE_SCENE_IS_SET,
                "--",
                folder,
                *without,
            ],
            check=True,
            capture_output=True,
            timeout=BLENDER_TIMEOUT_SECONDS,
        )
        return [pixels_of(folder / f"{frame}.png") for frame in FRAMES]

    return render


@dataclass(frozen=True)
class Worker:
    blender: Path
    seen: Path
    folder: Path
    pixels_of: Callable[[Path], bytes]
    version: str

    def renders(self, scene: Scene) -> Pixels:
        """The frames of a job of the scene, as its worker stored them."""
        storage = LocalFolderStorage(self.folder / f"storage-{scene.file.stem}")
        storage.put_file(scene_key(SNAPSHOT_ID), scene.file)
        spec = JobSpec(
            snapshot_id=SNAPSHOT_ID,
            blender_version=self.version,
            frame_start=FRAMES[0],
            frame_end=FRAMES[-1],
            frame_rate=24,
        )
        storage.put(spec_key(JOB_ID), spec.to_json().encode())
        chunk = Chunk(FRAMES[0], FRAMES[-1])
        assert render_chunk(storage, JOB_ID, chunk, blender=self.blender) == [*FRAMES]
        frames = []
        for frame in FRAMES:
            image = self.folder / f"{scene.file.stem}-{frame}.png"
            storage.get_file(frame_key(JOB_ID, frame), image)
            frames.append(self.pixels_of(image))
        return frames

    def was_given(self) -> list[dict[str, Any]]:
        """What each view layer of the scene had on, at each render."""
        renders = self.seen.read_text().splitlines()
        return [layer for render in renders for layer in json.loads(render)]


@pytest.fixture
def worker(
    blender: Path,
    blender_version: str,
    tmp_path: Path,
    pixels_of: Callable[[Path], bytes],
) -> Worker:
    seen = tmp_path / "seen.jsonl"
    variables = {"BLENDER_SYSTEM_SCRIPTS": str(TELLS_THE_PASSES), SEEN_VARIABLE: seen}
    exports = "".join(
        f"export {name}={shlex.quote(str(value))}\n"
        for name, value in variables.items()
    )
    stand_in = tmp_path / "blender-that-tells-its-passes"
    stand_in.write_text(f'#!/bin/sh\n{exports}exec {shlex.quote(str(blender))} "$@"\n')
    stand_in.chmod(0o755)
    return Worker(stand_in, seen, tmp_path, pixels_of, blender_version)


def given(
    passes: Sequence[str], light_groups: Sequence[str], aovs: Sequence[str]
) -> dict[str, Any]:
    return {"on": [*passes], "light_groups": [*light_groups], "aovs": [*aovs]}


@pytest.mark.parametrize(
    ("engine", "features"),
    [
        ("CYCLES", []),
        ("CYCLES", ["motion-blur"]),
        ("CYCLES", ["shadow-catcher"]),
        ("CYCLES", ["transparent-film"]),
        ("BLENDER_EEVEE", ["transparent-film"]),
    ],
    ids=[
        "cycles",
        "cycles-with-motion-blur",
        "cycles-with-a-shadow-catcher",
        "cycles-with-a-transparent-film",
        "eevee-with-a-transparent-film",
    ],
)
def test_frames_of_a_scene_with_passes_are_what_blender_renders_with_them_pixel_for_pixel(
    scene_with_passes: Callable[..., Scene],
    as_blender_renders_it: Callable[..., Pixels],
    worker: Worker,
    engine: str,
    features: list[str],
) -> None:
    scene = scene_with_passes(engine, *features)

    with_every_pass = as_blender_renders_it(scene)
    of_the_job = worker.renders(scene)

    assert of_the_job == with_every_pass
    first, second = with_every_pass
    assert first != second
    assert worker.was_given() == [given(STAYS_ON, [], [])] * len(FRAMES)


def test_worker_renders_the_image_and_no_pass_but_those_that_change_it(
    scene_with_passes: Callable[..., Scene], worker: Worker
) -> None:
    worker.renders(scene_with_passes("CYCLES", "second-layer"))

    both_layers = [given(STAYS_ON, [], [])] * 2
    assert worker.was_given() == both_layers * len(FRAMES)


def test_worker_switches_on_no_pass_the_scene_has_off(
    scene_file: Path, worker: Worker, tmp_path: Path
) -> None:
    storage = LocalFolderStorage(tmp_path / "storage")
    storage.put_file(scene_key(SNAPSHOT_ID), scene_file)
    spec = JobSpec(
        snapshot_id=SNAPSHOT_ID,
        blender_version=worker.version,
        frame_start=1,
        frame_end=1,
        frame_rate=24,
    )
    storage.put(spec_key(JOB_ID), spec.to_json().encode())

    render_chunk(storage, JOB_ID, Chunk(1, 1), blender=worker.blender)

    as_new = sorted([THE_IMAGE, *SETTINGS_OF_PASSES])
    assert worker.was_given() == [given(as_new, [], [])]


@pytest.mark.parametrize(
    ("changes_the_image", "engine", "features"),
    [
        ("use_pass_vector", "CYCLES", []),
        ("use_pass_environment", "CYCLES", ["transparent-film"]),
        ("use_pass_shadow_catcher", "CYCLES", ["shadow-catcher"]),
        ("use_pass_z", "BLENDER_WORKBENCH", []),
    ],
    ids=[
        "vector-without-motion-blur",
        "environment-with-a-transparent-film",
        "shadow-catcher-with-a-shadow-catcher",
        "depth-with-grease-pencil-behind-a-mesh",
    ],
)
def test_pass_that_stays_on_changes_the_image_blender_renders(
    scene_with_passes: Callable[..., Scene],
    as_blender_renders_it: Callable[..., Pixels],
    changes_the_image: str,
    engine: str,
    features: list[str],
) -> None:
    scene = scene_with_passes(engine, *features)

    with_every_pass = as_blender_renders_it(scene)

    assert as_blender_renders_it(scene, without=[changes_the_image]) != with_every_pass
    assert as_blender_renders_it(scene, without=LEFT_OUT) == with_every_pass


@pytest.mark.parametrize("goes_through", ["composited", "strip"])
def test_scene_whose_frame_goes_through_its_compositor_or_its_sequencer_keeps_its_passes(
    scene_with_passes: Callable[..., Scene],
    as_blender_renders_it: Callable[..., Pixels],
    worker: Worker,
    goes_through: str,
) -> None:
    scene = scene_with_passes("CYCLES", goes_through)

    assert worker.renders(scene) == as_blender_renders_it(scene)

    assert given(EVERY_PASS, LIGHT_GROUPS, AOVS) in worker.was_given()
    assert given(STAYS_ON, [], []) not in worker.was_given()


def test_frame_that_is_composited_from_a_pass_differs_from_the_rendered_image(
    scene_with_passes: Callable[..., Scene],
    as_blender_renders_it: Callable[..., Pixels],
) -> None:
    composited = as_blender_renders_it(scene_with_passes("CYCLES", "composited"))

    assert composited != as_blender_renders_it(scene_with_passes("CYCLES"))


@pytest.mark.parametrize("switched_off", ["compositor-off", "sequencer-off"])
def test_scene_whose_compositor_or_sequencer_is_switched_off_renders_no_pass_it_does_not_write(
    scene_with_passes: Callable[..., Scene],
    as_blender_renders_it: Callable[..., Pixels],
    worker: Worker,
    switched_off: str,
) -> None:
    scene = scene_with_passes("CYCLES", switched_off)

    assert worker.renders(scene) == as_blender_renders_it(scene)

    assert worker.was_given() == [given(STAYS_ON, [], [])] * len(FRAMES)


def test_every_setting_of_a_pass_in_the_pinned_blender_is_left_out_or_named_as_staying(
    blender: Path,
) -> None:
    said = subprocess.run(
        [
            blender,
            "--background",
            "--factory-startup",
            "--python-exit-code",
            "1",
            "--python-expr",
            SAY_WHAT_THE_WORKER_LEAVES_OUT,
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=BLENDER_TIMEOUT_SECONDS,
    ).stdout

    of_passes = json.loads(said.partition("settings-of-passes ")[2].splitlines()[0])

    assert sorted(name for name, left_out in of_passes.items() if left_out) == LEFT_OUT
    assert sorted(name for name, left_out in of_passes.items() if not left_out) == (
        STAYS_ON
    )
