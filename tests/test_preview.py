import hashlib
import json
import os
import platform
import runpy
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
PREVIEW_SOURCE = REPO_ROOT / "src" / "blendercloud" / "blender_scripts" / "preview.py"
WARM_UP_SCRIPT = PREVIEW_SOURCE.with_name("warm_gpu.py")
BLENDER_SCRIPTS = Path(__file__).resolve().parent / "blender_scripts"
RECORDING_WARM_UP = BLENDER_SCRIPTS / "recording_warm_up.py"
GPU_IN_EVERY_BLENDER = BLENDER_SCRIPTS / "gpu_in_every_blender"
LISTED_GPU_BACKEND = "LISTED_GPU_BACKEND"
JPEG_MAGIC = b"\xff\xd8\xff"
PREVIOUS_PREVIEW = b"previous preview"
FAST = {"samples": 1, "percent": 10}
STATE_FOLDER = Path("blendercloud") / "gpu-warm-up"
LIMIT_SECONDS = 0.5
MOTION_BLUR = "scene.render.use_motion_blur = True"
# A state file as PR #26 wrote it on an Apple M5 Max, before kernel sets were told apart.
WARM_BEFORE = "5b96d4bc7b1d69e8.json"
SETTINGS_BEFORE = {
    "backend": "METAL",
    "blender": ["5.2.5 LTS", "5f2fd03c4701"],
    "devices": [
        ["METAL_Apple M5 Max (GPU - 32 cores)", "METAL", True],
        ["CPU", "CPU", False],
    ],
    "preferences": {
        "compute_device_type": "METAL",
        "kernel_optimization_level": "FULL",
        "metalrt": "AUTO",
        "peer_memory": False,
        "use_hiprt": True,
        "use_oneapirt": True,
    },
    "system": [
        "Darwin",
        "27.2.0",
        "Darwin Kernel Version 27.2.0: Wed Oct 14 23:47:58 PDT 2026; "
        "root:xnu-13432.41.4~25/RELEASE_ARM64_T6050",
        "arm64",
        "",
    ],
}

FINAL_SETTINGS = [
    ["render.resolution_x", 640],
    ["render.resolution_y", 360],
    ["render.resolution_percentage", 100],
    ["render.filepath", "//frames/final_"],
    ["render.use_file_extension", True],
    ["cycles.device", "GPU"],
    ["cycles.samples", 256],
    ["cycles.time_limit", 0.0],
    ["cycles.use_adaptive_sampling", True],
    ["cycles.use_denoising", False],
]
FINAL_OUTPUTS = {
    "png": [
        ["render.engine", "CYCLES"],
        ["render.image_settings.media_type", "IMAGE"],
        ["render.image_settings.file_format", "PNG"],
        ["render.image_settings.color_mode", "RGBA"],
        ["render.image_settings.color_depth", "16"],
        ["render.image_settings.quality", 40],
    ],
    "exr": [
        ["render.engine", "CYCLES"],
        ["render.image_settings.media_type", "IMAGE"],
        ["render.image_settings.file_format", "OPEN_EXR"],
        ["render.image_settings.color_depth", "32"],
        ["render.image_settings.exr_codec", "DWAA"],
        ["render.image_settings.linear_colorspace_settings.name", "ACEScg"],
    ],
    "multilayer": [
        ["render.engine", "BLENDER_EEVEE"],
        ["render.image_settings.media_type", "MULTI_LAYER_IMAGE"],
        ["render.image_settings.color_depth", "32"],
    ],
    "video": [
        ["render.engine", "BLENDER_WORKBENCH"],
        ["render.image_settings.media_type", "VIDEO"],
    ],
}


def start_blender(
    blender: Path,
    script: str,
    case: dict[str, Any],
    tmp_path: Path,
    cache: Path | None = None,
    system_scripts: Path | None = None,
    backend: str | None = None,
) -> subprocess.CompletedProcess[str]:
    case_file = tmp_path / "case.json"
    report_file = tmp_path / "report.json"
    temporary = tmp_path / "tmp"
    temporary.mkdir(exist_ok=True)
    report_file.unlink(missing_ok=True)
    case_file.write_text(json.dumps({**case, "report": str(report_file)}))
    environment = {**os.environ, "TMPDIR": str(temporary)}
    if cache:
        environment["XDG_CACHE_HOME"] = str(cache)
    if system_scripts:
        environment["BLENDER_SYSTEM_SCRIPTS"] = str(system_scripts)
    if backend:
        environment[LISTED_GPU_BACKEND] = backend
    return subprocess.run(
        [
            blender,
            "--background",
            "--factory-startup",
            "--python",
            BLENDER_SCRIPTS / script,
            "--",
            case_file,
        ],
        capture_output=True,
        text=True,
        timeout=300,
        env=environment,
    )


def run_in_blender(
    blender: Path,
    script: str,
    case: dict[str, Any],
    tmp_path: Path,
    cache: Path | None = None,
    system_scripts: Path | None = None,
    backend: str | None = None,
) -> Any:
    completed = start_blender(
        blender, script, case, tmp_path, cache, system_scripts, backend
    )
    report_file = tmp_path / "report.json"
    assert report_file.is_file(), completed.stdout + completed.stderr
    return json.loads(report_file.read_text())


