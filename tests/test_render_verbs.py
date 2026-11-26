import io
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import pytest
from PIL import Image

from blendercloud.backends.local import closed_key
from blendercloud.cli import main
from blendercloud.core.job import frame_key, job_prefix, video_key
from blendercloud.core.live_blender import PORT_VARIABLE, LiveBlender
from blendercloud.core.local_storage import LocalFolderStorage
from blendercloud.core.snapshot import read_manifest
from blendercloud.core.storage import Storage
from blendercloud.operations import (
    BLENDER_VARIABLE,
    FFMPEG_VARIABLE,
    STORAGE_VARIABLE,
)

BCLOUD = Path(sys.executable).with_name("bcloud")
BCLOUD_TIMEOUT_SECONDS = 120
WAIT_SECONDS = 120
MAX_MEAN_CHANNEL_ERROR = 6
OPEN = """
import bpy

bpy.ops.wm.open_mainfile(filepath={path!r}, load_ui=False)
"""
ANIMATE_24_FRAMES_AT_23_976 = """
import bpy

scene = bpy.context.scene
scene.frame_end = 24
scene.render.fps = 24
scene.render.fps_base = 1.001
cube = bpy.data.objects["Cube"]
cube.keyframe_insert("rotation_euler", frame=1)
cube.rotation_euler.z = 3
cube.keyframe_insert("rotation_euler", frame=24)
"""
ADD_CLOTH = """
import bpy

bpy.data.objects["Cube"].modifiers.new("Cloth", "CLOTH")
"""
USE_IMAGE = """
import bpy

bpy.data.images.load({path!r}).use_fake_user = True
"""

Bcloud = Callable[..., tuple[int, str, str]]


def frame_image(size: tuple[int, int] = (16, 16)) -> bytes:
    data = io.BytesIO()
    Image.new("RGB", size, (128, 128, 128)).save(data, format="PNG")
    return data.getvalue()


def wait_until(condition: Callable[[], bool], what: str) -> None:
    deadline = time.monotonic() + WAIT_SECONDS
    while not condition():
        if time.monotonic() > deadline:
            pytest.fail(f"Gave up waiting until {what}")
        time.sleep(0.02)


def keys(storage: Storage, job_id: str) -> list[str]:
    return [stored.key for stored in storage.list(job_prefix(job_id))]


@pytest.fixture
def storage_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "storage"
    monkeypatch.setenv(STORAGE_VARIABLE, str(root))
    return root


@pytest.fixture
def storage(storage_root: Path) -> Storage:
    return LocalFolderStorage(storage_root)


@pytest.fixture
def bcloud(capsys: pytest.CaptureFixture[str]) -> Bcloud:
    def run(*arguments: object) -> tuple[int, str, str]:
        exit_status = main([str(argument) for argument in arguments])
        captured = capsys.readouterr()
        return exit_status, captured.out, captured.err

    return run


@pytest.fixture
def open_scene(
    scratch_blender: LiveBlender, scene_file: Path, monkeypatch: pytest.MonkeyPatch
) -> LiveBlender:
    scratch_blender.run(OPEN.format(path=str(scene_file)))
    monkeypatch.setenv(PORT_VARIABLE, str(scratch_blender.port))
    return scratch_blender


