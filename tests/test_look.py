import json
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from importlib.resources import files
from pathlib import Path
from typing import Any

import pytest

from blendercloud.core.live_blender import BlenderError, LiveBlender
from blendercloud.core.look import look

JPEG_MAGIC = b"\xff\xd8\xff"
MAX_VIEWPORT_SIZE = 1024
SCRIPTS = files("blendercloud.blender_scripts")
VIEWPORT_SOURCE = SCRIPTS.joinpath("viewport.py").read_text()
PREVIEW_SOURCE = SCRIPTS.joinpath("preview.py").read_text()
WARM_UP_SCRIPT = Path(str(SCRIPTS.joinpath("warm_gpu.py")))
BYTES_THE_BLENDER_LAB_ADDON_READS_AT_ONCE = 4096
LONG_PATH_OF_AN_INSTALLED_SCRIPT = 200

VIEWPORT = """
import bpy

window = bpy.context.window_manager.windows[0]
space = next(area for area in window.screen.areas if area.type == "VIEW_3D").spaces.active
"""
STATE = f"""
{VIEWPORT}
result = {{
    "images": sorted(image.name for image in bpy.data.images),
    "unsaved_changes": bpy.data.is_dirty,
    "engine": window.scene.render.engine,
    "shading": space.shading.type,
}}
"""
SHOW = f"""
{VIEWPORT}
window.scene.render.engine = {{engine!r}}
space.shading.type = {{shading!r}}
"""

ON_A_MACHINE_WITH_A_GPU = f"""
{PREVIEW_SOURCE}
import sys

hidden = sys.modules["hide_the_gpus"]
of_this_machine = hidden.devices_of_this_machine
cpu = ("CPU", "CPU", "CPU", False, False, True, False, True)
hidden.devices_of_this_machine = lambda backend: (
    ("A GPU", backend, "GPU", False, False, True, False, True),
    cpu,
)
preferences = bpy.context.preferences.addons["cycles"].preferences
try:
    preferences.refresh_devices()
    result = {{
        "listed": sorted({{device.type for device in preferences.devices}}),
        "picked": pick_device(preferences),
    }}
finally:
    hidden.devices_of_this_machine = of_this_machine
"""

DescribeImage = Callable[[bytes], dict[str, Any]]
AddonAnswering = Callable[
    [bytes | None], AbstractContextManager[tuple[int, list[bytes]]]
]


def capture_viewport(
    blender: LiveBlender, path: Path, **options: Any
) -> dict[str, Any]:
    arguments = [
        repr(str(path)),
        *(f"{name}={value!r}" for name, value in options.items()),
    ]
    return blender.run(
        f"{VIEWPORT_SOURCE}\n\nresult = capture_viewport({', '.join(arguments)})\n"
    )


@pytest.mark.parametrize("fixture", ["live_blender", "windowed_blender"])
def test_render_look_is_a_half_resolution_jpeg_of_the_scene(
    request: pytest.FixtureRequest,
    describe_image: DescribeImage,
    preview_size: list[int],
    fixture: str,
) -> None:
    seen = look("render", request.getfixturevalue(fixture))

    assert seen.image.startswith(JPEG_MAGIC)
    assert seen.image == seen.path.read_bytes()
    assert seen.seconds > 0
    description = describe_image(seen.image)
    assert description["size"] == preview_size
    assert description["brightness"] > 0.1


@pytest.mark.parametrize(
    "fixture", ["live_blender", "windowed_blender", "community_blender"]
)
def test_look_in_a_blender_of_the_tests_takes_no_gpu_of_the_machine_it_runs_on(
    request: pytest.FixtureRequest, fixture: str
) -> None:
    blender = request.getfixturevalue(fixture)

    found = blender.run(ON_A_MACHINE_WITH_A_GPU)

    assert found == {"listed": ["CPU"], "picked": "CPU"}


def requests_of_a_look(
    addon_answering: AddonAnswering, tmp_path: Path, mode: str
) -> list[bytes]:
    image = tmp_path / "latest.jpg"
    image.write_bytes(JPEG_MAGIC)
    seen = {"status": "ok", "result": {"path": str(image), "seconds": 0.5}}
    with addon_answering(json.dumps(seen).encode() + b"\0") as (port, requests):
        look(mode, LiveBlender(port=port))
    return requests


def test_render_look_tells_blender_which_script_warms_a_gpu_up(
    addon_answering: AddonAnswering, tmp_path: Path
) -> None:
    [request] = requests_of_a_look(addon_answering, tmp_path, "render")

    code = json.loads(request.rstrip(b"\0"))["code"]
    call = f"render_preview(warm_up_script={str(WARM_UP_SCRIPT)!r})"
    assert code.startswith(SCRIPTS.joinpath("preview.py").read_text())
    assert code.endswith(f"\nresult = {call}\n")
    assert WARM_UP_SCRIPT.is_file()


@pytest.mark.parametrize(
    ("mode", "path_in_the_code"), [("viewport", ""), ("render", str(WARM_UP_SCRIPT))]
)
def test_code_of_a_look_reaches_the_blender_lab_addon_in_one_read(
    addon_answering: AddonAnswering, tmp_path: Path, mode: str, path_in_the_code: str
) -> None:
    [request] = requests_of_a_look(addon_answering, tmp_path, mode)

    with_a_long_path = (
        len(request)
        - len(path_in_the_code)
        + (LONG_PATH_OF_AN_INSTALLED_SCRIPT if path_in_the_code else 0)
    )
    assert path_in_the_code.encode() in request
    assert with_a_long_path <= BYTES_THE_BLENDER_LAB_ADDON_READS_AT_ONCE


