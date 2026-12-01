import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from berd.backends.job_process import RESULT, claim, claim_key
from berd.core.job import (
    JobSpec,
    JobState,
    JobStatus,
    cancel_key,
    error_key,
    frame_key,
    job_prefix,
    spec_key,
    status_from_keys,
    video_key,
)
from berd.core.local_storage import LocalFolderStorage
from berd.core.snapshot import files_key
from berd.core.storage import Storage
from berd.worker import cli
from berd.worker.cli import BLENDER_VARIABLE, STORAGE_VARIABLE, main
from berd.worker.render_chunk import scene_key

from .conftest import KeepsTheClaimAtEachVideo
from .test_stitch import png

JOB_ID = "3f9a1c0b77e2"
SNAPSHOT_ID = "launch-20261125"
NO_BLENDER = "blender-must-not-start"
WORKER = Path(sys.executable).with_name("berd-worker")
WORKER_TIMEOUT_SECONDS = 300
MAX_MEAN_CHANNEL_ERROR = 6


@pytest.fixture
def storage_root(tmp_path: Path) -> Path:
    return tmp_path / "storage"


@pytest.fixture
def storage(storage_root: Path, blender_version: str) -> Storage:
    storage = LocalFolderStorage(storage_root)
    spec = JobSpec(
        snapshot_id=SNAPSHOT_ID,
        blender_version=blender_version,
        frame_start=1,
        frame_end=4,
        frame_rate=24,
    )
    storage.put(spec_key(JOB_ID), spec.to_json().encode())
    return storage


def status(storage: Storage) -> JobStatus:
    spec = JobSpec.from_json(storage.get(spec_key(JOB_ID)))
    keys = [stored.key for stored in storage.list(job_prefix(JOB_ID))]
    error = None
    if error_key(JOB_ID) in keys:
        error = storage.get(error_key(JOB_ID)).decode()
    return status_from_keys(JOB_ID, spec, keys, error)


def test_two_worker_processes_render_a_job_and_a_third_stitches_a_playable_video(
    storage: Storage,
    storage_root: Path,
    scene_file: Path,
    scene_size: tuple[int, int],
    blender: Path,
    ffmpeg: Path,
    probe_video: Callable[[Path], dict[str, Any]],
    read_pixels: Callable[[Path], bytes],
    tmp_path: Path,
) -> None:
    storage.put_file(scene_key(SNAPSHOT_ID), scene_file)

    def worker(*arguments: str) -> dict[str, Any]:
        completed = subprocess.run(
            [WORKER, *arguments, "--job", JOB_ID, "--storage", storage_root],
            check=True,
            capture_output=True,
            text=True,
            timeout=WORKER_TIMEOUT_SECONDS,
        )
        return json.loads(completed.stdout)

    render = ("render-chunk", "--blender", str(blender))
    assert worker(*render, "--start", "1", "--end", "2") == {
        "job": JOB_ID,
        "rendered": [1, 2],
    }
    assert worker(*render, "--start", "3", "--end", "4") == {
        "job": JOB_ID,
        "rendered": [3, 4],
    }
    assert status(storage) == JobStatus(JobState.STITCHING, 4, 4)
    assert worker("stitch", "--ffmpeg", str(ffmpeg)) == {
        "job": JOB_ID,
        "video": video_key(JOB_ID),
    }
    assert status(storage) == JobStatus(JobState.DONE, 4, 4)

    video = tmp_path / "render.mp4"
    storage.get_file(video_key(JOB_ID), video)
    width, height = scene_size
    assert probe_video(video) == {
        "codec_name": "h264",
        "pix_fmt": "yuv420p",
        "width": width,
        "height": height,
        "r_frame_rate": "24/1",
        "nb_read_frames": "4",
        "color_space": "bt709",
    }
    played = read_pixels(video)
    frame_bytes = width * height * 3
    assert len(played) == 4 * frame_bytes
    for index, frame in enumerate(range(1, 5)):
        image = tmp_path / f"{frame}.png"
        storage.get_file(frame_key(JOB_ID, frame), image)
        rendered = read_pixels(image)
        shown = played[index * frame_bytes : (index + 1) * frame_bytes]
        error = sum(abs(a - b) for a, b in zip(shown, rendered, strict=True))
        assert error / frame_bytes < MAX_MEAN_CHANNEL_ERROR