@pytest.fixture
def target(tmp_path: Path) -> Path:
    return tmp_path / "previews" / "latest.jpg"


@pytest.fixture
def previous_preview(target: Path) -> Path:
    target.parent.mkdir()
    target.write_bytes(PREVIOUS_PREVIEW)
    return target


def render(
    blender: Path,
    tmp_path: Path,
    target: Path,
    *,
    output: str | None = "png",
    camera: bool = True,
    **arguments: Any,
) -> dict[str, Any]:
    case = {
        "source": str(PREVIEW_SOURCE),
        "target": str(target),
        "settings": FINAL_SETTINGS + (FINAL_OUTPUTS[output] if output else []),
        "camera": camera,
        "arguments": arguments,
    }
    return run_in_blender(blender, "preview_scenario.py", case, tmp_path)


def test_preview_is_a_half_resolution_jpeg_of_the_scene(
    blender: Path, tmp_path: Path, target: Path
) -> None:
    report = render(blender, tmp_path, target)

    assert report["result"]["path"] == str(target)
    assert report["result"]["device"] == "CPU"
    assert report["result"]["seconds"] > 0
    assert target.read_bytes().startswith(JPEG_MAGIC)
    assert report["image"]["size"] == [320, 180]
    assert report["image"]["brightness"] > 0.1


def test_preview_renders_with_preview_settings(
    blender: Path, tmp_path: Path, target: Path
) -> None:
    report = render(blender, tmp_path, target)

    render_settings = report["during"]["render"]
    cycles = report["during"]["cycles"]
    assert render_settings["engine"] == "CYCLES"
    assert render_settings["resolution_percentage"] == 50
    assert render_settings["image_settings"]["file_format"] == "JPEG"
    assert cycles["samples"] == 32
    assert cycles["time_limit"] == 10.0
    assert cycles["use_adaptive_sampling"] is False
    assert cycles["use_denoising"] is True


@pytest.mark.parametrize("output", FINAL_OUTPUTS)
def test_settings_are_identical_before_and_after_a_preview(
    blender: Path, tmp_path: Path, target: Path, output: str
) -> None:
    report = render(blender, tmp_path, target, output=output, **FAST)

    assert target.read_bytes().startswith(JPEG_MAGIC)
    assert report["during"] != report["before"]
    assert report["after"] == report["before"]


def test_output_color_space_that_was_never_set_gets_the_default_of_blender(
    blender: Path, tmp_path: Path, target: Path
) -> None:
    report = render(blender, tmp_path, target, output=None, **FAST)

    image_settings = report["before"]["render"]["image_settings"]
    assert image_settings["linear_colorspace_settings"]["name"] == ""
    image_settings["linear_colorspace_settings"]["name"] = "sRGB"
    assert report["after"] == report["before"]


def test_settings_are_restored_when_the_render_fails(
    blender: Path, tmp_path: Path, target: Path
) -> None:
    report = render(blender, tmp_path, target, camera=False, **FAST)

    assert "camera" in report["error"]
    assert report["after"] == report["before"]


def test_preview_replaces_the_previous_one_only_when_it_is_complete(
    blender: Path, tmp_path: Path, previous_preview: Path
) -> None:
    report = render(blender, tmp_path, previous_preview, **FAST)

    partial, existing = report["files_at_write"]
    assert existing == previous_preview.name
    assert partial.startswith(".") and partial.endswith(".part")
    assert bytes.fromhex(report["target_at_write"]) == PREVIOUS_PREVIEW
    assert list(previous_preview.parent.iterdir()) == [previous_preview]
    assert previous_preview.read_bytes().startswith(JPEG_MAGIC)


def test_failed_render_keeps_the_previous_preview(
    blender: Path, tmp_path: Path, previous_preview: Path
) -> None:
    report = render(blender, tmp_path, previous_preview, camera=False, **FAST)

    assert "error" in report
    assert list(previous_preview.parent.iterdir()) == [previous_preview]
    assert previous_preview.read_bytes() == PREVIOUS_PREVIEW


def test_nothing_is_left_behind_when_the_preview_cannot_be_put_in_place(
    blender: Path, tmp_path: Path, target: Path
) -> None:
    target.mkdir(parents=True)

    report = render(blender, tmp_path, target, **FAST)

    assert "error" in report
    assert len(report["files_at_write"]) == 2
    assert list(target.parent.iterdir()) == [target]
    assert report["after"] == report["before"]


@dataclass
class FakeDevice:
    type: str
    use: bool = True
    id: str = "GPU 0"


@dataclass
class FakePreferences:
    compute_device_type: str
    devices: list[FakeDevice]

    def has_active_device(self) -> bool:
        return any(
            device.use and device.type == self.compute_device_type
            for device in self.devices
        )

    def get_devices_for_type(self, backend: str) -> list[FakeDevice]:
        gpus = [device for device in self.devices if device.type == backend]
        cpus = [device for device in self.devices if device.type == "CPU"]
        return gpus + cpus if gpus else []