def test_viewport_look_is_a_jpeg_of_the_3d_viewport(
    windowed_blender: LiveBlender, describe_image: DescribeImage
) -> None:
    seen = look("viewport", windowed_blender)

    assert seen.image.startswith(JPEG_MAGIC)
    assert seen.image == seen.path.read_bytes()
    assert seen.seconds > 0
    description = describe_image(seen.image)
    width, height = description["size"]
    assert 100 < height < width <= MAX_VIEWPORT_SIZE
    assert description["brightness"] > 0.1


def test_each_look_replaces_the_one_before_it(windowed_blender: LiveBlender) -> None:
    render = look("render", windowed_blender)
    viewport = look("viewport", windowed_blender)

    assert render.image != viewport.image
    assert render.path == viewport.path
    assert render.path.read_bytes() == viewport.image
    assert list(render.path.parent.iterdir()) == [render.path]


@pytest.mark.parametrize("mode", ["render", "viewport"])
def test_look_leaves_blender_as_it_was(
    windowed_blender: LiveBlender, mode: str
) -> None:
    before = windowed_blender.run(STATE)

    look(mode, windowed_blender)

    assert windowed_blender.run(STATE) == before
    assert before["unsaved_changes"] is False


def test_viewport_look_needs_a_blender_with_a_window(live_blender: LiveBlender) -> None:
    with pytest.raises(BlenderError, match="runs without a window"):
        look("viewport", live_blender)


def test_rendered_view_of_cycles_is_drawn_solid_and_stays_as_it_was(
    windowed_blender: LiveBlender, describe_image: DescribeImage
) -> None:
    before = windowed_blender.run(STATE)
    solid = look("viewport", windowed_blender)
    windowed_blender.run(SHOW.format(engine="CYCLES", shading="RENDERED"))
    try:
        rendered = look("viewport", windowed_blender)
        after = windowed_blender.run(STATE)
    finally:
        windowed_blender.run(
            SHOW.format(engine=before["engine"], shading=before["shading"])
        )

    assert (before["engine"], before["shading"]) == ("BLENDER_EEVEE", "SOLID")
    assert (after["engine"], after["shading"]) == ("CYCLES", "RENDERED")
    assert describe_image(rendered.image)["middle"] == pytest.approx(
        describe_image(solid.image)["middle"], abs=0.01
    )


def test_viewport_capture_is_scaled_down_to_the_size_asked_for(
    windowed_blender: LiveBlender, describe_image: DescribeImage, tmp_path: Path
) -> None:
    full = describe_image(look("viewport", windowed_blender).image)["size"]
    target = tmp_path / "new folder" / "small.jpg"

    result = capture_viewport(windowed_blender, target, max_size=200)

    assert result["path"] == str(target)
    assert result["shading"] == "SOLID"
    width, height = describe_image(target.read_bytes())["size"]
    assert width == 200
    assert height == pytest.approx(200 * full[1] / full[0], abs=1)


def test_viewport_capture_that_cannot_be_put_in_place_leaves_nothing_behind(
    windowed_blender: LiveBlender, tmp_path: Path
) -> None:
    target = tmp_path / "captures" / "latest.jpg"
    target.mkdir(parents=True)
    before = windowed_blender.run(STATE)

    with pytest.raises(BlenderError, match="IsADirectoryError"):
        capture_viewport(windowed_blender, target)

    assert list(target.parent.iterdir()) == [target]
    assert list(target.iterdir()) == []
    assert windowed_blender.run(STATE) == before


@dataclass
class BlenderOnAnotherMachine:
    codes: list[str] = field(default_factory=list)
    files_read: list[str] = field(default_factory=list)

    def script(self, name: str) -> str:
        return f"/there/scripts/{name}"

    def read_file(self, path: str) -> bytes:
        self.files_read.append(path)
        return b"image from there"

    def run(self, code: str) -> dict[str, Any]:
        self.codes.append(code)
        return {"path": "/there/previews/latest.jpg", "seconds": 0.5}


@pytest.mark.parametrize("mode", ["viewport", "render"])
def test_look_reads_its_image_through_the_blender_it_asked(mode: str) -> None:
    blender = BlenderOnAnotherMachine()

    found = look(mode, blender)

    assert found.image == b"image from there"
    assert blender.files_read == ["/there/previews/latest.jpg"]
    assert found.path == Path("/there/previews/latest.jpg")
    assert found.seconds == 0.5


def test_render_look_names_the_warm_up_script_where_its_blender_has_it() -> None:
    blender = BlenderOnAnotherMachine()

    look("render", blender)

    [code] = blender.codes
    assert code.endswith(
        "\nresult = render_preview(warm_up_script='/there/scripts/warm_gpu.py')\n"
    )


def test_live_blender_has_its_scripts_and_files_on_this_machine(tmp_path: Path) -> None:
    image = tmp_path / "latest.jpg"
    image.write_bytes(b"image from here")
    blender = LiveBlender()

    assert blender.read_file(str(image)) == b"image from here"
    assert blender.script("warm_gpu.py") == str(WARM_UP_SCRIPT)
