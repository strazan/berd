import fcntl
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import termios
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

from berd import cli, operations, workstation_blender
from berd.backends.job_process import RESULT, claim, closed_key, open_key
from berd.backends.local import (
    BLENDER_VARIABLE,
    FFMPEG_VARIABLE,
    NO_GPU_TO_GIVE_HERE,
)
from berd.backends.modal_app import SOURCE_TAG, VERSION_TAG, stamp
from berd.cli import main
from berd.core.job import (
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
from berd.core.live_blender import PORT_VARIABLE, LiveBlender
from berd.core.local_storage import LocalFolderStorage
from berd.core.modal_storage import ModalVolumeStorage
from berd.core.snapshot import (
    Manifest,
    PackedFile,
    manifest_key,
    read_manifest,
    scene_key,
)
from berd.core.storage import Storage
from berd.core.storage_setting import STORAGE_VARIABLE
from berd.workstation import WORKSTATION_VARIABLE

BERD = Path(sys.executable).with_name("berd")
ENDED_BY_CTRL_C_AS_AT_A_TERMINAL = """
import os
import signal
import sys

signal.signal(signal.SIGINT, signal.SIG_DFL)
os.execv(sys.argv[1], sys.argv[1:])
"""
BERD_TIMEOUT_SECONDS = 120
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
RENDER_VERBS = [
    "render",
    "snapshot",
    "submit",
    "status",
    "preview",
    "video",
    "fetch",
    "cancel",
    "jobs",
    "cost",
]
DISPLAYS = ("DISPLAY", "WAYLAND_DISPLAY")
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

Berd = Callable[..., tuple[int, str, str]]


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
        "estimated_from",
        "gpu",
        "max_cost",
        "counted_cost",
        "counted_at",
        "counted_final",
        "waiting_for_a_worker",
        "workers",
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
def berd(capsys: pytest.CaptureFixture[str]) -> Berd:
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


def test_berd_without_a_command_exits_with_its_usage(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exit_:
        main([])

    assert exit_.value.code == 2
    assert "usage: berd" in capsys.readouterr().err


def test_version_is_the_one_the_app_on_modal_is_stamped_with(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exit_:
        main(["--version"])

    stamped = stamp()
    assert exit_.value.code == 0
    assert version("berd").partition("+")[0] == stamped[VERSION_TAG]
    assert capsys.readouterr().out == (
        f"berd {version('berd')} (source {stamped[SOURCE_TAG]})\n"
    )


def test_version_is_asked_without_a_command_and_named_in_the_help(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit):
        main(["--version", "status"])
    asked_with_a_command = capsys.readouterr().out
    with pytest.raises(SystemExit):
        main(["--help"])

    assert asked_with_a_command.startswith("berd ")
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
    assert "else the workstation that berd up started on this machine" in said


def test_command_that_ctrl_c_ends_prints_no_traceback_and_ends_by_the_signal(
    tmp_path: Path,
) -> None:
    code = tmp_path / "code that never comes whole"
    os.mkfifo(code)
    written_by: list[int] = []

    def reads_its_code() -> bool:
        try:
            written_by.append(os.open(code, os.O_WRONLY | os.O_NONBLOCK))
        except OSError:
            return False
        return True

    def waits_for_more() -> bool:
        unread = fcntl.ioctl(written_by[0], termios.FIONREAD, bytes(4))
        return int.from_bytes(unread, sys.byteorder) == 0

    process = subprocess.Popen(
        [sys.executable, "-c", ENDED_BY_CTRL_C_AS_AT_A_TERMINAL, BERD, "python", code],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        wait_until(reads_its_code, "the command reads its code")
        os.write(written_by[0], b"result = {}\n")
        wait_until(waits_for_more, "the command has read the first line of its code")
        process.send_signal(signal.SIGINT)
        out, err = process.communicate(timeout=BERD_TIMEOUT_SECONDS)
    finally:
        process.kill()
        for writer in written_by:
            os.close(writer)

    assert (out, err) == (b"", b"")
    assert process.returncode == -signal.SIGINT


def test_ctrl_c_in_a_command_leaves_the_tracebacks_of_other_errors_as_they_were(
    storage: Storage,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def ctrl_c(*_: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    monkeypatch.setattr(operations, "status", ctrl_c)

    with pytest.raises(KeyboardInterrupt):
        main(["status", JOB_ID])
    sys.excepthook(KeyboardInterrupt, KeyboardInterrupt(), None)
    of_ctrl_c = capsys.readouterr()
    sys.excepthook(ValueError, ValueError("not about Ctrl-C"), None)
    of_another_error = capsys.readouterr()

    assert (of_ctrl_c.out, of_ctrl_c.err) == ("", "")
    assert of_another_error.err == "ValueError: not about Ctrl-C\n"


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
        "demo",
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
        "running",
        "stop",
        "menubar",
    ]


@pytest.fixture
def blender_here(live_blender: LiveBlender, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(PORT_VARIABLE, str(live_blender.port))
    monkeypatch.delenv(WORKSTATION_VARIABLE, raising=False)


@pytest.mark.usefixtures("blender_here")
def test_look_command_writes_a_render_of_the_scene_to_a_file_and_prints_its_path(
    berd: Berd, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    exit_status, out, err = berd("look")
    _, again, _ = berd("look")

    looked, looked_again = json.loads(out), json.loads(again)
    image = Path(looked["image"])
    assert (exit_status, err) == (0, "")
    assert list(looked) == ["image", "mode", "seconds"]
    assert looked["mode"] == "render"
    assert looked["seconds"] > 0
    assert image.is_absolute()
    assert image.parent == tmp_path / "berd-looks"
    assert re.fullmatch(r"render-\d{8}-\d{6}-\d{6}\.jpg", image.name)
    assert image.read_bytes().startswith(JPEG_MAGIC)
    assert looked_again["image"] != looked["image"]


@pytest.mark.usefixtures("blender_here")
def test_look_command_writes_the_image_where_it_is_told(
    berd: Berd, tmp_path: Path
) -> None:
    output = tmp_path / "seen" / "now.jpg"
    output.parent.mkdir()

    exit_status, out, _ = berd("look", "--mode", "render", "--output", output)

    assert exit_status == 0
    assert json.loads(out)["image"] == str(output)
    assert output.read_bytes().startswith(JPEG_MAGIC)


@pytest.mark.usefixtures("blender_here")
def test_look_command_passes_on_what_blender_says_about_a_mode(
    berd: Berd,
) -> None:
    exit_status, out, err = berd("look", "--mode", "viewport")

    assert (exit_status, out) == (1, "")
    assert err == (
        "berd look: RuntimeError: This Blender runs without a window and has no "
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
scene["set by berd python"] = 17
result = {"set": scene["set by berd python"], "scene": scene.name}
del scene["set by berd python"]
"""


@pytest.mark.usefixtures("blender_here")
@pytest.mark.parametrize("way", ["-c", "file", "standard input"])
def test_python_command_runs_the_code_in_blender_and_prints_its_result(
    berd: Berd, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    script = tmp_path / "change.py"
    script.write_text(CHANGE_AND_TELL)
    monkeypatch.setattr(sys, "stdin", io.StringIO(CHANGE_AND_TELL))
    arguments = {
        "-c": ["-c", CHANGE_AND_TELL],
        "file": [script],
        "standard input": ["-"],
    }[way]

    exit_status, out, err = berd("python", *arguments)

    assert (exit_status, err) == (0, "")
    assert json.loads(out) == {"result": {"set": 17, "scene": "Scene"}}


@pytest.mark.usefixtures("blender_here")
def test_python_command_prints_the_traceback_of_code_that_fails_and_exits_1(
    berd: Berd,
) -> None:
    exit_status, out, err = berd("python", "-c", "x = 1\nx / 0")

    assert (exit_status, out) == (1, "")
    assert err.startswith("berd python: Traceback (most recent call last)")
    assert "line 2" in err
    assert err.endswith("ZeroDivisionError: division by zero\n")


@pytest.mark.parametrize("arguments", [[], ["change.py", "-c", "result = {}"]])
def test_python_command_wants_the_code_once(
    berd: Berd, monkeypatch: pytest.MonkeyPatch, arguments: list[str]
) -> None:
    monkeypatch.setattr(
        operations, "run_python", lambda code: pytest.fail("It ran something.")
    )

    exit_status, out, err = berd("python", *arguments)

    assert (exit_status, out) == (1, "")
    assert err == (
        "berd python: Give the Python once: as a file, as - to read it from the "
        "standard input, or after -c.\n"
    )


def test_python_command_says_when_its_file_is_not_there(
    berd: Berd, tmp_path: Path
) -> None:
    exit_status, out, err = berd("python", tmp_path / "no.py")

    assert (exit_status, out) == (1, "")
    assert err.startswith("berd python: ")
    assert "no.py" in err
    assert err.count("\n") == 1


@pytest.mark.parametrize(
    ("command", "also"),
    [
        (["look"], ""),
        (["python", "-c", "result = {}"], ""),
        (
            ["snapshot"],
            " A snapshot of a scene file needs no Blender that is open: "
            "`berd snapshot --scene FILE`.",
        ),
    ],
)
def test_command_without_a_blender_on_the_machine_names_the_command_that_starts_one(
    berd: Berd,
    storage_root: Path,
    unused_port: int,
    monkeypatch: pytest.MonkeyPatch,
    command: list[str],
    also: str,
) -> None:
    monkeypatch.setenv(PORT_VARIABLE, str(unused_port))
    monkeypatch.delenv(WORKSTATION_VARIABLE, raising=False)

    exit_status, out, err = berd(*command)

    assert (exit_status, out) == (1, "")
    assert err.startswith(
        f"berd {command[0]}: No Blender is listening on 127.0.0.1:{unused_port}."
    )
    assert err.endswith(
        " On a machine with no Blender to open, `berd up` starts one on Modal, "
        f"which costs money while it runs.{also}\n"
    )
    assert err.count("\n") == 1


@pytest.mark.parametrize(
    "command", [["look"], ["python", "-c", "result = {}"], ["snapshot"]]
)
def test_command_whose_workstation_has_ended_says_how_to_start_it_and_what_is_gone(
    berd: Berd,
    storage_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    command: list[str],
) -> None:
    monkeypatch.setenv(WORKSTATION_VARIABLE, "bert")
    monkeypatch.setattr(workstation_blender, "running", lambda app, name: None)
    monkeypatch.setattr(
        cli, "chosen_storage", lambda setting: ModalVolumeStorage("scenes")
    )

    exit_status, out, err = berd(*command)

    assert (exit_status, out) == (1, "")
    assert err == (
        f"berd {command[0]}: No workstation named bert is running. Start it with "
        "`berd up --name bert`. It then has Blender's default scene, or the file "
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

    def berd(*arguments: object) -> dict[str, Any]:
        completed = subprocess.run(
            [BERD, *map(str, arguments)],
            env=environment,
            capture_output=True,
            text=True,
            timeout=BERD_TIMEOUT_SECONDS,
        )
        assert completed.returncode == 0, completed.stderr
        return json.loads(completed.stdout)

    snapshot = berd("snapshot")
    job = berd("submit", snapshot["snapshot_id"])
    job_id = job["job_id"]
    try:
        seen = [berd("status", job_id)]
        deadline = time.monotonic() + WAIT_SECONDS
        while seen[-1]["state"] in ("rendering", "stitching"):
            assert time.monotonic() < deadline, seen[-1]
            seen.append(berd("status", job_id))
        preview = berd("preview", job_id, "--frame", 12, "--output", tmp_path / "12")
        video = berd("video", job_id)
        fetched = subprocess.run(
            [BERD, "fetch", job_id, tmp_path / "fetched"],
            env=environment,
            capture_output=True,
            text=True,
            timeout=BERD_TIMEOUT_SECONDS,
        )
    finally:
        berd("cancel", job_id)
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
        "resolution": [width, height],
        "samples": None,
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
    folder = tmp_path / "fetched"
    assert fetched.returncode == 0, fetched.stderr
    assert fetched.stdout == (
        f"{folder} has all 24 frames and the video of job {job_id}.\n"
    )
    assert "Fetching 24 frames and the video, " in fetched.stderr
    assert {path.name: path.read_bytes() for path in (folder / "frames").iterdir()} == {
        Path(frame_key(job_id, number)).name: storage.get(frame_key(job_id, number))
        for number in range(1, 25)
    }
    assert (folder / "render.mp4").read_bytes() == played.read_bytes()
    assert sorted(path.name for path in folder.iterdir()) == ["frames", "render.mp4"]


def test_scene_that_is_not_ready_is_not_saved_unless_forced(
    open_scene: LiveBlender, storage: Storage, berd: Berd
) -> None:
    open_scene.run(ADD_CLOTH)

    refused = berd("snapshot")
    stored_when_refused = list(storage.list())
    exit_status, forced, _ = berd("snapshot", "--force")

    assert refused == (
        1,
        "",
        "berd snapshot: The scene is not ready to render on a worker.\n"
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
    berd: Berd,
    tmp_path: Path,
) -> None:
    download = tmp_path / "downloads" / "sky.png"
    download.parent.mkdir()
    download.write_bytes(frame_image())
    open_scene.run(USE_IMAGE.format(path=str(download)))

    _, without_project, _ = berd("snapshot")
    _, with_project, _ = berd("snapshot", "--project", scene_file.parent)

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
    berd: Berd,
    unused_port: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(PORT_VARIABLE, str(unused_port))

    exit_status, out, error = berd("snapshot")

    assert (exit_status, out) == (1, "")
    assert error.startswith(
        f"berd snapshot: No Blender is listening on 127.0.0.1:{unused_port}."
    )
    assert list(storage.list()) == []


def test_scene_file_goes_to_a_playable_video_with_no_blender_open_and_no_display(
    project_template: Path,
    scene_size: tuple[int, int],
    blender: Path,
    ffmpeg: Path,
    probe_video: Callable[[Path], dict[str, Any]],
    unused_port: int,
    tmp_path: Path,
) -> None:
    scene_file = project_template / "shots" / "launch.blend"
    storage = LocalFolderStorage(tmp_path / "storage")
    environment = {
        **{name: value for name, value in os.environ.items() if name not in DISPLAYS},
        PORT_VARIABLE: str(unused_port),
        STORAGE_VARIABLE: str(tmp_path / "storage"),
        BLENDER_VARIABLE: str(blender),
        FFMPEG_VARIABLE: str(ffmpeg),
    }

    def berd(*arguments: object) -> dict[str, Any]:
        completed = subprocess.run(
            [BERD, *map(str, arguments)],
            env=environment,
            capture_output=True,
            text=True,
            timeout=BERD_TIMEOUT_SECONDS,
        )
        assert completed.returncode == 0, completed.stderr
        return json.loads(completed.stdout)

    snapshot = berd("snapshot", "--scene", scene_file)
    job_id = berd("submit", snapshot["snapshot_id"])["job_id"]
    try:
        status = berd("status", job_id)
        deadline = time.monotonic() + WAIT_SECONDS
        while status["state"] in ("rendering", "stitching"):
            assert time.monotonic() < deadline, status
            status = berd("status", job_id, "--wait", 30)
        video = berd("video", job_id)
    finally:
        berd("cancel", job_id)
        wait_until(
            lambda: closed_key(job_id) in keys(storage, job_id), "the job has ended"
        )

    width, height = scene_size
    manifest = read_manifest(storage, snapshot["snapshot_id"])
    assert snapshot == json.loads(json.dumps(operations.summary(manifest)))
    assert (snapshot["source"], snapshot["engine"]) == (str(scene_file), "CYCLES")
    assert (snapshot["frame_start"], snapshot["frame_end"]) == (1, 4)
    assert snapshot["resolution"] == [width, height]
    assert snapshot["findings"] == []
    assert len(manifest.files) == 8
    assert progress(status) == {
        "job_id": job_id,
        "state": "done",
        "frames_done": 4,
        "frames_total": 4,
        "last_error": None,
    }
    played = Path(unquote(urlparse(video["link"]).path))
    assert played == tmp_path / "storage" / video_key(job_id)
    assert probe_video(played) == {
        "codec_name": "h264",
        "pix_fmt": "yuv420p",
        "width": width,
        "height": height,
        "r_frame_rate": "24/1",
        "nb_read_frames": "4",
        "color_space": "bt709",
    }


def test_scene_file_that_is_not_ready_is_not_saved_unless_forced(
    project_template: Path,
    blender: Path,
    storage: Storage,
    berd: Berd,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(BLENDER_VARIABLE, str(blender))
    project = shutil.copytree(project_template, tmp_path / "film")
    scene_file = project / "shots" / "launch.blend"
    missing = project / "textures" / "wood.png"
    missing.unlink()

    refused = berd("snapshot", "--scene", scene_file)
    stored_when_refused = list(storage.list())
    exit_status, forced, _ = berd("snapshot", "--scene", scene_file, "--force")

    assert refused == (
        1,
        "",
        "berd snapshot: The scene is not ready to render on a worker.\n"
        f"error: Files the scene uses are missing: {missing}.\n"
        "Fix the scene, or save the snapshot as it is with --force.\n",
    )
    assert stored_when_refused == []
    assert exit_status == 0
    saved = json.loads(forced)
    assert [finding["check"] for finding in saved["findings"]] == ["missing_file"]
    assert saved["source"] == str(scene_file)


def test_snapshot_of_a_path_that_is_no_scene_file_exits_1_and_says_so(
    blender: Path,
    storage: Storage,
    berd: Berd,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(BLENDER_VARIABLE, str(blender))
    notes = tmp_path / "notes.blend"
    notes.write_text("Not a scene.")

    no_file = berd("snapshot", "--scene", tmp_path / "launch.blend")
    no_scene = berd("snapshot", "--scene", notes)

    assert no_file == (
        1,
        "",
        f"berd snapshot: {tmp_path / 'launch.blend'} is not a file on this machine, "
        "so there is no scene to save a snapshot of.\n",
    )
    assert no_scene == (
        1,
        "",
        f"berd snapshot: Blender did not open {notes}. It said: "
        f'File format is not supported in file "{notes}"\n',
    )
    assert list(storage.list()) == []


def test_status_reads_the_job_from_the_storage_folder_of_the_variable(
    storage: Storage, berd: Berd
) -> None:
    store_job(storage, frames=(3, 4))

    exit_status, out, error = berd("status", JOB_ID)

    assert (exit_status, error) == (0, "")
    assert progress(json.loads(out)) == {
        "job_id": JOB_ID,
        "state": "rendering",
        "frames_done": 2,
        "frames_total": 8,
        "last_error": None,
    }


def test_status_prints_what_each_range_of_frames_rendered_on(
    storage: Storage, berd: Berd
) -> None:
    store_job(storage, frames=(3, 4, 5, 6, 7))
    on_the_gpu = device_record("GPU", [Device("OPTIX", "NVIDIA RTX PRO 6000")])
    on_the_cpu = device_record("GPU", [Device("CPU", "AMD EPYC 9V84")])
    storage.put(device_record_key(JOB_ID, Chunk(3, 4), on_the_gpu), on_the_gpu)
    storage.put(device_record_key(JOB_ID, Chunk(5, 6), on_the_gpu), on_the_gpu)
    storage.put(device_record_key(JOB_ID, Chunk(7, 8), on_the_cpu), on_the_cpu)

    exit_status, out, error = berd("status", JOB_ID)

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
    storage: Storage, storage_root: Path, berd: Berd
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

    _, out, _ = berd("status", JOB_ID)

    printed = json.loads(out)
    assert 100 <= printed["seconds_running"] <= 100 + SOON_SECONDS
    video = round(video_seconds(len(SPEC.frames)))
    assert printed["seconds_left"] == 30 * 6 - 40 + video


def test_status_waits_for_another_state_only_when_it_is_asked_to(
    storage: Storage, berd: Berd
) -> None:
    store_job(storage, frames=(3, 4))
    cancelled = threading.Timer(LATER_SECONDS, storage.put, (cancel_key(JOB_ID), b""))

    started = time.monotonic()
    _, at_once, _ = berd("status", JOB_ID)
    answered = time.monotonic()
    cancelled.start()
    exit_status, waited, error = berd("status", JOB_ID, "--wait", 30)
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
        f"berd status: error: argument --wait: {wait!r} is not a wait "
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
        f"berd submit: error: argument {option}: {value!r} is not a number of {kind}\n"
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
    assert main(["submit", SNAPSHOT_ID, "--gpu", "l40s"]) == 0
    assert main(["submit", "--gpu", "RTX-PRO-6000", SNAPSHOT_ID]) == 0
    assert main(["submit", SNAPSHOT_ID, "--gpu", "rtx-pro-6000,l40s,a10"]) == 0
    assert main(["submit", SNAPSHOT_ID, "--gpu", "RTX PRO 6000"]) == 0
    assert main(["submit", "--gpu", "rtx pro 6000, A10", SNAPSHOT_ID]) == 0

    without_a_gpu = (*(None,) * 6, None)
    assert asked == [
        (None, None, 8, 2.5, 7, 0.5, None),
        without_a_gpu,
        (*(None,) * 6, "RTX-PRO-6000"),
        (*(None,) * 6, "L40S"),
        (*(None,) * 6, "RTX-PRO-6000"),
        (*(None,) * 6, "RTX-PRO-6000,L40S,A10"),
        (*(None,) * 6, "RTX-PRO-6000"),
        (*(None,) * 6, "RTX-PRO-6000,A10"),
    ]


@pytest.mark.parametrize(
    ("arguments", "frames"),
    [
        ([SNAPSHOT_ID], None),
        ([SNAPSHOT_ID, "--frames", "37"], "37"),
        ([SNAPSHOT_ID, "--frames", "1-24"], "1-24"),
        (["--frames", "1-24", SNAPSHOT_ID, "--gpu"], "1-24"),
    ],
)
def test_frames_of_submit_go_to_the_job_as_they_were_asked_for(
    storage: Storage,
    monkeypatch: pytest.MonkeyPatch,
    arguments: list[str],
    frames: str | None,
) -> None:
    passed_on: list[tuple[Any, ...]] = []

    def submit(storage: Storage, backend: object, *of_the_job: Any) -> dict[str, Any]:
        passed_on.append(of_the_job)
        return {}

    monkeypatch.setattr(cli, "backend_for", lambda storage, *settings: None)
    monkeypatch.setattr(cli.operations, "submit", submit)

    assert main(["submit", *arguments]) == 0
    assert passed_on == [(SNAPSHOT_ID, frames, None, None)]


@pytest.mark.parametrize(
    ("arguments", "frames", "resolution"),
    [
        ([SNAPSHOT_ID, "--resolution", "50%"], None, "50%"),
        ([SNAPSHOT_ID, "--resolution", "1280x720"], None, "1280x720"),
        (["--resolution", "50%", "--frames", "1-24", SNAPSHOT_ID], "1-24", "50%"),
        ([SNAPSHOT_ID, "--gpu", "--resolution", "200%"], None, "200%"),
    ],
)
def test_resolution_of_submit_goes_to_the_job_as_it_was_asked_for(
    storage: Storage,
    monkeypatch: pytest.MonkeyPatch,
    arguments: list[str],
    frames: str | None,
    resolution: str,
) -> None:
    passed_on: list[tuple[Any, ...]] = []

    def submit(storage: Storage, backend: object, *of_the_job: Any) -> dict[str, Any]:
        passed_on.append(of_the_job)
        return {}

    monkeypatch.setattr(cli, "backend_for", lambda storage, *settings: None)
    monkeypatch.setattr(cli.operations, "submit", submit)

    assert main(["submit", *arguments]) == 0
    assert passed_on == [(SNAPSHOT_ID, frames, resolution, None)]


@pytest.mark.parametrize(
    ("arguments", "frames", "resolution", "samples"),
    [
        ([SNAPSHOT_ID, "--samples", "250"], None, None, 250),
        ([SNAPSHOT_ID, "--samples", "1"], None, None, 1),
        (
            ["--samples", "64", "--resolution", "50%", "--frames", "1-24", SNAPSHOT_ID],
            "1-24",
            "50%",
            64,
        ),
        ([SNAPSHOT_ID, "--gpu", "--samples", "16"], None, None, 16),
    ],
)
def test_samples_of_submit_go_to_the_job_as_a_number(
    storage: Storage,
    monkeypatch: pytest.MonkeyPatch,
    arguments: list[str],
    frames: str | None,
    resolution: str | None,
    samples: int,
) -> None:
    passed_on: list[tuple[Any, ...]] = []

    def submit(storage: Storage, backend: object, *of_the_job: Any) -> dict[str, Any]:
        passed_on.append(of_the_job)
        return {}

    monkeypatch.setattr(cli, "backend_for", lambda storage, *settings: None)
    monkeypatch.setattr(cli.operations, "submit", submit)

    assert main(["submit", *arguments]) == 0
    assert passed_on == [(SNAPSHOT_ID, frames, resolution, samples)]


@pytest.mark.parametrize(
    ("samples", "refusal"),
    [
        ("many", "Samples are one whole number, as 250, got 'many'."),
        ("2.5", "Samples are one whole number, as 250, got '2.5'."),
        ("250%", "Samples are one whole number, as 250, got '250%'."),
        ("0", "A job renders with 1 to 16777216 samples, not with 0."),
        ("16777217", "A job renders with 1 to 16777216 samples, not with 16777217."),
    ],
)
def test_submit_refuses_samples_that_are_no_number_of_samples_and_starts_no_job(
    storage: Storage,
    capsys: pytest.CaptureFixture[str],
    samples: str,
    refusal: str,
) -> None:
    with pytest.raises(SystemExit) as stopped:
        main(["submit", SNAPSHOT_ID, "--samples", samples])

    assert stopped.value.code == 2
    assert capsys.readouterr().err.endswith(
        f"berd submit: error: argument --samples: {refusal}\n"
    )
    assert list(storage.list()) == []


def test_submit_refuses_samples_for_a_snapshot_that_renders_with_workbench_and_starts_no_job(
    storage: Storage, berd: Berd, monkeypatch: pytest.MonkeyPatch
) -> None:
    store_snapshot(storage, "5.2.5")
    manifest = read_manifest(storage, SNAPSHOT_ID)
    drawn = replace(manifest, engine="BLENDER_WORKBENCH")
    storage.put(manifest_key(SNAPSHOT_ID), drawn.to_json().encode())

    assert berd("submit", SNAPSHOT_ID, "--samples", "250") == (
        1,
        "",
        f"berd submit: Snapshot {SNAPSHOT_ID} renders with Workbench, and a job is "
        "given a number of samples for Cycles and EEVEE only: Workbench has no such "
        "number. Submit the snapshot without samples.\n",
    )
    assert storage.list("jobs/") == []


def test_help_of_submit_says_what_samples_a_job_renders_with(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit):
        main(["submit", "--help"])

    help_text = " ".join(capsys.readouterr().out.split())
    assert (
        "--samples N the samples the job renders each frame with, for a scene that "
        "renders with Cycles or EEVEE (default: the samples of the scene)"
    ) in help_text


@pytest.mark.parametrize(
    ("resolution", "refusal"),
    [
        (
            "half",
            "A resolution is a share of the scene's, as 50%, or a width and a height "
            "in pixels, as 1280x720, got 'half'.",
        ),
        (
            "1280",
            "A resolution is a share of the scene's, as 50%, or a width and a height "
            "in pixels, as 1280x720, got '1280'.",
        ),
        ("0%", "0% of a frame is no frame. Ask for 1% or more."),
        ("2x2", "A frame is 4 to 65536 pixels wide and high, and 2 by 2 is not."),
    ],
)
def test_submit_refuses_a_resolution_that_is_none_and_starts_no_job(
    storage: Storage,
    capsys: pytest.CaptureFixture[str],
    resolution: str,
    refusal: str,
) -> None:
    with pytest.raises(SystemExit) as stopped:
        main(["submit", SNAPSHOT_ID, "--resolution", resolution])

    assert stopped.value.code == 2
    assert capsys.readouterr().err.endswith(
        f"berd submit: error: argument --resolution: {refusal}\n"
    )
    assert list(storage.list()) == []


def test_submit_refuses_a_share_of_the_scene_that_is_no_frame_and_starts_no_job(
    storage: Storage, berd: Berd
) -> None:
    store_snapshot(storage, "5.2.5")

    assert berd("submit", SNAPSHOT_ID, "--resolution", "24%") == (
        1,
        "",
        f"berd submit: 24% of the 16 by 16 of snapshot {SNAPSHOT_ID} is 3 by 3, and a "
        "frame is 4 to 65536 pixels wide and high. Ask for another share, or for a "
        "width and a height, as 1280x720.\n",
    )
    assert storage.list("jobs/") == []


def test_help_of_submit_says_what_resolution_a_job_renders_at(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit):
        main(["submit", "--help"])

    help_text = " ".join(capsys.readouterr().out.split())
    assert (
        "--resolution RESOLUTION the resolution the job renders its frames at: a "
        "share of the scene's, as 50%, or a width and a height in pixels, as "
        "1280x720 (default: the resolution of the scene)"
    ) in help_text


@pytest.mark.parametrize(
    ("frames", "refusal"),
    [
        (
            "five",
            "Frames are one frame, as 37, or a range of frames, as 1-24, got 'five'.",
        ),
        (
            "1-",
            "Frames are one frame, as 37, or a range of frames, as 1-24, got '1-'.",
        ),
        (
            "24-1",
            "The frames 24-1 end before they begin. Name the first frame first, "
            "as 1-24.",
        ),
    ],
)
def test_submit_refuses_frames_that_are_no_frame_and_no_range_and_starts_no_job(
    storage: Storage,
    capsys: pytest.CaptureFixture[str],
    frames: str,
    refusal: str,
) -> None:
    with pytest.raises(SystemExit) as stopped:
        main(["submit", SNAPSHOT_ID, "--frames", frames])

    assert stopped.value.code == 2
    assert capsys.readouterr().err.endswith(
        f"berd submit: error: argument --frames: {refusal}\n"
    )
    assert list(storage.list()) == []


def test_help_of_submit_says_what_frames_a_job_renders(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit):
        main(["submit", "--help"])

    help_text = " ".join(capsys.readouterr().out.split())
    assert (
        "--frames FRAMES the frames the job renders: one frame, as 37, or a range, "
        "as 1-24, among the frames of the scene (default: every frame of the scene)"
    ) in help_text


def test_help_of_submit_says_that_the_name_of_a_card_can_have_spaces(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit):
        main(["submit", "--help"])

    help_text = " ".join(capsys.readouterr().out.split())
    assert (
        'A name can have spaces for its hyphens, in quotes: "RTX PRO 6000".'
    ) in help_text


@pytest.mark.parametrize(
    ("arguments", "taken_for_a_card"),
    [
        ([SNAPSHOT_ID, "--gpu", "H100"], "H100"),
        (["--gpu", SNAPSHOT_ID], SNAPSHOT_ID),
        ([SNAPSHOT_ID, "--gpu", "RTX", "PRO", "6000"], "RTX"),
    ],
    ids=[
        "a card that is not offered",
        "the snapshot id after --gpu",
        "a name with spaces and no quotes",
    ],
)
def test_submit_refuses_what_is_no_card_after_gpu_and_says_where_the_snapshot_id_goes(
    storage: Storage,
    capsys: pytest.CaptureFixture[str],
    arguments: list[str],
    taken_for_a_card: str,
) -> None:
    with pytest.raises(SystemExit) as stopped:
        main(["submit", *arguments])

    assert stopped.value.code == 2
    assert capsys.readouterr().err.endswith(
        f"berd submit: error: argument --gpu: {taken_for_a_card!r} is not a card a "
        "job on Modal is given. Name RTX-PRO-6000, L40S or A10: those are the cards a "
        "render was measured on that have ray-tracing hardware. A GPU that is "
        "asked for without a name is the RTX-PRO-6000, which can be written "
        "RTX PRO 6000 as well. A name with spaces goes in quotes on the command "
        'line, as --gpu "RTX PRO 6000". The snapshot id goes before --gpu.\n'
    )
    assert list(storage.list()) == []


def test_storage_option_names_another_folder_than_the_variable(
    storage: Storage, berd: Berd, tmp_path: Path
) -> None:
    store_job(LocalFolderStorage(tmp_path / "elsewhere"), frames=(3,))

    exit_status, out, _ = berd("status", JOB_ID, "--storage", tmp_path / "elsewhere")

    assert exit_status == 0
    assert json.loads(out)["frames_done"] == 1
    assert berd("status", JOB_ID)[0] == 1


def test_storage_is_a_folder_in_the_home_directory_when_nothing_names_one(
    berd: Berd, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(STORAGE_VARIABLE, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    store_job(LocalFolderStorage(tmp_path / "berd"))

    assert berd("status", JOB_ID)[0] == 0


@pytest.mark.parametrize("verb", ["status", "preview", "video", "cancel"])
def test_verb_for_a_job_that_is_not_in_storage_exits_1_and_says_so(
    storage: Storage, berd: Berd, verb: str
) -> None:
    assert berd(verb, JOB_ID) == (
        1,
        "",
        f"berd {verb}: There is no job {JOB_ID}.\n",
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
    berd: Berd,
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

    exit_status, out, error = berd(
        "submit", SNAPSHOT_ID, *(tool.replace("MISSING", missing) for tool in tools)
    )

    assert (exit_status, out) == (1, "")
    assert error.startswith("berd submit: " + message.replace("MISSING", missing))
    assert storage.list("jobs/") == []


def test_submit_with_a_gpu_of_a_job_that_would_render_here_exits_1_and_starts_no_job(
    storage: Storage, berd: Berd, blender_version: str
) -> None:
    store_snapshot(storage, blender_version)

    exit_status, out, error = berd("submit", SNAPSHOT_ID, "--gpu")

    assert (exit_status, out) == (1, "")
    assert error == f"berd submit: {NO_GPU_TO_GIVE_HERE}\n"
    assert error.count("\n") == 1
    assert storage.list("jobs/") == []


def test_status_prints_the_gpu_of_a_job_that_has_one_and_null_for_one_without(
    storage: Storage, berd: Berd
) -> None:
    storage.put(spec_key(JOB_ID), replace(SPEC, gpu="RTX-PRO-6000").to_json().encode())
    with_a_gpu = json.loads(berd("status", JOB_ID)[1])
    store_job(storage)
    without = json.loads(berd("status", JOB_ID)[1])

    assert (with_a_gpu["gpu"], without["gpu"]) == ("RTX-PRO-6000", None)


def test_submit_without_a_blender_setting_takes_the_blender_that_berd_installed(
    storage: Storage,
    berd: Berd,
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

    exit_status, out, error = berd("submit", SNAPSHOT_ID)

    assert (exit_status, out) == (1, "")
    assert error.startswith(
        f"berd submit: {installed} is Blender 4.2.1, "
        f"and the snapshot was saved with Blender {blender_version}."
    )
    assert storage.list("jobs/") == []


def test_submit_of_a_snapshot_that_is_not_in_storage_exits_1(
    storage: Storage, berd: Berd
) -> None:
    assert berd("submit", SNAPSHOT_ID) == (
        1,
        "",
        f"berd submit: There is no snapshot {SNAPSHOT_ID}. "
        "Save a snapshot of the scene first.\n",
    )


def test_preview_is_written_to_the_temporary_directory_unless_a_file_is_named(
    storage: Storage,
    berd: Berd,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "temporary"))
    (tmp_path / "temporary").mkdir()
    store_job(storage, frames=(3, 4))
    storage.put(frame_key(JOB_ID, 7), frame_image((2048, 1024)))

    _, by_default, _ = berd("preview", JOB_ID)
    _, named, _ = berd(
        "preview", JOB_ID, "--frame", 7, "--size", 512, "--output", tmp_path / "small"
    )

    default_image = (
        tmp_path / "temporary" / "berd-previews" / f"{JOB_ID}_frame_0007.jpg"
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
    storage: Storage, storage_root: Path, berd: Berd
) -> None:
    store_job(storage)
    storage.put(video_key(JOB_ID), b"the video")

    exit_status, out, _ = berd("video", JOB_ID, "--expires-in", 5)

    video = json.loads(out)
    lifetime = datetime.fromisoformat(video["expires_at"]) - datetime.now(UTC)
    assert exit_status == 0
    assert video["link"] == (storage_root / video_key(JOB_ID)).as_uri()
    assert (video["size"], video["duration"]) == (9, 0.333)
    assert timedelta(minutes=4) < lifetime <= timedelta(minutes=5)


def test_video_of_a_job_that_is_still_rendering_exits_1_and_says_how_far_it_is(
    storage: Storage, berd: Berd
) -> None:
    store_job(storage, frames=(3, 4))

    assert berd("video", JOB_ID) == (
        1,
        "",
        f"berd video: Job {JOB_ID} has no video: "
        "it is rendering, 2 of 8 frames are done.\n",
    )


def test_video_of_a_cancelled_job_exits_1_also_when_a_video_is_in_storage(
    storage: Storage, berd: Berd
) -> None:
    store_job(storage, frames=tuple(SPEC.frames))
    storage.put(video_key(JOB_ID), b"video")
    storage.put(cancel_key(JOB_ID), b"")

    assert berd("video", JOB_ID) == (
        1,
        "",
        f"berd video: Job {JOB_ID} has no video: "
        "it was cancelled after 8 of 8 frames.\n",
    )
    assert json.loads(berd("status", JOB_ID)[1])["state"] == "cancelled"


def test_cancel_of_a_done_job_prints_it_as_done_and_marks_nothing(
    storage: Storage, berd: Berd
) -> None:
    store_job(storage, frames=tuple(SPEC.frames))
    storage.put(open_key(JOB_ID), b"")
    assert claim(storage, JOB_ID, RESULT)
    storage.put(video_key(JOB_ID), b"video")
    before = keys(storage, JOB_ID)

    exit_status, out, _ = berd("cancel", JOB_ID)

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
    storage: Storage, berd: Berd
) -> None:
    store_job(storage, frames=(3,))
    storage.put(open_key(JOB_ID), b"")

    exit_status, out, _ = berd("cancel", JOB_ID)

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
    assert "usage: berd" in capsys.readouterr().err
    assert list(storage.list()) == []