@pytest.mark.parametrize(
    ("configured", "devices", "expected"),
    [
        ("METAL", [FakeDevice("METAL")], "METAL"),
        ("CUDA", [FakeDevice("OPTIX"), FakeDevice("CUDA")], "CUDA"),
        ("METAL", [FakeDevice("METAL", use=False)], "CPU"),
        ("NONE", [FakeDevice("CUDA"), FakeDevice("OPTIX")], "OPTIX"),
        ("NONE", [FakeDevice("CUDA"), FakeDevice("CPU")], "CUDA"),
        ("NONE", [FakeDevice("METAL"), FakeDevice("CPU")], "METAL"),
        ("NONE", [FakeDevice("CUDA", use=False), FakeDevice("CPU")], "CPU"),
        ("NONE", [FakeDevice("CPU")], "CPU"),
    ],
)
def test_pick_device_keeps_a_configured_gpu_and_otherwise_takes_the_fastest(
    monkeypatch: pytest.MonkeyPatch,
    configured: str,
    devices: list[FakeDevice],
    expected: str,
) -> None:
    monkeypatch.setitem(sys.modules, "bpy", MagicMock())
    pick_device = runpy.run_path(str(PREVIEW_SOURCE))["pick_device"]

    assert pick_device(FakePreferences(configured, devices)) == expected


@dataclass(frozen=True)
class Machine:
    backend: str = "METAL"
    blender: str = "5.2.5 LTS"
    build: bytes = b"5f2fd03c4701"
    system: str = "Darwin"
    release: str = "27.2.0"
    version: str = "Darwin Kernel Version 27.2.0"
    processor: str = "arm64"
    driver: str | None = None
    metalrt: str = "AUTO"
    devices: tuple[FakeDevice, ...] = (FakeDevice("METAL"), FakeDevice("CPU", False))


def fake_property(
    identifier: str, kind: str, runtime: bool = True, readonly: bool = False
) -> SimpleNamespace:
    return SimpleNamespace(
        identifier=identifier, type=kind, is_runtime=runtime, is_readonly=readonly
    )


@dataclass
class FakeCyclesPreferences(FakePreferences):
    metalrt: str = "AUTO"
    bl_idname: str = "noise"
    bl_rna: SimpleNamespace = field(
        default_factory=lambda: SimpleNamespace(
            properties=[
                fake_property("rna_type", "POINTER", runtime=False, readonly=True),
                fake_property("bl_idname", "STRING", runtime=False),
                fake_property("metalrt", "ENUM"),
                fake_property("devices", "COLLECTION", readonly=True),
            ]
        )
    )


