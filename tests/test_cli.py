import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from importlib.metadata import version
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import pytest
from PIL import Image

from blendercloud import cli, operations, workstation_blender
from blendercloud.backends.job_process import closed_key, open_key
from blendercloud.backends.local import (
    BLENDER_VARIABLE,
    FFMPEG_VARIABLE,
    NO_GPU_TO_GIVE_HERE,
)
from blendercloud.backends.modal_app import SOURCE_TAG, VERSION_TAG, stamp
from blendercloud.cli import main
from blendercloud.core.job import (
    NO_GPU,
    Chunk,
    Device,
    JobSpec,
    cancel_key,
    device_record,
    device_record_key,
    frame_key,
    job_prefix,
    spec_key,
    video_key,
    video_seconds,
)
from blendercloud.core.live_blender import PORT_VARIABLE, LiveBlender
from blendercloud.core.local_storage import LocalFolderStorage
from blendercloud.core.modal_storage import ModalVolumeStorage
from blendercloud.core.snapshot import (
    Manifest,
    PackedFile,
    manifest_key,
    read_manifest,
    scene_key,
)
from blendercloud.core.storage import Storage
from blendercloud.core.storage_setting import STORAGE_VARIABLE
from blendercloud.workstation import WORKSTATION_VARIABLE

BCLOUD = Path(sys.executable).with_name("bcloud")
BCLOUD_TIMEOUT_SECONDS = 120
WAIT_SECONDS = 120
MAX_MEAN_CHANNEL_ERROR = 6
LATER_SECONDS = 0.3
SOON_SECONDS = 1.5
TIMES = ("seconds_running", "seconds_left")
JOB_ID = "5c07d2e9a1b4"
SNAPSHOT_ID = "3f9a1c0b77e2"
SPEC = JobSpec(
    snapshot_id=SNAPSHOT_ID,
    blender_version="5.2.5",
    frame_start=3,
    frame_end=10,
    frame_rate=24,
)
JPEG_MAGIC = b"\xff\xd8\xff"
RENDER_VERBS = ["snapshot", "submit", "status", "preview", "video", "cancel"]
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


def store_snapshot(storage: Storage, blender_version: str) -> None:
    manifest = Manifest(
        snapshot_id=SNAPSHOT_ID,
        created_at="2026-11-25T23:10:00+00:00",
        blender_version=blender_version,
        source=None,
        scene="Scene",
        engine="CYCLES",
        frame_start=1,
        frame_end=2,
        frame_step=1,
        frame_rate=24,
        resolution=(16, 16),
        size=5,
        sha256="ab" * 32,
        files=(PackedFile(path="scene.blend", size=5, sha256="cd" * 32),),
        findings=(),
    )
    storage.put(scene_key(SNAPSHOT_ID), b"scene")
    storage.put(manifest_key(SNAPSHOT_ID), manifest.to_json().encode())


def store_job(storage: Storage, frames: tuple[int, ...] = ()) -> None:
    storage.put(spec_key(JOB_ID), SPEC.to_json().encode())
    for frame in frames:
        storage.put(frame_key(JOB_ID, frame), frame_image())


def progress(status: dict[str, Any]) -> dict[str, Any]:
    beside = (
        *TIMES,
        "rendered_on",
        "estimated_seconds",
        "estimated_cost",
        "gpu",
        "waiting_for_a_worker",
    )
    return {name: value for name, value in status.items() if name not in beside}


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