def test_open_scene_goes_from_snapshot_to_a_playable_video_through_the_verbs(
    open_scene: LiveBlender,
    scene_size: tuple[int, int],
    blender: Path,
    ffmpeg: Path,
    probe_video: Callable[[Path], dict[str, Any]],
    read_pixels: Callable[[Path], bytes],
    tmp_path: Path,
) -> None:
    open_scene.run(ANIMATE_24_FRAMES_AT_23_976)
    storage = LocalFolderStorage(tmp_path / "storage")
    environment = {
        **os.environ,
        PORT_VARIABLE: str(open_scene.port),
        STORAGE_VARIABLE: str(tmp_path / "storage"),
        BLENDER_VARIABLE: str(blender),
        FFMPEG_VARIABLE: str(ffmpeg),
    }

    def bcloud(*arguments: object) -> dict[str, Any]:
        completed = subprocess.run(
            [BCLOUD, *map(str, arguments)],
            env=environment,
            capture_output=True,
            text=True,
            timeout=BCLOUD_TIMEOUT_SECONDS,
        )
        assert completed.returncode == 0, completed.stderr
        return json.loads(completed.stdout)

    snapshot = bcloud("snapshot")
    job = bcloud("submit", snapshot["snapshot_id"])
    job_id = job["job_id"]
    try:
        seen = [bcloud("status", job_id)]
        deadline = time.monotonic() + WAIT_SECONDS
        while seen[-1]["state"] in ("rendering", "stitching"):
            assert time.monotonic() < deadline, seen[-1]
            seen.append(bcloud("status", job_id))
        preview = bcloud("preview", job_id, "--frame", 12, "--output", tmp_path / "12")
        video = bcloud("video", job_id)
    finally:
        bcloud("cancel", job_id)
        wait_until(
            lambda: closed_key(job_id) in keys(storage, job_id), "the job has ended"
        )

    width, height = scene_size
    assert (snapshot["frame_start"], snapshot["frame_end"]) == (1, 24)
    assert snapshot["resolution"] == [width, height]
    assert snapshot["findings"] == []
    assert job == {
        "job_id": job_id,
        "snapshot_id": snapshot["snapshot_id"],
        "frame_start": 1,
        "frame_end": 24,
        "frame_rate": 24 / 1.001,
    }
    assert seen[0]["state"] == "rendering"
    assert seen[-1] == {
        "job_id": job_id,
        "state": "done",
        "frames_done": 24,
        "frames_total": 24,
        "last_error": None,
    }
    assert [status["frames_done"] for status in seen] == sorted(
        status["frames_done"] for status in seen
    )
    assert preview == {
        "job_id": job_id,
        "frame": 12,
        "image": str(tmp_path / "12"),
        "width": width,
        "height": height,
    }
    frame = tmp_path / "12.png"
    storage.get_file(frame_key(job_id, 12), frame)
    shown, rendered = read_pixels(tmp_path / "12"), read_pixels(frame)
    error = sum(abs(a - b) for a, b in zip(shown, rendered, strict=True))
    assert error / len(rendered) < MAX_MEAN_CHANNEL_ERROR
    played = Path(unquote(urlparse(video["link"]).path))
    assert video["link"].startswith("file://")
    assert played == tmp_path / "storage" / video_key(job_id)
    assert probe_video(played) == {
        "codec_name": "h264",
        "pix_fmt": "yuv420p",
        "width": width,
        "height": height,
        "r_frame_rate": "24000/1001",
        "nb_read_frames": "24",
        "color_space": "bt709",
    }
    assert (video["size"], video["duration"]) == (played.stat().st_size, 1.001)


def test_scene_that_is_not_ready_is_not_saved_unless_forced(
    open_scene: LiveBlender, storage: Storage, bcloud: Bcloud
) -> None:
    open_scene.run(ADD_CLOTH)

    refused = bcloud("snapshot")
    stored_when_refused = list(storage.list())
    exit_status, forced, _ = bcloud("snapshot", "--force")

    assert refused == (
        1,
        "",
        "bcloud snapshot: The scene is not ready to render on a worker.\n"
        "error: Simulations need a bake that is stored in the scene file: "
        "Cube: Cloth is not baked.\n"
        "Fix the scene, or save the snapshot as it is with --force.\n",
    )
    assert stored_when_refused == []
    assert exit_status == 0
    saved = json.loads(forced)
    assert [finding["check"] for finding in saved["findings"]] == ["simulation"]
    assert read_manifest(storage, saved["snapshot_id"]).findings[0].severity == "error"


def test_files_from_outside_the_project_folder_are_named_only_when_it_is_given(
    open_scene: LiveBlender,
    scene_file: Path,
    storage: Storage,
    bcloud: Bcloud,
    tmp_path: Path,
) -> None:
    download = tmp_path / "downloads" / "sky.png"
    download.parent.mkdir()
    download.write_bytes(frame_image())
    open_scene.run(USE_IMAGE.format(path=str(download)))

    _, without_project, _ = bcloud("snapshot")
    _, with_project, _ = bcloud("snapshot", "--project", scene_file.parent)

    assert json.loads(without_project)["findings"] == []
    assert json.loads(with_project)["findings"] == [
        {
            "severity": "warning",
            "check": "outside_project",
            "message": (
                "The snapshot holds files from outside the project folder "
                f"{scene_file.parent}: {download}."
            ),
        }
    ]
    assert "files" not in json.loads(with_project)