def warm_up_functions(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setitem(sys.modules, "bpy", MagicMock())
    return runpy.run_path(str(WARM_UP_SCRIPT))["warm_device"].__globals__


def warm_up_functions_on(
    machine: Machine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> dict[str, Any]:
    names = warm_up_functions(monkeypatch)
    names["bpy"].app.version_string = machine.blender
    names["bpy"].app.build_hash = machine.build
    names["platform"] = SimpleNamespace(
        system=lambda: machine.system,
        release=lambda: machine.release,
        version=lambda: machine.version,
        machine=lambda: machine.processor,
    )
    names["NVIDIA_DRIVER"] = tmp_path / "nvidia-driver-version"
    names["NVIDIA_DRIVER"].unlink(missing_ok=True)
    if machine.driver:
        names["NVIDIA_DRIVER"].write_text(machine.driver)
    return names


def preferences_on(machine: Machine) -> FakeCyclesPreferences:
    return FakeCyclesPreferences(
        machine.backend, list(machine.devices), machine.metalrt
    )


def gpu_settings_on(
    machine: Machine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> tuple[dict[str, Any], Path]:
    names = warm_up_functions_on(machine, monkeypatch, tmp_path)
    settings = names["gpu_settings"](preferences_on(machine), machine.backend)
    return settings, names["state_file_of"](settings)


def look_on(
    machine: Machine,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    warm: list[dict[str, Any]],
) -> tuple[str, FakeCyclesPreferences, list[dict[str, Any]]]:
    names = warm_up_functions_on(machine, monkeypatch, tmp_path)
    preferences, asked_for = preferences_on(machine), []
    settings = names["gpu_settings"](preferences, machine.backend)
    names["STATE_FOLDER"] = tmp_path / "states"
    names["features_of"] = lambda scene, backend: []
    names["start_second_blender"] = lambda state_file, kernels: asked_for.append(
        kernels
    )
    for changed in warm:
        kernels = {**settings, "preferences": {**settings["preferences"], **changed}}
        names["write_state"](
            names["state_file_of"](kernels), {**kernels, "state": "ready"}
        )
    device = names["warm_device"](None, preferences, machine.backend)
    return device, preferences, [kernels["preferences"] for kernels in asked_for]


def test_settings_of_a_gpu_name_the_blender_the_system_and_what_the_preferences_select(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    settings, _ = gpu_settings_on(Machine(), monkeypatch, tmp_path)

    assert settings == {
        "backend": "METAL",
        "blender": ["5.2.5 LTS", "5f2fd03c4701"],
        "system": ["Darwin", "27.2.0", "Darwin Kernel Version 27.2.0", "arm64", ""],
        "preferences": {"metalrt": "AUTO"},
        "devices": [["GPU 0", "METAL", True], ["GPU 0", "CPU", False]],
    }


@pytest.mark.parametrize(
    "other",
    [
        Machine(blender="5.2.6 LTS"),
        Machine(build=b"0123456789ab"),
        Machine(system="Linux"),
        Machine(release="27.3.0"),
        Machine(version="Darwin Kernel Version 27.2.1"),
        Machine(processor="x86_64"),
        Machine(driver="NVRM version: NVIDIA UNIX x86_64 Kernel Module 600.10"),
        Machine(metalrt="OFF"),
        Machine(devices=(FakeDevice("METAL"), FakeDevice("CPU", True))),
        Machine(devices=(FakeDevice("METAL", id="GPU 1"), FakeDevice("CPU", False))),
        Machine(backend="OPTIX", devices=(FakeDevice("OPTIX"),)),
    ],
)
def test_warm_up_counts_only_for_the_blender_system_and_gpu_settings_it_ran_with(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, other: Machine
) -> None:
    _, state_file = gpu_settings_on(Machine(), monkeypatch, tmp_path)
    _, the_same_again = gpu_settings_on(Machine(), monkeypatch, tmp_path)
    _, state_file_of_the_other = gpu_settings_on(other, monkeypatch, tmp_path)

    assert the_same_again == state_file
    assert state_file_of_the_other != state_file
    assert state_file_of_the_other.parent == state_file.parent


def test_warm_up_still_counts_when_a_device_of_another_backend_is_listed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with_another = Machine(devices=(*Machine().devices, FakeDevice("OPTIX")))

    _, state_file = gpu_settings_on(Machine(), monkeypatch, tmp_path)
    _, state_file_with_another = gpu_settings_on(with_another, monkeypatch, tmp_path)

    assert state_file_with_another == state_file


def test_second_blender_takes_the_backend_the_preferences_and_the_devices_of_the_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    select_gpu = warm_up_functions(monkeypatch)["select_gpu"]
    devices = [
        FakeDevice("OPTIX"),
        FakeDevice("CUDA", id="GPU 0"),
        FakeDevice("CUDA", id="GPU 1"),
        FakeDevice("CPU", False, id="CPU"),
    ]
    preferences = FakeCyclesPreferences("NONE", devices, metalrt="AUTO")
    settings = {
        "backend": "CUDA",
        "preferences": {"compute_device_type": "NONE", "metalrt": "OFF"},
        "devices": [["GPU 0", "CUDA", False], ["CPU", "CPU", True]],
    }

    select_gpu(preferences, settings)

    assert preferences.compute_device_type == "CUDA"
    assert preferences.metalrt == "OFF"
    assert [(device.type, device.id, device.use) for device in devices] == [
        ("OPTIX", "GPU 0", True),
        ("CUDA", "GPU 0", False),
        ("CUDA", "GPU 1", True),
        ("CPU", "CPU", True),
    ]


@pytest.mark.parametrize(
    ("variable", "folder"),
    [("XDG_CACHE_HOME", Path()), ("HOME", Path(".cache"))],
)
def test_state_of_a_warm_up_is_kept_next_to_the_kernels_cycles_compiles(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, variable: str, folder: Path
) -> None:
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    monkeypatch.setenv(variable, str(tmp_path))

    _, state_file = gpu_settings_on(Machine(), monkeypatch, tmp_path)

    assert state_file.parent == tmp_path / folder / STATE_FOLDER
    assert state_file.suffix == ".json"


def test_look_on_metal_takes_the_gpu_for_kernels_cycles_keeps_as_files(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with_files = [{"metalrt": "OFF"}]

    device, preferences, asked_for = look_on(
        Machine(), monkeypatch, tmp_path, with_files
    )

    assert device == "METAL"
    assert preferences.metalrt == "OFF"
    assert asked_for == []


@pytest.mark.parametrize("warm", [[], [{"metalrt": "AUTO"}], [{"metalrt": "ON"}]])
def test_look_on_metal_does_not_count_kernels_that_only_one_blender_can_use(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, warm: list[dict[str, Any]]
) -> None:
    device, preferences, asked_for = look_on(Machine(), monkeypatch, tmp_path, warm)

    assert device == "CPU"
    assert preferences.metalrt == "AUTO"
    assert asked_for == [{"metalrt": "OFF"}]


def test_look_on_another_gpu_leaves_the_preferences_as_they_are(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    optix = Machine(backend="OPTIX", devices=(FakeDevice("OPTIX"),))

    cold = look_on(optix, monkeypatch, tmp_path / "cold", [])
    warm = look_on(optix, monkeypatch, tmp_path / "warm", [{"metalrt": "AUTO"}])

    assert (cold[0], cold[1].metalrt, cold[2]) == ("CPU", "AUTO", [{"metalrt": "AUTO"}])
    assert (warm[0], warm[1].metalrt, warm[2]) == ("OPTIX", "AUTO", [])


def test_gpu_that_was_warm_before_kernel_sets_were_told_apart_stays_warm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    names = warm_up_functions(monkeypatch)
    state_file_of, kernel_set = names["state_file_of"], names["kernel_set"]

    assert kernel_set(SETTINGS_BEFORE, []) == SETTINGS_BEFORE
    assert state_file_of(kernel_set(SETTINGS_BEFORE, [])).name == WARM_BEFORE
    assert state_file_in(Path(), SETTINGS_BEFORE).name == WARM_BEFORE


def test_kernels_of_each_combination_of_features_have_a_state_of_their_own(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    names = warm_up_functions(monkeypatch)
    state_file_of, kernel_set = names["state_file_of"], names["kernel_set"]
    combinations = [
        [],
        ["motion_blur"],
        ["ray_tracing"],
        ["motion_blur", "ray_tracing"],
    ]

    kernels = [kernel_set(SETTINGS_BEFORE, features) for features in combinations]

    assert kernels[3] == {**SETTINGS_BEFORE, "features": ["motion_blur", "ray_tracing"]}
    assert len({state_file_of(of_one) for of_one in kernels}) == len(combinations)
    assert [state_file_of(of_one).name for of_one in kernels] == [
        state_file_in(Path(), of_one).name for of_one in kernels
    ]


@dataclass(frozen=True)
class FirstPreview:
    report: dict[str, Any]
    cache: Path
    state_file: Path
    start: dict[str, Any] = field(repr=False)

    @property
    def settings(self) -> dict[str, Any]:
        told = self.start["state"]
        return {name: told[name] for name in told if name != "state"}


def state_files(cache: Path) -> list[Path]:
    return sorted((cache / STATE_FOLDER).glob("*.json"))


def states(cache: Path) -> list[dict[str, Any]]:
    found = [json.loads(state_file.read_text()) for state_file in state_files(cache)]
    return sorted(found, key=lambda state: state.get("features", []))


def with_features(settings: dict[str, Any], *features: str) -> dict[str, Any]:
    return {**settings, "features": list(features)} if features else settings


def state_file_in(cache: Path, kernels: dict[str, Any]) -> Path:
    text = json.dumps(kernels, indent=2, sort_keys=True)
    name = hashlib.sha256(text.encode()).hexdigest()[:16]
    return cache / STATE_FOLDER / f"{name}.json"


def preview_with_a_gpu(
    blender: Path,
    tmp_path: Path,
    cache: Path,
    warm_up_script: Path | None = RECORDING_WARM_UP,
    gpu: str = "list_a_gpu",
    change: str = "",
    backend: str | None = None,
) -> dict[str, Any]:
    arguments: dict[str, Any] = dict(FAST)
    if warm_up_script:
        arguments["warm_up_script"] = str(warm_up_script)
    case = {
        "source": str(PREVIEW_SOURCE),
        "target": str(tmp_path / "previews" / "latest.jpg"),
        "arguments": arguments,
        "gpu": gpu,
        "change": change,
    }
    at_startup = GPU_IN_EVERY_BLENDER if gpu == "listed_at_startup" else None
    script = "warm_up_scenario.py"
    report = run_in_blender(blender, script, case, tmp_path, cache, at_startup, backend)
    assert all(report["ended"]), "A second Blender did not end and was stopped."
    return report


def on_a_machine_with_a_gpu(
    blender: Path, tmp_path: Path, hidden: bool, look: bool
) -> dict[str, Any]:
    case = {
        "source": str(PREVIEW_SOURCE),
        "target": str(tmp_path / "previews" / "latest.jpg"),
        "arguments": {**FAST, "warm_up_script": str(WARM_UP_SCRIPT)},
        "look": look,
    }
    script, cache = "machine_with_a_gpu_scenario.py", tmp_path / "cache"
    nothing_at_startup = None if hidden else tmp_path
    return run_in_blender(blender, script, case, tmp_path, cache, nothing_at_startup)


def second_blender(report: dict[str, Any], script: Path, state_file: Path) -> list[str]:
    return [
        report["blender"],
        "--background",
        "--factory-startup",
        "--python",
        str(script),
        "--",
        str(state_file),
    ]


def warm_up_in_a_second_blender(
    blender: Path, tmp_path: Path, kernels: dict[str, Any], **options: Any
) -> tuple[subprocess.CompletedProcess[str], Path]:
    cache = tmp_path / "cache"
    state_file = keep_state(cache, kernels, "warming")
    case = {"source": str(WARM_UP_SCRIPT), "state_file": str(state_file), **options}
    script = "second_blender_scenario.py"
    return start_blender(blender, script, case, tmp_path, cache), state_file


def keep_state(
    cache: Path, kernels: dict[str, Any], state: str, age: float = 0
) -> Path:
    state_file = state_file_in(cache, kernels)
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(json.dumps({**kernels, "state": state}))
    written = time.time() - age
    os.utime(state_file, (written, written))
    return state_file


def renders_of(tmp_path: Path, completed: subprocess.CompletedProcess[str]) -> Any:
    report_file = tmp_path / "report.json"
    assert report_file.is_file(), completed.stdout + completed.stderr
    return json.loads(report_file.read_text())["renders"]


@pytest.fixture(scope="module")
def first_preview(
    blender: Path,
    tmp_path_factory: pytest.TempPathFactory,
    request: pytest.FixtureRequest,
) -> FirstPreview:
    folder = tmp_path_factory.mktemp("first-preview")
    cache = folder / "cache"
    backend = getattr(request, "param", None)
    report = preview_with_a_gpu(blender, folder, cache, backend=backend)
    [state_file] = state_files(cache)
    start_file = state_file.with_suffix(".start")
    return FirstPreview(report, cache, state_file, json.loads(start_file.read_text()))


def test_preview_renders_on_the_cpu_while_the_gpu_has_not_rendered_on_this_machine(
    first_preview: FirstPreview,
) -> None:
    report = first_preview.report

    assert report["result"]["device"] == "CPU"
    assert report["during"]["cycles"]["device"] == "CPU"
    assert report["during"]["preferences"] == report["before"]["preferences"]
    assert report["after"]["cycles"] == report["before"]["cycles"]
    assert report["started"] == [
        second_blender(report, RECORDING_WARM_UP, first_preview.state_file)
    ]


def test_second_blender_starts_on_its_own_with_the_cache_folder_of_the_first(
    first_preview: FirstPreview,
) -> None:
    report, start = first_preview.report, first_preview.start

    assert start["arguments"] == report["started"][0][1:]
    assert start["blender"] == report["blender"]
    assert (start["background"], start["factory_startup"]) == (True, True)
    assert start["session"] != report["session"]
    assert start["cache"] == str(first_preview.cache)


@pytest.mark.parametrize("first_preview", [None, "METAL"], indirect=True)
def test_second_blender_is_told_the_gpu_settings_the_look_will_render_with(
    first_preview: FirstPreview, blender_version: str
) -> None:
    report, state = first_preview.report, first_preview.start["state"]
    preferences = dict(report["before"]["preferences"])
    devices = preferences.pop("devices")
    del preferences["bl_idname"]
    if report["backend"] == "METAL":
        preferences["metalrt"] = "OFF"

    assert report["before"]["preferences"]["metalrt"] == "AUTO"
    assert state["state"] == "warming"
    assert "features" not in state
    assert state["backend"] == report["backend"]
    assert state["blender"][0].startswith(blender_version)
    assert state["system"][:4] == [
        platform.system(),
        platform.release(),
        platform.version(),
        platform.machine(),
    ]
    assert state["preferences"] == preferences
    assert [state["backend"], True] in [device[1:] for device in state["devices"]]
    assert {(name, kind, use) for name, kind, use in state["devices"]} <= {
        (device["id"], device["type"], device["use"]) for device in devices
    }
    assert first_preview.state_file == state_file_in(
        first_preview.cache, first_preview.settings
    )


def test_preview_renders_on_the_gpu_once_a_second_blender_has_rendered_on_it(
    blender: Path, tmp_path: Path, first_preview: FirstPreview
) -> None:
    cache = tmp_path / "cache"
    keep_state(cache, first_preview.settings, "ready")

    report = preview_with_a_gpu(blender, tmp_path, cache)

    assert report["result"]["device"] == report["backend"]
    assert report["during"]["cycles"]["device"] == "GPU"
    assert report["during"]["preferences"]["compute_device_type"] == report["backend"]
    assert report["after"]["preferences"] == report["before"]["preferences"]
    assert report["after"]["cycles"] == report["before"]["cycles"]
    assert report["started"] == []


def test_preview_of_a_scene_with_other_kernels_renders_on_the_cpu_until_they_are_warm(
    blender: Path, tmp_path: Path, first_preview: FirstPreview
) -> None:
    cache = tmp_path / "cache"
    keep_state(cache, first_preview.settings, "ready")
    with_motion_blur = with_features(first_preview.settings, "motion_blur")

    report = preview_with_a_gpu(blender, tmp_path, cache, change=MOTION_BLUR)

    state_file = state_file_in(cache, with_motion_blur)
    assert report["result"]["device"] == "CPU"
    assert report["during"]["cycles"]["device"] == "CPU"
    assert report["during"]["render"]["use_motion_blur"] is True
    assert report["started"] == [second_blender(report, RECORDING_WARM_UP, state_file)]
    assert json.loads(state_file.read_text()) == {
        **with_motion_blur,
        "state": "warming",
    }


def test_preview_of_a_scene_with_other_kernels_renders_on_the_gpu_once_they_are_warm(
    blender: Path, tmp_path: Path, first_preview: FirstPreview
) -> None:
    cache = tmp_path / "cache"
    keep_state(cache, with_features(first_preview.settings, "motion_blur"), "ready")

    report = preview_with_a_gpu(blender, tmp_path, cache, change=MOTION_BLUR)

    assert report["result"]["device"] == report["backend"]
    assert report["during"]["cycles"]["device"] == "GPU"
    assert report["started"] == []


def test_kernels_that_are_warm_for_one_scene_do_not_count_for_a_plain_one(
    blender: Path, tmp_path: Path, first_preview: FirstPreview
) -> None:
    cache = tmp_path / "cache"
    keep_state(cache, with_features(first_preview.settings, "motion_blur"), "ready")

    report = preview_with_a_gpu(blender, tmp_path, cache)

    state_file = state_file_in(cache, first_preview.settings)
    assert report["result"]["device"] == "CPU"
    assert report["started"] == [second_blender(report, RECORDING_WARM_UP, state_file)]


@pytest.mark.parametrize(
    ("state", "seconds_until_the_next_try", "started"),
    [
        ("warming", 60, False),
        ("failed", 60, False),
        ("warming", -1, True),
        ("failed", -1, True),
    ],
)
def test_warm_up_that_did_not_get_ready_is_tried_again_after_a_quarter_of_an_hour(
    monkeypatch: pytest.MonkeyPatch,
    blender: Path,
    tmp_path: Path,
    first_preview: FirstPreview,
    state: str,
    seconds_until_the_next_try: int,
    started: bool,
) -> None:
    retry_seconds = warm_up_functions(monkeypatch)["RETRY_SECONDS"]
    cache = tmp_path / "cache"
    age = retry_seconds - seconds_until_the_next_try
    state_file = keep_state(cache, first_preview.settings, state, age)

    report = preview_with_a_gpu(blender, tmp_path, cache)

    again = [second_blender(report, RECORDING_WARM_UP, state_file)]
    assert retry_seconds == 15 * 60
    assert report["result"]["device"] == "CPU"
    assert report["started"] == (again if started else [])


def test_blender_of_the_tests_takes_no_gpu_of_the_machine_it_runs_on(
    blender: Path, tmp_path: Path
) -> None:
    report = on_a_machine_with_a_gpu(blender, tmp_path, hidden=True, look=True)

    listed = [device for devices in report["listed"].values() for device in devices]
    assert report["hidden"] is True
    assert listed == []
    assert report["picked"] == "CPU"
    assert report["device"] == "CPU"
    assert report["started"] == []
    assert state_files(tmp_path / "cache") == []


def test_blender_that_is_not_of_the_tests_would_take_the_gpu_of_that_machine(
    blender: Path, tmp_path: Path
) -> None:
    report = on_a_machine_with_a_gpu(blender, tmp_path, hidden=False, look=False)

    assert report["hidden"] is False
    assert ["METAL GPU of this machine", "METAL", True] in report["listed"]["METAL"]
    assert report["picked"] in {"OPTIX", "CUDA", "METAL"}


def test_preview_without_a_gpu_starts_no_second_blender(
    blender: Path, tmp_path: Path
) -> None:
    cache = tmp_path / "cache"

    report = preview_with_a_gpu(
        blender, tmp_path, cache, gpu="switch_gpus_off", change=MOTION_BLUR
    )

    assert report["result"]["device"] == "CPU"
    assert report["started"] == []
    assert state_files(cache) == []


def test_preview_takes_the_gpu_as_it_is_set_when_no_warm_up_script_is_given(
    blender: Path, tmp_path: Path
) -> None:
    cache = tmp_path / "cache"

    report = preview_with_a_gpu(blender, tmp_path, cache, warm_up_script=None)

    assert report["result"]["device"] == report["backend"]
    assert report["during"]["cycles"]["device"] == "GPU"
    assert report["started"] == []
    assert state_files(cache) == []


def test_preview_renders_on_the_cpu_when_the_state_of_the_warm_up_cannot_be_kept(
    blender: Path, tmp_path: Path
) -> None:
    cache = tmp_path / "cache"
    cache.write_text("a file where the folder would be")

    report = preview_with_a_gpu(blender, tmp_path, cache)

    assert report["result"]["device"] == "CPU"
    assert Path(report["result"]["path"]).read_bytes().startswith(JPEG_MAGIC)
    assert report["started"] == []


@pytest.mark.parametrize(
    ("change", "asked", "failed"),
    [("", [], [[]]), (MOTION_BLUR, ["motion_blur"], [[], ["motion_blur"]])],
)
def test_second_blender_says_when_it_cannot_render_on_the_gpu(
    blender: Path,
    tmp_path: Path,
    change: str,
    asked: list[str],
    failed: list[list[str]],
) -> None:
    cache = tmp_path / "cache"

    report = preview_with_a_gpu(blender, tmp_path, cache, WARM_UP_SCRIPT, change=change)

    found = states(cache)
    backend = report["backend"]
    [started] = report["started"]
    assert report["result"]["device"] == "CPU"
    assert started[:-1] == second_blender(report, WARM_UP_SCRIPT, Path())[:-1]
    assert json.loads(Path(started[-1]).read_text()).get("features", []) == asked
    assert [state.get("features", []) for state in found] == failed
    assert {state["state"] for state in found} == {"failed"}
    assert {state["error"] for state in found} == {
        f"RuntimeError: The second Blender rendered on CPU, not on {backend}."
    }
    assert all(state["seconds"] > 0 for state in found)


@pytest.mark.parametrize("backend", [None, "METAL"])
@pytest.mark.parametrize(
    ("change", "combinations"),
    [("", [[]]), (MOTION_BLUR, [[], ["motion_blur"]])],
)
def test_look_takes_the_gpu_after_the_second_blender_it_started_has_rendered_on_it(
    blender: Path,
    tmp_path: Path,
    change: str,
    combinations: list[list[str]],
    backend: str | None,
) -> None:
    cache = tmp_path / "cache"

    def look() -> dict[str, Any]:
        gpu = "listed_at_startup"
        return preview_with_a_gpu(
            blender, tmp_path, cache, WARM_UP_SCRIPT, gpu, change, backend
        )

    first = look()
    found = states(cache)
    second = look()

    set_before = second["before"]["preferences"]["metalrt"]
    on_metal = second["backend"] == "METAL"
    without_metalrt = "OFF" if on_metal else set_before
    assert backend in (None, second["backend"])
    assert first["result"]["device"] == "CPU"
    assert first["during"]["preferences"] == first["before"]["preferences"]
    assert len(first["started"]) == 1
    assert [state.get("features", []) for state in found] == combinations
    assert [state["state"] for state in found] == ["ready"] * len(combinations)
    assert {state["preferences"]["metalrt"] for state in found} == {without_metalrt}
    assert second["result"]["device"] == second["backend"]
    assert second["during"]["cycles"]["device"] == "GPU"
    assert second["during"]["preferences"]["metalrt"] == without_metalrt
    assert second["after"]["preferences"] == second["before"]["preferences"]
    assert set_before == "AUTO"
    assert second["started"] == []


def test_second_blender_renders_a_small_preview_on_the_gpu_as_the_first_has_it_set(
    blender: Path, tmp_path: Path, first_preview: FirstPreview
) -> None:
    settings = first_preview.settings
    told = {**settings, "preferences": {**settings["preferences"], "peer_memory": True}}

    completed, state_file = warm_up_in_a_second_blender(blender, tmp_path, told)

    [render] = renders_of(tmp_path, completed)
    during = render["settings"]
    state = json.loads(state_file.read_text())
    assert state == {**told, "state": "ready", "seconds": state["seconds"]}
    assert state["seconds"] > 0
    assert during["preferences"]["compute_device_type"] == told["backend"]
    assert during["preferences"]["peer_memory"] is True
    assert during["cycles"]["device"] == "GPU"
    assert during["cycles"]["samples"] == 1
    assert (during["render"]["resolution_x"], during["render"]["resolution_y"]) == (
        64,
        64,
    )
    assert state_files(tmp_path / "cache") == [state_file]
    assert not list((tmp_path / "tmp").rglob("*.jpg"))


def test_second_blender_renders_every_combination_of_the_features_smallest_first(
    blender: Path, tmp_path: Path, first_preview: FirstPreview
) -> None:
    settings = first_preview.settings
    told = with_features(settings, "motion_blur", "ray_tracing")

    completed, _ = warm_up_in_a_second_blender(blender, tmp_path, told)

    renders = renders_of(tmp_path, completed)
    switched_on = [
        (
            render["settings"]["render"]["use_motion_blur"],
            "Occluded" in render["rendered"],
        )
        for render in renders
    ]
    found = states(tmp_path / "cache")
    assert switched_on == [(False, False), (True, False), (False, True), (True, True)]
    assert [state.pop("seconds") > 0 for state in found] == [True] * 4
    assert found == [
        {**settings, "state": "ready"},
        {**with_features(settings, "motion_blur"), "state": "ready"},
        {**told, "state": "ready"},
        {**with_features(settings, "ray_tracing"), "state": "ready"},
    ]
    assert {render["settings"]["cycles"]["device"] for render in renders} == {"GPU"}


def test_second_blender_leaves_out_a_combination_that_is_warm(
    blender: Path, tmp_path: Path, first_preview: FirstPreview
) -> None:
    settings, cache = first_preview.settings, tmp_path / "cache"
    warm = [settings, with_features(settings, "ray_tracing")]
    told = with_features(settings, "motion_blur", "ray_tracing")
    kept = [keep_state(cache, kernels, "ready") for kernels in warm]
    before = [state_file.read_text() for state_file in kept]

    completed, state_file = warm_up_in_a_second_blender(blender, tmp_path, told)

    switched_on = [
        (
            render["settings"]["render"]["use_motion_blur"],
            "Occluded" in render["rendered"],
        )
        for render in renders_of(tmp_path, completed)
    ]
    assert switched_on == [(True, False), (True, True)]
    assert [state_file.read_text() for state_file in kept] == before
    assert json.loads(state_file.read_text())["state"] == "ready"
    assert len(state_files(cache)) == 4


def test_second_blender_ends_itself_when_the_warm_up_takes_too_long(
    blender: Path, tmp_path: Path, first_preview: FirstPreview
) -> None:
    settings = first_preview.settings
    told = with_features(settings, "motion_blur")

    completed, _ = warm_up_in_a_second_blender(
        blender, tmp_path, told, limit_seconds=LIMIT_SECONDS
    )

    assert completed.returncode == 1
    assert not (tmp_path / "report.json").exists()
    assert states(tmp_path / "cache") == [
        {**settings, "state": "warming"},
        {**told, "state": "warming"},
    ]
