import json
import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

import fetch_blender

BLENDER_OVERRIDE_VARIABLE = "BLENDERCLOUD_BLENDER"
BLENDER_TIMEOUT_SECONDS = 120
SCENE_SIZE = (96, 54)
BUILD_SCENE = """
import sys

import bpy

path, width, height = sys.argv[sys.argv.index("--") + 1 :]
scene = bpy.context.scene
scene.render.engine = "CYCLES"
scene.cycles.samples = 4
scene.cycles.use_denoising = False
scene.render.resolution_x = int(width)
scene.render.resolution_y = int(height)
scene.render.resolution_percentage = 100
scene.render.image_settings.media_type = "VIDEO"
scene.render.use_stamp_frame = True
cube = bpy.data.objects["Cube"]
cube.location.x = -2
cube.keyframe_insert("location", frame=1)
cube.location.x = 2
cube.keyframe_insert("location", frame=4)
bpy.ops.wm.save_as_mainfile(filepath=path)
"""
VIDEO_STREAM_ENTRIES = (
    "stream=codec_name,pix_fmt,width,height,r_frame_rate,nb_read_frames,color_space"
)


def media_tool(name: str) -> Path:
    executable = shutil.which(name)
    if executable is None:
        pytest.fail(f"No {name} on PATH. Install ffmpeg to run the video tests.")
    return Path(executable)


@pytest.fixture(scope="session")
def blender_version() -> str:
    return fetch_blender.pinned_version()


@pytest.fixture(scope="session")
def blender() -> Path:
    override = os.environ.get(BLENDER_OVERRIDE_VARIABLE)
    executable = Path(override) if override else fetch_blender.pinned_build().executable
    if not executable.is_file():
        pytest.fail(
            f"No Blender at {executable}. Run `uv run python scripts/fetch_blender.py` "
            f"or point {BLENDER_OVERRIDE_VARIABLE} at a Blender executable."
        )
    return executable


@pytest.fixture(scope="session")
def scene_size() -> tuple[int, int]:
    return SCENE_SIZE


@pytest.fixture(scope="session")
def scene_file(blender: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("scene") / "scene.blend"
    subprocess.run(
        [
            blender,
            "--background",
            "--factory-startup",
            "--python-exit-code",
            "1",
            "--python-expr",
            BUILD_SCENE,
            "--",
            path,
            *map(str, SCENE_SIZE),
        ],
        check=True,
        capture_output=True,
        timeout=BLENDER_TIMEOUT_SECONDS,
    )
    return path


@pytest.fixture(scope="session")
def ffmpeg() -> Path:
    return media_tool("ffmpeg")


@pytest.fixture(scope="session")
def read_pixels(ffmpeg: Path) -> Callable[[Path], bytes]:
    def read(media: Path) -> bytes:
        return subprocess.run(
            [
                ffmpeg,
                "-v",
                "error",
                "-i",
                media,
                "-f",
                "rawvideo",
                "-pix_fmt",
                "rgb24",
                "-",
            ],
            check=True,
            capture_output=True,
        ).stdout

    return read


@pytest.fixture(scope="session")
def probe_video() -> Callable[[Path], dict[str, Any]]:
    ffprobe = media_tool("ffprobe")

    def probe(video: Path) -> dict[str, Any]:
        completed = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-count_frames",
                "-select_streams",
                "v:0",
                "-show_entries",
                VIDEO_STREAM_ENTRIES,
                "-of",
                "json",
                video,
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        (stream,) = json.loads(completed.stdout)["streams"]
        return stream

    return probe