def test_stitch_that_cannot_use_the_frames_exits_1_and_says_why(
    storage: Storage, storage_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    exit_status = main(["stitch", "--job", JOB_ID, "--storage", str(storage_root)])

    assert exit_status == 1
    assert capsys.readouterr().err == (
        "berd-worker: 4 of 4 frames are missing: 1, 2, 3, 4\n"
    )
    assert status(storage).state == JobState.FAILED
    assert claim_key(JOB_ID) not in [stored.key for stored in storage.list()]


@pytest.mark.parametrize("claimed_before", [None, RESULT])
def test_stitch_by_hand_has_the_claim_of_the_job_by_the_time_its_video_is_there(
    storage: Storage,
    storage_root: Path,
    ffmpeg: Path,
    monkeypatch: pytest.MonkeyPatch,
    claimed_before: bytes | None,
) -> None:
    """A job nobody claimed is claimed for its result; one whose stitch failed has its claim and gets its video."""
    keeps = KeepsTheClaimAtEachVideo(storage_root)
    monkeypatch.setattr(cli, "storage_named", lambda setting: keeps)
    for frame in range(1, 5):
        storage.put(frame_key(JOB_ID, frame), png((90, 90, 90)))
    if claimed_before:
        assert claim(storage, JOB_ID, claimed_before)
        storage.put(error_key(JOB_ID), b"Stitching the video failed")
    arguments = ["stitch", "--job", JOB_ID, "--storage", str(storage_root)]

    exit_status = main([*arguments, "--ffmpeg", str(ffmpeg)])

    assert exit_status == 0
    assert keeps.claims == [RESULT]
    assert storage.get(claim_key(JOB_ID)) == RESULT
    assert video_key(JOB_ID) in [stored.key for stored in storage.list()]


def test_stitch_of_a_cancelled_job_exits_1_and_writes_no_video(
    storage: Storage, storage_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for frame in range(1, 5):
        storage.put(frame_key(JOB_ID, frame), b"rendered earlier")
    storage.put(cancel_key(JOB_ID), b"")

    exit_status = main(["stitch", "--job", JOB_ID, "--storage", str(storage_root)])

    assert exit_status == 1
    assert capsys.readouterr() == (
        "",
        f"berd-worker: Job {JOB_ID} is cancelled, and a cancelled job gets no video\n",
    )
    assert status(storage) == JobStatus(JobState.CANCELLED, 4, 4)


def test_storage_and_blender_come_from_the_environment_when_not_given(
    storage: Storage,
    storage_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    for frame in range(1, 5):
        storage.put(frame_key(JOB_ID, frame), b"rendered earlier")
    monkeypatch.setenv(STORAGE_VARIABLE, str(storage_root))
    monkeypatch.setenv(BLENDER_VARIABLE, NO_BLENDER)

    exit_status = main(["render-chunk", "--job", JOB_ID, "--start", "1", "--end", "4"])

    assert exit_status == 0
    assert json.loads(capsys.readouterr().out) == {"job": JOB_ID, "rendered": []}


def test_worker_renders_with_the_named_blender_then_the_variable_then_the_installed(
    storage: Storage,
    storage_root: Path,
    installed_stand_in: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started: list[Path | str] = []

    def record(*arguments: object, blender: Path | str) -> list[int]:
        started.append(blender)
        return []

    data_home, installed = installed_stand_in
    monkeypatch.setattr(cli, "render_chunk", record)
    monkeypatch.setenv(STORAGE_VARIABLE, str(storage_root))
    monkeypatch.setenv("XDG_DATA_HOME", str(data_home))
    render = ["render-chunk", "--job", JOB_ID, "--start", "1", "--end", "4"]

    monkeypatch.delenv(BLENDER_VARIABLE, raising=False)
    main(render)
    monkeypatch.setenv(BLENDER_VARIABLE, "/opt/blender/blender")
    main(render)
    main([*render, "--blender", "/named/blender"])

    assert started == [installed, "/opt/blender/blender", "/named/blender"]


def test_tilde_at_the_start_of_the_storage_folder_is_the_home_directory(
    storage: Storage,
    storage_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    for frame in range(1, 5):
        storage.put(frame_key(JOB_ID, frame), b"rendered earlier")
    monkeypatch.setenv("HOME", str(storage_root.parent))
    monkeypatch.setenv(BLENDER_VARIABLE, NO_BLENDER)
    render = ["render-chunk", "--job", JOB_ID, "--start", "1", "--end", "4"]

    exit_status = main([*render, "--storage", f"~/{storage_root.name}"])

    assert exit_status == 0
    assert json.loads(capsys.readouterr().out) == {"job": JOB_ID, "rendered": []}


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (["render-chunk", "--job", JOB_ID, "--start", "3", "--end", "9"], "3 to 9"),
        (
            ["render-chunk", "--job", "unknown", "--start", "1", "--end", "1"],
            "job.json",
        ),
        (["render-chunk", "--job", "No Job", "--start", "1", "--end", "1"], "Job id"),
        (
            ["render-chunk", "--job", JOB_ID, "--start", "1", "--end", "1"],
            "scene.blend",
        ),
        (["stitch", "--job", "unknown"], "job.json"),
    ],
)
def test_job_that_cannot_run_exits_1_and_says_why(
    storage: Storage,
    storage_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    arguments: list[str],
    message: str,
) -> None:
    monkeypatch.setenv(BLENDER_VARIABLE, NO_BLENDER)

    exit_status = main([*arguments, "--storage", str(storage_root)])

    assert exit_status == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("berd-worker: ")
    assert message in captured.err


def test_chunk_of_a_cancelled_job_exits_1_and_renders_nothing(
    storage: Storage,
    storage_root: Path,
    scene_file: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    storage.put_file(scene_key(SNAPSHOT_ID), scene_file)
    storage.put(cancel_key(JOB_ID), b"")
    monkeypatch.setenv(STORAGE_VARIABLE, str(storage_root))
    monkeypatch.setenv(BLENDER_VARIABLE, NO_BLENDER)

    exit_status = main(["render-chunk", "--job", JOB_ID, "--start", "1", "--end", "4"])

    assert exit_status == 1
    assert capsys.readouterr() == (
        "",
        f"berd-worker: Job {JOB_ID} is cancelled, "
        "and a cancelled job renders no frames\n",
    )
    assert status(storage) == JobStatus(JobState.CANCELLED, 0, 4)


def test_snapshot_whose_files_cannot_be_unpacked_exits_1_and_says_why(
    storage: Storage,
    storage_root: Path,
    scene_file: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    storage.put_file(scene_key(SNAPSHOT_ID), scene_file)
    storage.put(files_key(SNAPSHOT_ID), b"not an archive")
    monkeypatch.setenv(STORAGE_VARIABLE, str(storage_root))
    monkeypatch.setenv(BLENDER_VARIABLE, NO_BLENDER)

    exit_status = main(["render-chunk", "--job", JOB_ID, "--start", "1", "--end", "1"])

    assert exit_status == 1
    assert capsys.readouterr().err.startswith(
        f"berd-worker: The files of snapshot {SNAPSHOT_ID} cannot be unpacked"
    )
    assert status(storage) == JobStatus(JobState.RENDERING, 0, 4)


@pytest.mark.parametrize(
    "arguments",
    [
        [],
        ["render-chunk", "--job", JOB_ID, "--start", "1"],
        ["render-chunk", "--job", JOB_ID, "--start", "one", "--end", "2"],
        ["stitch"],
        ["stitch", "--job", JOB_ID],
    ],
)
def test_incomplete_command_line_exits_2(
    monkeypatch: pytest.MonkeyPatch, arguments: list[str]
) -> None:
    monkeypatch.delenv(STORAGE_VARIABLE, raising=False)

    with pytest.raises(SystemExit) as stopped:
        main(arguments)

    assert stopped.value.code == 2
