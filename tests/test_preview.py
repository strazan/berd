import json
import os
import re
import runpy
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
PREVIEW_SOURCE = REPO_ROOT / "src" / "blendercloud" / "blender_scripts" / "preview.py"
BLENDER_SCRIPTS = Path(__file__).resolve().parent / "blender_scripts"
AGENT_DIR = REPO_ROOT / "agent"
RULE = AGENT_DIR / "fast-preview.md"
REGISTRATION = 'bpy.app.driver_namespace["render_preview"] = render_preview\n'
JPEG_MAGIC = b"\xff\xd8\xff"
PREVIOUS_PREVIEW = b"previous preview"
FAST = {"samples": 1, "percent": 10}

FINAL_SETTINGS = [
    ["render.resolution_x", 1920],
    ["render.resolution_y", 1080],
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


def run_in_blender(
    blender: Path, script: str, case: dict[str, Any], tmp_path: Path
) -> Any:
    case_file = tmp_path / "case.json"
    report_file = tmp_path / "report.json"
    temporary = tmp_path / "tmp"
    temporary.mkdir()
    case_file.write_text(json.dumps({**case, "report": str(report_file)}))
    completed = subprocess.run(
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
        env={**os.environ, "TMPDIR": str(temporary)},
    )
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
    assert report["result"]["device"] in {"CPU", "OPTIX", "CUDA", "METAL"}
    assert report["result"]["seconds"] > 0
    assert target.read_bytes().startswith(JPEG_MAGIC)
    assert report["image"]["size"] == [960, 540]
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


def rule_body(path: Path) -> str:
    return re.sub(r"\A---\n.*?\n---\n\n", "", path.read_text(), flags=re.DOTALL)


def rule_code() -> list[str]:
    return re.findall(r"```python\n(.*?)```", RULE.read_text(), flags=re.DOTALL)


def test_rule_carries_the_preview_function() -> None:
    definition, _ = rule_code()

    assert definition == f"{PREVIEW_SOURCE.read_text()}\n\n{REGISTRATION}"


@pytest.mark.parametrize("form", ["fast-preview.mdc", "fast-preview/SKILL.md"])
def test_every_form_of_the_rule_has_the_same_text(form: str) -> None:
    assert (AGENT_DIR / form).read_text().startswith("---\n")
    assert rule_body(AGENT_DIR / form) == RULE.read_text()


def test_rule_code_renders_a_preview_through_a_run_python_tool(
    blender: Path, tmp_path: Path
) -> None:
    definition, check = rule_code()

    calls = run_in_blender(
        blender, "run_python_tool.py", {"snippets": [definition, check]}, tmp_path
    )

    result = calls[1]["result"]
    preview = tmp_path / "tmp" / "blendercloud-previews" / "latest.jpg"
    assert result["path"] == str(preview)
    assert result["path"] in calls[1]["printed"]
    assert preview.read_bytes().startswith(JPEG_MAGIC)