def test_bcloud_without_a_command_exits_with_its_usage(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exit_:
        main([])

    assert exit_.value.code == 2
    assert "usage: bcloud" in capsys.readouterr().err


def test_version_is_the_one_the_app_on_modal_is_stamped_with(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exit_:
        main(["--version"])

    stamped = stamp()
    assert exit_.value.code == 0
    assert version("blendercloud").partition("+")[0] == stamped[VERSION_TAG]
    assert capsys.readouterr().out == (
        f"bcloud {version('blendercloud')} (source {stamped[SOURCE_TAG]})\n"
    )


def test_version_is_asked_without_a_command_and_named_in_the_help(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit):
        main(["--version", "status"])
    asked_with_a_command = capsys.readouterr().out
    with pytest.raises(SystemExit):
        main(["--help"])

    assert asked_with_a_command.startswith("bcloud ")
    assert "--version" in capsys.readouterr().out


@pytest.mark.parametrize("command", ["look", "python", "snapshot"])
def test_help_of_a_command_that_takes_a_blender_says_which_one(
    capsys: pytest.CaptureFixture[str], command: str
) -> None:
    with pytest.raises(SystemExit) as exit_:
        main([command, "--help"])

    said = " ".join(capsys.readouterr().out.split())
    assert exit_.value.code == 0
    assert said.index(f"${WORKSTATION_VARIABLE} names") < said.index(
        "open on this machine with an MCP add-on"
    )
    assert "else the workstation that bcloud up started on this machine" in said


def test_help_names_the_mcp_command(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_:
        main(["--help"])

    assert exit_.value.code == 0
    assert "MCP server on stdio" in " ".join(capsys.readouterr().out.split())


@pytest.mark.parametrize(
    "option", [["--transport", "http"], ["--host", "0.0.0.0"], ["--port", "8000"]]
)
def test_mcp_command_has_no_option_to_serve_over_the_network(
    capsys: pytest.CaptureFixture[str], option: list[str]
) -> None:
    with pytest.raises(SystemExit) as exit_:
        main(["mcp", *option])

    assert exit_.value.code == 2
    assert "unrecognized arguments" in capsys.readouterr().err


def test_help_names_the_render_verbs(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["--help"])

    commands = [
        line.split()[0]
        for line in capsys.readouterr().out.splitlines()
        if line.startswith("    ") and line[4] != " "
    ]
    assert commands == [
        "setup",
        "mcp",
        "connect",
        "skills",
        "blender",
        "look",
        "python",
        *RENDER_VERBS,
        "deploy",
        "up",
        "down",
    ]


@pytest.fixture
def blender_here(live_blender: LiveBlender, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(PORT_VARIABLE, str(live_blender.port))
    monkeypatch.delenv(WORKSTATION_VARIABLE, raising=False)


@pytest.mark.usefixtures("blender_here")
def test_look_command_writes_a_render_of_the_scene_to_a_file_and_prints_its_path(
    bcloud: Bcloud, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    exit_status, out, err = bcloud("look")
    _, again, _ = bcloud("look")

    looked, looked_again = json.loads(out), json.loads(again)
    image = Path(looked["image"])
    assert (exit_status, err) == (0, "")
    assert list(looked) == ["image", "mode", "seconds"]
    assert looked["mode"] == "render"
    assert looked["seconds"] > 0
    assert image.is_absolute()
    assert image.parent == tmp_path / "blendercloud-looks"
    assert re.fullmatch(r"render-\d{8}-\d{6}-\d{6}\.jpg", image.name)
    assert image.read_bytes().startswith(JPEG_MAGIC)
    assert looked_again["image"] != looked["image"]


@pytest.mark.usefixtures("blender_here")
def test_look_command_writes_the_image_where_it_is_told(
    bcloud: Bcloud, tmp_path: Path
) -> None:
    output = tmp_path / "seen" / "now.jpg"
    output.parent.mkdir()

    exit_status, out, _ = bcloud("look", "--mode", "render", "--output", output)

    assert exit_status == 0
    assert json.loads(out)["image"] == str(output)
    assert output.read_bytes().startswith(JPEG_MAGIC)


@pytest.mark.usefixtures("blender_here")
def test_look_command_passes_on_what_blender_says_about_a_mode(
    bcloud: Bcloud,
) -> None:
    exit_status, out, err = bcloud("look", "--mode", "viewport")

    assert (exit_status, out) == (1, "")
    assert err == (
        "bcloud look: RuntimeError: This Blender runs without a window and has no "
        "viewport.\n"
    )


def test_look_command_refuses_a_mode_it_does_not_have(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exit_:
        main(["look", "--mode", "final"])

    assert exit_.value.code == 2
    assert "'viewport', 'render'" in capsys.readouterr().err


CHANGE_AND_TELL = """
import bpy

scene = bpy.context.scene
scene["set by bcloud python"] = 17
result = {"set": scene["set by bcloud python"], "scene": scene.name}
del scene["set by bcloud python"]
"""


@pytest.mark.usefixtures("blender_here")
@pytest.mark.parametrize("way", ["-c", "file", "standard input"])
def test_python_command_runs_the_code_in_blender_and_prints_its_result(
    bcloud: Bcloud, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    script = tmp_path / "change.py"
    script.write_text(CHANGE_AND_TELL)
    monkeypatch.setattr(sys, "stdin", io.StringIO(CHANGE_AND_TELL))
    arguments = {
        "-c": ["-c", CHANGE_AND_TELL],
        "file": [script],
        "standard input": ["-"],
    }[way]

    exit_status, out, err = bcloud("python", *arguments)

    assert (exit_status, err) == (0, "")
    assert json.loads(out) == {"result": {"set": 17, "scene": "Scene"}}


@pytest.mark.usefixtures("blender_here")
def test_python_command_prints_the_traceback_of_code_that_fails_and_exits_1(
    bcloud: Bcloud,
) -> None:
    exit_status, out, err = bcloud("python", "-c", "x = 1\nx / 0")

    assert (exit_status, out) == (1, "")
    assert err.startswith("bcloud python: Traceback (most recent call last)")
    assert "line 2" in err
    assert err.endswith("ZeroDivisionError: division by zero\n")


@pytest.mark.parametrize("arguments", [[], ["change.py", "-c", "result = {}"]])
def test_python_command_wants_the_code_once(
    bcloud: Bcloud, monkeypatch: pytest.MonkeyPatch, arguments: list[str]
) -> None:
    monkeypatch.setattr(
        operations, "run_python", lambda code: pytest.fail("It ran something.")
    )

    exit_status, out, err = bcloud("python", *arguments)

    assert (exit_status, out) == (1, "")
    assert err == (
        "bcloud python: Give the Python once: as a file, as - to read it from the "
        "standard input, or after -c.\n"
    )


def test_python_command_says_when_its_file_is_not_there(
    bcloud: Bcloud, tmp_path: Path
) -> None:
    exit_status, out, err = bcloud("python", tmp_path / "no.py")

    assert (exit_status, out) == (1, "")
    assert err.startswith("bcloud python: ")
    assert "no.py" in err
    assert err.count("\n") == 1


@pytest.mark.parametrize(
    "command", [["look"], ["python", "-c", "result = {}"], ["snapshot"]]
)
def test_command_without_a_blender_on_the_machine_names_the_command_that_starts_one(
    bcloud: Bcloud,
    storage_root: Path,
    unused_port: int,
    monkeypatch: pytest.MonkeyPatch,
    command: list[str],
) -> None:
    monkeypatch.setenv(PORT_VARIABLE, str(unused_port))
    monkeypatch.delenv(WORKSTATION_VARIABLE, raising=False)

    exit_status, out, err = bcloud(*command)

    assert (exit_status, out) == (1, "")
    assert err.startswith(
        f"bcloud {command[0]}: No Blender is listening on 127.0.0.1:{unused_port}."
    )
    assert err.endswith(
        " On a machine with no Blender to open, `bcloud up` starts one on Modal, "
        "which costs money while it runs.\n"
    )
    assert err.count("\n") == 1


@pytest.mark.parametrize(
    "command", [["look"], ["python", "-c", "result = {}"], ["snapshot"]]
)
def test_command_whose_workstation_has_ended_says_how_to_start_it_and_what_is_gone(
    bcloud: Bcloud,
    storage_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    command: list[str],
) -> None:
    monkeypatch.setenv(WORKSTATION_VARIABLE, "bert")
    monkeypatch.setattr(workstation_blender, "running", lambda app, name: None)
    monkeypatch.setattr(
        cli, "chosen_storage", lambda setting: ModalVolumeStorage("scenes")
    )

    exit_status, out, err = bcloud(*command)

    assert (exit_status, out) == (1, "")
    assert err == (
        f"bcloud {command[0]}: No workstation named bert is running. Start it with "
        "`bcloud up --name bert`. It then has Blender's default scene, or the file "
        "after --scene: what was open in the workstation is gone.\n"
    )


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
        "max_workers": 1,
        "max_cost": None,
        "gpu": None,
    }
    assert seen[0]["state"] == "rendering"
    assert progress(seen[-1]) == {
        "job_id": job_id,
        "state": "done",
        "frames_done": 24,
        "frames_total": 24,
        "last_error": None,
    }
    (rendered_on,) = seen[-1]["rendered_on"]
    (device,) = rendered_on["devices"]
    assert rendered_on == {
        "frame_start": 1,
        "frame_end": 24,
        "scene_device": "CPU",
        "devices": [{"type": "CPU", "name": device["name"]}],
        "note": None,
    }
    assert seen[-1]["seconds_left"] is None
    assert 0 < seen[-1]["seconds_running"] <= WAIT_SECONDS
    assert [status["seconds_running"] for status in seen] == sorted(
        status["seconds_running"] for status in seen
    )
    assert all(
        status["state"] in ("rendering", "stitching") and status["frames_done"] >= 2
        for status in seen
        if status["seconds_left"] is not None
    )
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


def test_snapshot_without_a_blender_to_talk_to_exits_1_and_says_how_to_start_one(
    storage: Storage,
    bcloud: Bcloud,
    unused_port: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(PORT_VARIABLE, str(unused_port))

    exit_status, out, error = bcloud("snapshot")

    assert (exit_status, out) == (1, "")
    assert error.startswith(
        f"bcloud snapshot: No Blender is listening on 127.0.0.1:{unused_port}."
    )
    assert list(storage.list()) == []


def test_status_reads_the_job_from_the_storage_folder_of_the_variable(
    storage: Storage, bcloud: Bcloud
) -> None:
    store_job(storage, frames=(3, 4))

    exit_status, out, error = bcloud("status", JOB_ID)

    assert (exit_status, error) == (0, "")
    assert progress(json.loads(out)) == {
        "job_id": JOB_ID,
        "state": "rendering",
        "frames_done": 2,
        "frames_total": 8,
        "last_error": None,
    }


def test_status_prints_what_each_range_of_frames_rendered_on(
    storage: Storage, bcloud: Bcloud
) -> None:
    store_job(storage, frames=(3, 4, 5, 6, 7))
    on_the_gpu = device_record("GPU", [Device("OPTIX", "NVIDIA RTX PRO 6000")])
    on_the_cpu = device_record("GPU", [Device("CPU", "AMD EPYC 9V84")])
    storage.put(device_record_key(JOB_ID, Chunk(3, 4), on_the_gpu), on_the_gpu)
    storage.put(device_record_key(JOB_ID, Chunk(5, 6), on_the_gpu), on_the_gpu)
    storage.put(device_record_key(JOB_ID, Chunk(7, 8), on_the_cpu), on_the_cpu)

    exit_status, out, error = bcloud("status", JOB_ID)

    assert (exit_status, error) == (0, "")
    assert json.loads(out)["rendered_on"] == [
        {
            "frame_start": 3,
            "frame_end": 6,
            "scene_device": "GPU",
            "devices": [{"type": "OPTIX", "name": "NVIDIA RTX PRO 6000"}],
            "note": None,
        },
        {
            "frame_start": 7,
            "frame_end": 8,
            "scene_device": "GPU",
            "devices": [{"type": "CPU", "name": "AMD EPYC 9V84"}],
            "note": NO_GPU,
        },
    ]


def test_status_prints_how_long_the_job_has_run_and_about_how_long_the_rest_takes(
    storage: Storage, storage_root: Path, bcloud: Bcloud
) -> None:
    store_job(storage, frames=(3, 4))
    now = datetime.now(UTC)
    for key, seconds_ago in (
        (spec_key(JOB_ID), 100),
        (frame_key(JOB_ID, 3), 70),
        (frame_key(JOB_ID, 4), 40),
    ):
        written = (now - timedelta(seconds=seconds_ago)).timestamp()
        os.utime(storage_root / key, (written, written))

    _, out, _ = bcloud("status", JOB_ID)

    printed = json.loads(out)
    assert 100 <= printed["seconds_running"] <= 100 + SOON_SECONDS
    video = round(video_seconds(len(SPEC.frames)))
    assert printed["seconds_left"] == 30 * 6 - 40 + video


def test_status_waits_for_another_state_only_when_it_is_asked_to(
    storage: Storage, bcloud: Bcloud
) -> None:
    store_job(storage, frames=(3, 4))
    cancelled = threading.Timer(LATER_SECONDS, storage.put, (cancel_key(JOB_ID), b""))

    started = time.monotonic()
    _, at_once, _ = bcloud("status", JOB_ID)
    answered = time.monotonic()
    cancelled.start()
    exit_status, waited, error = bcloud("status", JOB_ID, "--wait", 30)
    changed = time.monotonic()
    cancelled.join()

    assert json.loads(at_once)["state"] == "rendering"
    assert answered - started < LATER_SECONDS
    assert (exit_status, error) == (0, "")
    assert progress(json.loads(waited)) == {
        "job_id": JOB_ID,
        "state": "cancelled",
        "frames_done": 2,
        "frames_total": 8,
        "last_error": None,
    }
    assert changed - answered < LATER_SECONDS + SOON_SECONDS


@pytest.mark.parametrize("wait", ["31", "soon"])
def test_wait_that_status_does_not_take_is_refused_with_the_range_it_takes(
    storage: Storage, capsys: pytest.CaptureFixture[str], wait: str
) -> None:
    store_job(storage, frames=(3, 4))

    with pytest.raises(SystemExit) as stopped:
        main(["status", JOB_ID, "--wait", wait])

    assert stopped.value.code == 2
    assert capsys.readouterr().err.endswith(
        f"bcloud status: error: argument --wait: {wait!r} is not a wait "
        "from 0 to 30 seconds\n"
    )


@pytest.mark.parametrize(
    ("option", "value", "kind"),
    [
        ("--max-workers", "0", "workers"),
        ("--max-workers", "2.5", "workers"),
        ("--max-workers", "many", "workers"),
        ("--max-cost", "0", "dollars"),
        ("--max-cost", "-1", "dollars"),
        ("--max-cost", "inf", "dollars"),
        ("--max-cost", "a lot", "dollars"),
        ("--keep-days", "0", "days"),
        ("--keep-days", "for ever", "days"),
        ("--start-minutes", "0", "minutes"),
        ("--start-minutes", "inf", "minutes"),
        ("--start-minutes", "a while", "minutes"),
    ],
)
def test_limit_that_submit_does_not_take_is_refused(
    storage: Storage,
    capsys: pytest.CaptureFixture[str],
    option: str,
    value: str,
    kind: str,
) -> None:
    with pytest.raises(SystemExit) as stopped:
        main(["submit", SNAPSHOT_ID, option, value])

    assert stopped.value.code == 2
    assert capsys.readouterr().err.endswith(
        f"bcloud submit: error: argument {option}: {value!r} is not a number of {kind}\n"
    )
    assert list(storage.list()) == []


def test_limits_of_submit_go_to_the_backend_that_renders_the_job(
    storage: Storage, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[tuple[Any, ...]] = []

    def backend_for(storage: Storage, *settings: Any) -> None:
        asked.append(settings)

    monkeypatch.setattr(cli, "backend_for", backend_for)
    monkeypatch.setattr(cli.operations, "submit", lambda *arguments: {})

    limits = ["--max-workers", "8", "--max-cost", "2.5", "--keep-days", "7"]
    wait = ["--start-minutes", "0.5"]
    assert main(["submit", SNAPSHOT_ID, *limits, *wait]) == 0
    assert main(["submit", SNAPSHOT_ID]) == 0
    assert main(["submit", SNAPSHOT_ID, "--gpu"]) == 0

    without_a_gpu, with_a_gpu = (*(None,) * 6, False), (*(None,) * 6, True)
    assert asked == [(None, None, 8, 2.5, 7, 0.5, False), without_a_gpu, with_a_gpu]


def test_storage_option_names_another_folder_than_the_variable(
    storage: Storage, bcloud: Bcloud, tmp_path: Path
) -> None:
    store_job(LocalFolderStorage(tmp_path / "elsewhere"), frames=(3,))

    exit_status, out, _ = bcloud("status", JOB_ID, "--storage", tmp_path / "elsewhere")

    assert exit_status == 0
    assert json.loads(out)["frames_done"] == 1
    assert bcloud("status", JOB_ID)[0] == 1


def test_storage_is_a_folder_in_the_home_directory_when_nothing_names_one(
    bcloud: Bcloud, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(STORAGE_VARIABLE, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    store_job(LocalFolderStorage(tmp_path / "blendercloud"))

    assert bcloud("status", JOB_ID)[0] == 0


@pytest.mark.parametrize("verb", ["status", "preview", "video", "cancel"])
def test_verb_for_a_job_that_is_not_in_storage_exits_1_and_says_so(
    storage: Storage, bcloud: Bcloud, verb: str
) -> None:
    assert bcloud(verb, JOB_ID) == (
        1,
        "",
        f"bcloud {verb}: There is no job {JOB_ID}.\n",
    )


@pytest.mark.parametrize(
    ("tools", "message"),
    [
        (["--blender", "MISSING"], "Blender was not found as 'MISSING'. "),
        (["--ffmpeg", "MISSING"], "ffmpeg was not found as 'MISSING'. "),
    ],
)
def test_submit_without_blender_or_ffmpeg_exits_1_and_starts_no_job(
    storage: Storage,
    bcloud: Bcloud,
    blender: Path,
    blender_version: str,
    ffmpeg: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tools: list[str],
    message: str,
) -> None:
    monkeypatch.setenv(BLENDER_VARIABLE, str(blender))
    monkeypatch.setenv(FFMPEG_VARIABLE, str(ffmpeg))
    missing = str(tmp_path / "missing")
    store_snapshot(storage, blender_version)

    exit_status, out, error = bcloud(
        "submit", SNAPSHOT_ID, *(tool.replace("MISSING", missing) for tool in tools)
    )

    assert (exit_status, out) == (1, "")
    assert error.startswith("bcloud submit: " + message.replace("MISSING", missing))
    assert storage.list("jobs/") == []


def test_submit_with_a_gpu_of_a_job_that_would_render_here_exits_1_and_starts_no_job(
    storage: Storage, bcloud: Bcloud, blender_version: str
) -> None:
    store_snapshot(storage, blender_version)

    exit_status, out, error = bcloud("submit", SNAPSHOT_ID, "--gpu")

    assert (exit_status, out) == (1, "")
    assert error == f"bcloud submit: {NO_GPU_TO_GIVE_HERE}\n"
    assert error.count("\n") == 1
    assert storage.list("jobs/") == []


def test_status_prints_the_gpu_of_a_job_that_has_one_and_null_for_one_without(
    storage: Storage, bcloud: Bcloud
) -> None:
    storage.put(spec_key(JOB_ID), replace(SPEC, gpu="RTX-PRO-6000").to_json().encode())
    with_a_gpu = json.loads(bcloud("status", JOB_ID)[1])
    store_job(storage)
    without = json.loads(bcloud("status", JOB_ID)[1])

    assert (with_a_gpu["gpu"], without["gpu"]) == ("RTX-PRO-6000", None)


def test_submit_without_a_blender_setting_takes_the_blender_that_bcloud_installed(
    storage: Storage,
    bcloud: Bcloud,
    blender_version: str,
    ffmpeg: Path,
    installed_stand_in: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data_home, installed = installed_stand_in
    monkeypatch.setenv("XDG_DATA_HOME", str(data_home))
    monkeypatch.delenv(BLENDER_VARIABLE, raising=False)
    monkeypatch.setenv(FFMPEG_VARIABLE, str(ffmpeg))
    store_snapshot(storage, blender_version)

    exit_status, out, error = bcloud("submit", SNAPSHOT_ID)

    assert (exit_status, out) == (1, "")
    assert error.startswith(
        f"bcloud submit: {installed} is Blender 4.2.1, "
        f"and the snapshot was saved with Blender {blender_version}."
    )
    assert storage.list("jobs/") == []


def test_submit_of_a_snapshot_that_is_not_in_storage_exits_1(
    storage: Storage, bcloud: Bcloud
) -> None:
    assert bcloud("submit", SNAPSHOT_ID) == (
        1,
        "",
        f"bcloud submit: There is no snapshot {SNAPSHOT_ID}. "
        "Save a snapshot of the scene first.\n",
    )


def test_preview_is_written_to_the_temporary_directory_unless_a_file_is_named(
    storage: Storage,
    bcloud: Bcloud,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "temporary"))
    (tmp_path / "temporary").mkdir()
    store_job(storage, frames=(3, 4))
    storage.put(frame_key(JOB_ID, 7), frame_image((2048, 1024)))

    _, by_default, _ = bcloud("preview", JOB_ID)
    _, named, _ = bcloud(
        "preview", JOB_ID, "--frame", 7, "--size", 512, "--output", tmp_path / "small"
    )

    default_image = (
        tmp_path / "temporary" / "blendercloud-previews" / f"{JOB_ID}_frame_0007.jpg"
    )
    assert json.loads(by_default) == {
        "job_id": JOB_ID,
        "frame": 7,
        "image": str(default_image),
        "width": 1024,
        "height": 512,
    }
    assert json.loads(named) == {
        "job_id": JOB_ID,
        "frame": 7,
        "image": str(tmp_path / "small"),
        "width": 512,
        "height": 256,
    }
    for image, size in ((default_image, (1024, 512)), (tmp_path / "small", (512, 256))):
        with Image.open(image) as written:
            assert (written.format, written.size) == ("JPEG", size)


def test_video_prints_a_link_that_lasts_as_long_as_asked(
    storage: Storage, storage_root: Path, bcloud: Bcloud
) -> None:
    store_job(storage)
    storage.put(video_key(JOB_ID), b"the video")

    exit_status, out, _ = bcloud("video", JOB_ID, "--expires-in", 5)

    video = json.loads(out)
    lifetime = datetime.fromisoformat(video["expires_at"]) - datetime.now(UTC)
    assert exit_status == 0
    assert video["link"] == (storage_root / video_key(JOB_ID)).as_uri()
    assert (video["size"], video["duration"]) == (9, 0.333)
    assert timedelta(minutes=4) < lifetime <= timedelta(minutes=5)


def test_video_of_a_job_that_is_still_rendering_exits_1_and_says_how_far_it_is(
    storage: Storage, bcloud: Bcloud
) -> None:
    store_job(storage, frames=(3, 4))

    assert bcloud("video", JOB_ID) == (
        1,
        "",
        f"bcloud video: Job {JOB_ID} has no video: "
        "it is rendering, 2 of 8 frames are done.\n",
    )


def test_video_of_a_cancelled_job_exits_1_also_when_a_video_is_in_storage(
    storage: Storage, bcloud: Bcloud
) -> None:
    store_job(storage, frames=tuple(SPEC.frames))
    storage.put(video_key(JOB_ID), b"video")
    storage.put(cancel_key(JOB_ID), b"")

    assert bcloud("video", JOB_ID) == (
        1,
        "",
        f"bcloud video: Job {JOB_ID} has no video: "
        "it was cancelled after 8 of 8 frames.\n",
    )
    assert json.loads(bcloud("status", JOB_ID)[1])["state"] == "cancelled"


def test_cancel_of_a_done_job_prints_it_as_done_and_marks_nothing(
    storage: Storage, bcloud: Bcloud
) -> None:
    store_job(storage, frames=tuple(SPEC.frames))
    storage.put(open_key(JOB_ID), b"")
    storage.put(video_key(JOB_ID), b"video")
    before = keys(storage, JOB_ID)

    exit_status, out, _ = bcloud("cancel", JOB_ID)

    assert exit_status == 0
    assert progress(json.loads(out)) == {
        "job_id": JOB_ID,
        "state": "done",
        "frames_done": 8,
        "frames_total": 8,
        "last_error": None,
    }
    assert keys(storage, JOB_ID) == before


def test_cancel_marks_the_job_as_cancelled_and_prints_its_state(
    storage: Storage, bcloud: Bcloud
) -> None:
    store_job(storage, frames=(3,))
    storage.put(open_key(JOB_ID), b"")

    exit_status, out, _ = bcloud("cancel", JOB_ID)

    assert exit_status == 0
    assert progress(json.loads(out)) == {
        "job_id": JOB_ID,
        "state": "cancelled",
        "frames_done": 1,
        "frames_total": 8,
        "last_error": None,
    }
    assert cancel_key(JOB_ID) in keys(storage, JOB_ID)


@pytest.mark.parametrize(
    "arguments",
    [
        ["submit"],
        ["status"],
        ["cancel"],
        ["snapshot", SNAPSHOT_ID],
        ["preview", JOB_ID, "--frame", "first"],
        ["preview", JOB_ID, "--size", "511"],
        ["preview", JOB_ID, "--size", "1025"],
        ["preview", JOB_ID, "--size", "large"],
        ["video", JOB_ID, "--expires-in", "0"],
        ["video", JOB_ID, "--expires-in", "soon"],
        ["status", JOB_ID, "--wait", "31"],
        ["status", JOB_ID, "--wait", "soon"],
        ["status", JOB_ID, "--wait"],
    ],
)
def test_command_line_that_is_not_understood_exits_2(
    storage: Storage, capsys: pytest.CaptureFixture[str], arguments: list[str]
) -> None:
    with pytest.raises(SystemExit) as stopped:
        main(arguments)

    assert stopped.value.code == 2
    assert "usage: bcloud" in capsys.readouterr().err
    assert list(storage.list()) == []
