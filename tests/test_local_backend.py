import os
import struct
import subprocess
import sys
import threading
import time
import zlib
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any, get_protocol_members

import pytest

from berd import job_fetch
from berd.backends import local
from berd.backends.base import CannotRunJobError, RenderBackend, job_status
from berd.backends.job_process import (
    CANCEL,
    RESULT,
    claim,
    claim_key,
    closed_key,
    open_job,
    open_key,
)
from berd.backends.local import (
    BLENDER_VARIABLE,
    FFMPEG_VARIABLE,
    LocalBackend,
    local_backend,
)
from berd.core.job import (
    Chunk,
    JobError,
    JobSpec,
    JobState,
    JobStatus,
    cancel_key,
    error_key,
    frame_key,
    job_prefix,
    spec_key,
    video_key,
)
from berd.core.local_storage import LocalFolderStorage
from berd.core.snapshot import Manifest, PackedFile, manifest_key
from berd.core.storage import ObjectNotFoundError, Storage
from berd.worker.png import png_size
from berd.worker.render_chunk import scene_key

SNAPSHOT_ID = "launch-20261125"
SPEC = JobSpec(
    snapshot_id=SNAPSHOT_ID,
    blender_version="5.2.5",
    frame_start=1,
    frame_end=2,
    frame_rate=24,
    chunk_size=1,
)
RUNNING = (JobState.RENDERING, JobState.STITCHING)
WAIT_SECONDS = 120
STAND_IN_PATIENCE_SECONDS = 60
SUBMITTER_TIMEOUT_SECONDS = 30
BLENDER_TIMEOUT_SECONDS = 120
MAX_MEAN_CHANNEL_ERROR = 6
NO_FFMPEG = "ffmpeg-must-not-start"
RECORD_VARIABLE = "STAND_IN_RECORD"
NEXT_VARIABLE = "STAND_IN_NEXT"
STORAGE_VARIABLE = "STAND_IN_STORAGE"
ENDED_SUFFIX = ".ended"
ANIMATE_24_FRAMES = """
import sys

import bpy

cube = bpy.data.objects["Cube"]
cube.keyframe_insert("rotation_euler", frame=1)
cube.rotation_euler.z = 3
cube.keyframe_insert("rotation_euler", frame=24)
bpy.ops.wm.save_as_mainfile(filepath=sys.argv[-1])
"""
SUBMIT_AND_EXIT = """
import sys
from pathlib import Path

from berd.backends.local import LocalBackend
from berd.core.job import JobSpec
from berd.core.local_storage import LocalFolderStorage

root, blender, ffmpeg, spec = sys.argv[1:]
backend = LocalBackend(LocalFolderStorage(Path(root)), blender=blender, ffmpeg=ffmpeg)
print(backend.submit(JobSpec.from_json(spec)))
"""


def png_chunk(kind: bytes, body: bytes) -> bytes:
    checksum = zlib.crc32(kind + body)
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", checksum)


def gray_png(width: int, height: int) -> bytes:
    row = b"\x00" + b"\x80\x80\x80" * width
    return (
        b"\x89PNG\r\n\x1a\n"
        + png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + png_chunk(b"IDAT", zlib.compress(row * height))
        + png_chunk(b"IEND", b"")
    )


RENDERS_AT_ONCE = f"""#!{sys.executable}
import json
import sys
from pathlib import Path

_, _, output, *frames = sys.argv[sys.argv.index("--") + 1 :]
Path(output).mkdir()
for frame in frames:
    image = Path(output) / f"{{frame}}.png"
    image.write_bytes(bytes.fromhex("{gray_png(16, 16).hex()}"))
    report = {{"frame": int(frame), "path": str(image), "scene_device": None}}
    print("berd-frame " + json.dumps(report), flush=True)
"""
RECORDS_ITS_START = f"""#!{sys.executable}
import os
import sys
import time
from pathlib import Path

record = Path(os.environ["{RECORD_VARIABLE}"]) / str(os.getpid())
record.write_text(str(os.getsid(0)))
"""
NEVER_FINISHES = (
    RECORDS_ITS_START
    + f"""
time.sleep({STAND_IN_PATIENCE_SECONDS})
record.with_suffix("{ENDED_SUFFIX}").touch()
"""
)
FAILS = RECORDS_ITS_START + 'sys.exit("the stand-in failed")\n'
KILLS_THE_PROCESS_THAT_STARTED_IT = RECORDS_ITS_START + "os.kill(os.getppid(), 9)\n"
FAILS_THE_FIRST_TIME = (
    RECORDS_ITS_START
    + f"""
if len(list(Path(os.environ["{RECORD_VARIABLE}"]).iterdir())) == 1:
    sys.exit("the stand-in failed")
next_in_line = os.environ["{NEXT_VARIABLE}"]
os.execv(next_in_line, [next_in_line, *sys.argv[1:]])
"""
)
BLENDER_OF_THE_JOB = f"""#!{sys.executable}
import sys

if sys.argv[1:] == ["--version"]:
    print("Blender {SPEC.blender_version} LTS")
    sys.exit()
sys.exit("This Blender must not render.")
"""
NO_EGL = "Couldn't open libEGL.so.1: libEGL.so.1: cannot open shared object file"
BLENDER_WITH_NOTHING_TO_DRAW_WITH = f"""#!{sys.executable}
import os
import sys

if sys.argv[1:] == ["--version"]:
    print("Blender {SPEC.blender_version} LTS")
    sys.exit()
if "--python-expr" in sys.argv:
    print("{NO_EGL}", flush=True)
    os.abort()
sys.exit("This Blender must not render.")
"""
BLENDER_THAT_DRAWS = f"""#!{sys.executable}
import sys

if sys.argv[1:] == ["--version"]:
    print("Blender {SPEC.blender_version} LTS")
    sys.exit()
if "--python-expr" in sys.argv:
    sys.exit()
sys.exit("This Blender must not render.")
"""
FFMPEG_WITH_THE_ENCODER = f"""#!{sys.executable}
import sys

if sys.argv[1:] == ["-hide_banner", "-encoders"]:
    print(" V....D libx264              H.264 / AVC / MPEG-4 AVC")
    sys.exit()
sys.exit("This ffmpeg must not encode.")
"""
ENCODES_ONCE_THE_JOB_IS_CANCELLED = (
    RECORDS_ITS_START
    + f"""
while not list(Path(os.environ["{STORAGE_VARIABLE}"]).glob("jobs/*/cancelled")):
    time.sleep(0.001)
Path(sys.argv[-1]).write_bytes(b"video")
print("frame=2")
"""
)


def wait_until(condition: Callable[[], bool], what: str) -> None:
    deadline = time.monotonic() + WAIT_SECONDS
    while not condition():
        if time.monotonic() > deadline:
            pytest.fail(f"Gave up waiting until {what}")
        time.sleep(0.02)


def keys(storage: Storage, job_id: str) -> list[str]:
    return [stored.key for stored in storage.list(job_prefix(job_id))]


def has_ended(storage: Storage, job_id: str) -> bool:
    return (
        closed_key(job_id) in keys(storage, job_id)
        and job_status(storage, job_id).state not in RUNNING
    )


def wait_for_the_end(storage: Storage, job_id: str) -> None:
    wait_until(lambda: has_ended(storage, job_id), "the job has ended")


def is_running(process_id: int) -> bool:
    try:
        os.kill(process_id, 0)
    except ProcessLookupError:
        return False
    return True


def claim_together(
    storage: Storage, together: threading.Barrier, job_id: str, ending: bytes
) -> bool:
    together.wait()
    return claim(storage, job_id, ending)


def started(record: Path) -> list[int]:
    return sorted(int(path.name) for path in record.iterdir() if path.name.isdigit())


def ended_on_their_own(record: Path) -> list[Path]:
    return list(record.glob(f"*{ENDED_SUFFIX}"))


def session_of(record: Path, process_id: int) -> int:
    return int((record / str(process_id)).read_text())


@pytest.fixture
def storage_root(tmp_path: Path) -> Path:
    return tmp_path / "storage"


@pytest.fixture
def storage(storage_root: Path) -> Storage:
    storage = LocalFolderStorage(storage_root)
    storage.put(scene_key(SNAPSHOT_ID), b"scene")
    return storage


@pytest.fixture
def record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "record"
    path.mkdir()
    monkeypatch.setenv(RECORD_VARIABLE, str(path))
    return path


@pytest.fixture
def stand_in(tmp_path: Path) -> Callable[[str], Path]:
    def write(script: str) -> Path:
        path = tmp_path / f"stand-in-{len(list(tmp_path.glob('stand-in-*')))}"
        path.write_text(script)
        path.chmod(0o755)
        return path

    return write


@pytest.fixture
def cancel_is_seen_only_before_a_step(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(local, "POLL_SECONDS", WAIT_SECONDS)


@pytest.fixture
def run_to_the_end(storage: Storage) -> Iterator[Callable[..., str]]:
    submitted = []

    def submit(backend: LocalBackend, spec: JobSpec = SPEC, wait: bool = True) -> str:
        job_id = backend.submit(spec)
        submitted.append((backend, job_id))
        if wait:
            wait_for_the_end(storage, job_id)
        return job_id

    yield submit
    for backend, job_id in submitted:
        backend.cancel(job_id)
        wait_for_the_end(storage, job_id)


def test_24_frame_job_renders_and_stitches_into_a_playable_video(
    storage: Storage,
    run_to_the_end: Callable[..., str],
    scene_file: Path,
    scene_size: tuple[int, int],
    blender: Path,
    blender_version: str,
    ffmpeg: Path,
    probe_video: Callable[[Path], dict[str, Any]],
    read_pixels: Callable[[Path], bytes],
    tmp_path: Path,
) -> None:
    animated_scene = tmp_path / "animated.blend"
    subprocess.run(
        [
            blender,
            "--background",
            scene_file,
            "--python-exit-code",
            "1",
            "--python-expr",
            ANIMATE_24_FRAMES,
            "--",
            animated_scene,
        ],
        check=True,
        capture_output=True,
        timeout=BLENDER_TIMEOUT_SECONDS,
    )
    storage.put_file(scene_key(SNAPSHOT_ID), animated_scene)
    backend = LocalBackend(storage, blender=blender, ffmpeg=ffmpeg)
    spec = JobSpec(
        snapshot_id=SNAPSHOT_ID,
        blender_version=blender_version,
        frame_start=1,
        frame_end=24,
        frame_rate=24,
    )

    job_id = run_to_the_end(backend, spec, wait=False)
    seen = [backend.status(job_id)]
    while seen[-1].state in RUNNING:
        wait_until(lambda: backend.status(job_id) != seen[-1], "the job moves on")
        seen.append(backend.status(job_id))

    assert seen[0] == JobStatus(JobState.RENDERING, 0, 24)
    assert seen[-1] == JobStatus(JobState.DONE, 24, 24)
    assert [status.frames_done for status in seen] == sorted(
        status.frames_done for status in seen
    )
    video = tmp_path / "render.mp4"
    storage.get_file(video_key(job_id), video)
    width, height = scene_size
    assert probe_video(video) == {
        "codec_name": "h264",
        "pix_fmt": "yuv420p",
        "width": width,
        "height": height,
        "r_frame_rate": "24/1",
        "nb_read_frames": "24",
        "color_space": "bt709",
    }
    played = read_pixels(video)
    frame_bytes = width * height * 3
    assert len(played) == 24 * frame_bytes
    rendered_frames = []
    for index, frame in enumerate(spec.frames):
        image = tmp_path / f"{frame}.png"
        storage.get_file(frame_key(job_id, frame), image)
        rendered = read_pixels(image)
        rendered_frames.append(rendered)
        shown = played[index * frame_bytes : (index + 1) * frame_bytes]
        error = sum(abs(a - b) for a, b in zip(shown, rendered, strict=True))
        assert error / frame_bytes < MAX_MEAN_CHANNEL_ERROR
    assert len(set(rendered_frames)) == 24


def test_job_of_one_frame_ends_with_its_frame_and_a_video_of_one_frame(
    storage: Storage,
    run_to_the_end: Callable[..., str],
    scene_file: Path,
    scene_size: tuple[int, int],
    blender: Path,
    blender_version: str,
    ffmpeg: Path,
    probe_video: Callable[[Path], dict[str, Any]],
    read_pixels: Callable[[Path], bytes],
    tmp_path: Path,
) -> None:
    storage.put_file(scene_key(SNAPSHOT_ID), scene_file)
    backend = LocalBackend(storage, blender=blender, ffmpeg=ffmpeg)
    a_still = JobSpec(
        snapshot_id=SNAPSHOT_ID,
        blender_version=blender_version,
        frame_start=7,
        frame_end=7,
        frame_rate=24,
        chunk_size=None,
    )

    job_id = run_to_the_end(backend, a_still)

    assert a_still.chunks() == [Chunk(7, 7)]
    assert backend.status(job_id) == JobStatus(JobState.DONE, 1, 1)
    assert [key for key in keys(storage, job_id) if "/frames/" in key] == [
        frame_key(job_id, 7)
    ]
    said: list[str] = []
    folder = tmp_path / "fetched"
    last = job_fetch.fetch(storage, job_id, folder, said.append)
    assert sorted(path.name for path in folder.rglob("*") if path.is_file()) == [
        "frame_0007.png",
        "render.mp4",
    ]
    assert said[0].startswith(
        f"Job {job_id} is done. Storage holds the 1 frame and the video of it, "
    )
    assert last == f"{folder} has the 1 frame and the video of job {job_id}."
    width, height = scene_size
    assert probe_video(folder / "render.mp4") == {
        "codec_name": "h264",
        "pix_fmt": "yuv420p",
        "width": width,
        "height": height,
        "r_frame_rate": "24/1",
        "nb_read_frames": "1",
        "color_space": "bt709",
    }
    still = read_pixels(folder / "frames" / "frame_0007.png")
    shown = read_pixels(folder / "render.mp4")
    assert len(shown) == len(still) == width * height * 3
    error = sum(abs(a - b) for a, b in zip(shown, still, strict=True))
    assert error / len(still) < MAX_MEAN_CHANNEL_ERROR


def test_job_whose_video_blender_makes_ends_with_its_video_where_there_is_no_ffmpeg(
    storage: Storage,
    run_to_the_end: Callable[..., str],
    scene_file: Path,
    scene_size: tuple[int, int],
    blender: Path,
    blender_version: str,
    probe_video: Callable[[Path], dict[str, Any]],
    read_pixels: Callable[[Path], bytes],
    tmp_path: Path,
) -> None:
    storage.put_file(scene_key(SNAPSHOT_ID), scene_file)
    backend = LocalBackend(
        storage, blender=blender, ffmpeg=NO_FFMPEG, video_by_blender=True
    )
    two_frames = JobSpec(
        snapshot_id=SNAPSHOT_ID,
        blender_version=blender_version,
        frame_start=1,
        frame_end=2,
        frame_rate=24,
    )

    backend.check(two_frames)
    job_id = run_to_the_end(backend, two_frames)

    assert backend.status(job_id) == JobStatus(JobState.DONE, 2, 2)
    video = tmp_path / "render.mp4"
    storage.get_file(video_key(job_id), video)
    width, height = scene_size
    assert probe_video(video) == {
        "codec_name": "h264",
        "pix_fmt": "yuv420p",
        "width": width,
        "height": height,
        "r_frame_rate": "24/1",
        "nb_read_frames": "2",
        "color_space": "bt709",
    }
    played = read_pixels(video)
    frame_bytes = width * height * 3
    for index, frame in enumerate(two_frames.frames):
        image = tmp_path / f"{frame}.png"
        storage.get_file(frame_key(job_id, frame), image)
        shown = played[index * frame_bytes : (index + 1) * frame_bytes]
        error = sum(abs(a - b) for a, b in zip(shown, read_pixels(image), strict=True))
        assert error / frame_bytes < MAX_MEAN_CHANNEL_ERROR


@pytest.mark.parametrize(
    ("resolution", "of_the_video"),
    [((30, 18), (30, 18)), ((31, 17), (32, 18))],
    ids=["even sides", "odd sides"],
)
def test_job_that_names_a_resolution_ends_with_frames_and_a_video_at_that_resolution(
    storage: Storage,
    run_to_the_end: Callable[..., str],
    scene_file: Path,
    scene_size: tuple[int, int],
    blender: Path,
    blender_version: str,
    ffmpeg: Path,
    probe_video: Callable[[Path], dict[str, Any]],
    tmp_path: Path,
    resolution: tuple[int, int],
    of_the_video: tuple[int, int],
) -> None:
    storage.put_file(scene_key(SNAPSHOT_ID), scene_file)
    backend = LocalBackend(storage, blender=blender, ffmpeg=ffmpeg)
    smaller = JobSpec(
        snapshot_id=SNAPSHOT_ID,
        blender_version=blender_version,
        frame_start=3,
        frame_end=4,
        frame_rate=24,
        chunk_size=None,
        width=resolution[0],
        height=resolution[1],
    )

    job_id = run_to_the_end(backend, smaller)

    assert resolution != scene_size
    assert backend.status(job_id) == JobStatus(JobState.DONE, 2, 2)
    for frame in (3, 4):
        assert png_size(storage.get(frame_key(job_id, frame))) == resolution
    video = tmp_path / "render.mp4"
    storage.get_file(video_key(job_id), video)
    probed = probe_video(video)
    assert (probed["width"], probed["height"]) == of_the_video
    assert probed["nb_read_frames"] == "2"


def test_job_keeps_running_after_the_process_that_submitted_it_exits(
    storage: Storage,
    storage_root: Path,
    stand_in: Callable[[str], Path],
    record: Path,
) -> None:
    submitter = subprocess.run(
        [
            sys.executable,
            "-c",
            SUBMIT_AND_EXIT,
            storage_root,
            stand_in(NEVER_FINISHES),
            "ffmpeg",
            SPEC.to_json(),
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=SUBMITTER_TIMEOUT_SECONDS,
    )
    job_id = submitter.stdout.strip()
    try:
        wait_until(lambda: started(record), "the render has started")

        assert is_running(started(record)[0])
        assert session_of(record, started(record)[0]) != os.getsid(0)
        assert job_status(storage, job_id) == JobStatus(JobState.RENDERING, 0, 2)
    finally:
        LocalBackend(storage).cancel(job_id)
        wait_for_the_end(storage, job_id)


@pytest.mark.usefixtures("cancel_is_seen_only_before_a_step")
def test_job_cancelled_before_it_starts_renders_nothing(
    storage: Storage, stand_in: Callable[[str], Path], record: Path
) -> None:
    backend = LocalBackend(storage, blender=stand_in(RECORDS_ITS_START))
    job_id = open_job(storage, SPEC)
    backend.cancel(job_id)

    backend.run(job_id)

    assert backend.status(job_id) == JobStatus(JobState.CANCELLED, 0, 2)
    assert started(record) == []
    assert keys(storage, job_id) == [
        cancel_key(job_id),
        claim_key(job_id),
        closed_key(job_id),
        spec_key(job_id),
        open_key(job_id),
    ]


def test_chunk_that_fails_once_is_retried_and_the_job_finishes(
    storage: Storage,
    run_to_the_end: Callable[..., str],
    stand_in: Callable[[str], Path],
    record: Path,
    ffmpeg: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(NEXT_VARIABLE, str(stand_in(RENDERS_AT_ONCE)))
    backend = LocalBackend(
        storage, blender=stand_in(FAILS_THE_FIRST_TIME), ffmpeg=ffmpeg, attempts=2
    )

    job_id = run_to_the_end(backend)

    assert backend.status(job_id) == JobStatus(JobState.DONE, 2, 2)
    assert len(started(record)) == 3


def test_chunk_that_keeps_failing_fails_the_job_when_its_attempts_are_used_up(
    storage: Storage,
    run_to_the_end: Callable[..., str],
    stand_in: Callable[[str], Path],
    record: Path,
) -> None:
    backend = LocalBackend(storage, blender=stand_in(FAILS), attempts=3)

    job_id = run_to_the_end(backend)

    status = backend.status(job_id)
    assert (status.state, status.frames_done) == (JobState.FAILED, 0)
    assert status.last_error.startswith(
        "Rendering frames 1 to 1 failed, attempt 3 of 3: Blender exited with status 1"
    )
    assert status.last_error.endswith("the stand-in failed")
    assert storage.get(error_key(job_id)).decode() == status.last_error
    assert len(started(record)) == 3


def test_stitch_that_keeps_failing_fails_the_job_when_its_attempts_are_used_up(
    storage: Storage,
    run_to_the_end: Callable[..., str],
    stand_in: Callable[[str], Path],
    record: Path,
) -> None:
    backend = LocalBackend(
        storage, blender=stand_in(RENDERS_AT_ONCE), ffmpeg=stand_in(FAILS), attempts=2
    )

    job_id = run_to_the_end(backend)

    status = backend.status(job_id)
    assert (status.state, status.frames_done) == (JobState.FAILED, 2)
    assert status.last_error.startswith(
        "Stitching the video failed, attempt 2 of 2: ffmpeg exited with status 1"
    )
    assert len(started(record)) == 2


def test_job_is_not_failed_while_a_failed_stitch_is_tried_again(
    storage: Storage,
    run_to_the_end: Callable[..., str],
    stand_in: Callable[[str], Path],
    record: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(NEXT_VARIABLE, str(stand_in(NEVER_FINISHES)))
    backend = LocalBackend(
        storage,
        blender=stand_in(RENDERS_AT_ONCE),
        ffmpeg=stand_in(FAILS_THE_FIRST_TIME),
    )
    job_id = run_to_the_end(backend, wait=False)

    wait_until(lambda: len(started(record)) == 2, "the stitch is tried again")

    assert backend.status(job_id) == JobStatus(JobState.STITCHING, 2, 2)
    assert error_key(job_id) not in keys(storage, job_id)


def test_chunk_whose_process_dies_is_tried_again(
    storage: Storage,
    run_to_the_end: Callable[..., str],
    stand_in: Callable[[str], Path],
    record: Path,
) -> None:
    backend = LocalBackend(
        storage, blender=stand_in(KILLS_THE_PROCESS_THAT_STARTED_IT), attempts=2
    )

    job_id = run_to_the_end(backend)

    assert backend.status(job_id).last_error == (
        "Rendering frames 1 to 1 failed, attempt 2 of 2: "
        "stopped without a result, exit status -9"
    )
    assert len(started(record)) == 2


def test_render_that_takes_too_long_is_stopped_and_fails_the_job(
    storage: Storage,
    run_to_the_end: Callable[..., str],
    stand_in: Callable[[str], Path],
    record: Path,
) -> None:
    backend = LocalBackend(
        storage,
        blender=stand_in(NEVER_FINISHES),
        attempts=2,
        frame_timeout=timedelta(seconds=2),
    )

    job_id = run_to_the_end(backend)

    status = backend.status(job_id)
    assert status.state == JobState.FAILED
    assert status.last_error == (
        "Rendering frames 1 to 1 failed, attempt 2 of 2: timed out after 2 seconds"
    )
    assert len(started(record)) == 2
    assert not any(is_running(process_id) for process_id in started(record))


def test_stitch_that_takes_too_long_is_stopped_and_fails_the_job(
    storage: Storage,
    run_to_the_end: Callable[..., str],
    stand_in: Callable[[str], Path],
    record: Path,
) -> None:
    backend = LocalBackend(
        storage,
        blender=stand_in(RENDERS_AT_ONCE),
        ffmpeg=stand_in(NEVER_FINISHES),
        attempts=1,
        stitch_timeout=timedelta(seconds=2),
    )

    job_id = run_to_the_end(backend)

    status = backend.status(job_id)
    assert (status.state, status.frames_done) == (JobState.FAILED, 2)
    assert status.last_error == (
        "Stitching the video failed, attempt 1 of 1: timed out after 2 seconds"
    )
    assert not any(is_running(process_id) for process_id in started(record))


def test_timeout_of_a_chunk_grows_with_its_frames(
    storage: Storage,
    run_to_the_end: Callable[..., str],
    stand_in: Callable[[str], Path],
    record: Path,
) -> None:
    backend = LocalBackend(
        storage,
        blender=stand_in(NEVER_FINISHES),
        attempts=1,
        frame_timeout=timedelta(seconds=0.25),
    )

    job_id = run_to_the_end(backend, replace(SPEC, frame_end=3, chunk_size=3))

    assert backend.status(job_id).last_error == (
        "Rendering frames 1 to 3 failed, attempt 1 of 1: timed out after 0.75 seconds"
    )


def test_cancel_stops_a_running_render_and_the_job_stays_cancelled(
    storage: Storage,
    run_to_the_end: Callable[..., str],
    stand_in: Callable[[str], Path],
    record: Path,
) -> None:
    backend = LocalBackend(storage, blender=stand_in(NEVER_FINISHES))
    job_id = run_to_the_end(backend, wait=False)
    wait_until(lambda: started(record), "the render has started")
    (render,) = started(record)
    runner = session_of(record, render)

    backend.cancel(job_id)

    assert backend.status(job_id) == JobStatus(JobState.CANCELLED, 0, 2)
    wait_for_the_end(storage, job_id)
    assert started(record) == [render]
    assert not is_running(render)
    assert ended_on_their_own(record) == []
    wait_until(lambda: not is_running(runner), "the process of the job is gone")
    assert backend.status(job_id) == JobStatus(JobState.CANCELLED, 0, 2)
    assert keys(storage, job_id) == [
        cancel_key(job_id),
        claim_key(job_id),
        closed_key(job_id),
        spec_key(job_id),
        open_key(job_id),
    ]


def test_cancel_stops_a_running_stitch_and_the_job_stays_cancelled(
    storage: Storage,
    run_to_the_end: Callable[..., str],
    stand_in: Callable[[str], Path],
    record: Path,
) -> None:
    backend = LocalBackend(
        storage, blender=stand_in(RENDERS_AT_ONCE), ffmpeg=stand_in(NEVER_FINISHES)
    )
    job_id = run_to_the_end(backend, wait=False)
    wait_until(lambda: started(record), "the stitch has started")

    backend.cancel(job_id)

    assert backend.status(job_id) == JobStatus(JobState.CANCELLED, 2, 2)
    wait_for_the_end(storage, job_id)
    assert len(started(record)) == 1
    assert not is_running(started(record)[0])
    assert ended_on_their_own(record) == []
    assert backend.status(job_id) == JobStatus(JobState.CANCELLED, 2, 2)
    assert video_key(job_id) not in keys(storage, job_id)


def test_video_that_is_ready_after_the_cancel_is_discarded(
    storage: Storage,
    storage_root: Path,
    run_to_the_end: Callable[..., str],
    stand_in: Callable[[str], Path],
    record: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(STORAGE_VARIABLE, str(storage_root))
    backend = LocalBackend(
        storage,
        blender=stand_in(RENDERS_AT_ONCE),
        ffmpeg=stand_in(ENCODES_ONCE_THE_JOB_IS_CANCELLED),
    )
    job_id = run_to_the_end(backend, wait=False)
    wait_until(lambda: started(record), "the stitch has started")

    backend.cancel(job_id)
    wait_for_the_end(storage, job_id)

    assert backend.status(job_id) == JobStatus(JobState.CANCELLED, 2, 2)
    assert video_key(job_id) not in keys(storage, job_id)


def test_local_backend_has_the_claim_of_its_job_by_the_time_its_video_is_there(
    storage: Storage,
    stand_in: Callable[[str], Path],
    ffmpeg: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The steps of the backend run in processes of their own; the video is moved to its key in this one."""
    backend = LocalBackend(storage, blender=stand_in(RENDERS_AT_ONCE), ffmpeg=ffmpeg)
    job_id = open_job(storage, SPEC)
    claims = []
    move = LocalFolderStorage.rename

    def moved(storage: LocalFolderStorage, source: str, destination: str) -> None:
        if destination == video_key(job_id):
            claims.append(storage.get(claim_key(job_id)))
        move(storage, source, destination)

    monkeypatch.setattr(LocalFolderStorage, "rename", moved)

    backend.run(job_id)

    assert claims == [RESULT]
    assert backend.status(job_id) == JobStatus(JobState.DONE, 2, 2)


def test_cancel_of_a_done_job_changes_nothing(
    storage: Storage,
    run_to_the_end: Callable[..., str],
    stand_in: Callable[[str], Path],
    ffmpeg: Path,
) -> None:
    backend = LocalBackend(storage, blender=stand_in(RENDERS_AT_ONCE), ffmpeg=ffmpeg)
    job_id = run_to_the_end(backend)
    before = keys(storage, job_id)

    backend.cancel(job_id)

    assert backend.status(job_id) == JobStatus(JobState.DONE, 2, 2)
    assert keys(storage, job_id) == before


def test_cancel_of_a_failed_job_changes_nothing(
    storage: Storage,
    run_to_the_end: Callable[..., str],
    stand_in: Callable[[str], Path],
    record: Path,
) -> None:
    backend = LocalBackend(storage, blender=stand_in(FAILS), attempts=1)
    job_id = run_to_the_end(backend)
    before = keys(storage, job_id)

    backend.cancel(job_id)

    assert backend.status(job_id).state == JobState.FAILED
    assert keys(storage, job_id) == before


def test_job_that_was_cancelled_can_no_longer_be_claimed_for_a_result(
    storage: Storage,
) -> None:
    job_id = "3f9a1c0b77e2"
    storage.put(spec_key(job_id), SPEC.to_json().encode())
    storage.put(open_key(job_id), b"")

    LocalBackend(storage).cancel(job_id)

    assert not claim(storage, job_id, RESULT)
    assert storage.get(claim_key(job_id)) == CANCEL
    assert keys(storage, job_id) == [
        cancel_key(job_id),
        claim_key(job_id),
        spec_key(job_id),
        open_key(job_id),
    ]


def test_job_that_was_claimed_for_a_result_can_no_longer_be_cancelled(
    storage: Storage,
) -> None:
    job_id = "3f9a1c0b77e2"
    storage.put(spec_key(job_id), SPEC.to_json().encode())
    storage.put(open_key(job_id), b"")
    assert claim(storage, job_id, RESULT)

    LocalBackend(storage).cancel(job_id)

    assert storage.get(claim_key(job_id)) == RESULT
    assert cancel_key(job_id) not in keys(storage, job_id)
    assert job_status(storage, job_id).state in RUNNING


def test_job_that_the_backend_did_not_start_is_cancelled_and_renders_nothing_when_it_starts_later(
    storage: Storage, stand_in: Callable[[str], Path], record: Path, ffmpeg: Path
) -> None:
    job_id = "3f9a1c0b77e2"
    storage.put(spec_key(job_id), SPEC.to_json().encode())
    backend = LocalBackend(storage, blender=stand_in(RECORDS_ITS_START), ffmpeg=ffmpeg)

    backend.cancel(job_id)
    backend.run(job_id)

    assert backend.status(job_id) == JobStatus(JobState.CANCELLED, 0, 2)
    assert storage.get(claim_key(job_id)) == CANCEL
    assert not started(record)
    assert keys(storage, job_id) == sorted(
        [cancel_key(job_id), claim_key(job_id), closed_key(job_id), spec_key(job_id)]
    )


@pytest.mark.parametrize("renders", [RENDERS_AT_ONCE, FAILS])
def test_job_process_that_cannot_claim_the_job_publishes_no_result(
    storage: Storage,
    stand_in: Callable[[str], Path],
    record: Path,
    ffmpeg: Path,
    renders: str,
) -> None:
    job_id = "3f9a1c0b77e2"
    storage.put(spec_key(job_id), SPEC.to_json().encode())
    assert claim(storage, job_id, RESULT)
    backend = LocalBackend(
        storage, blender=stand_in(renders), ffmpeg=ffmpeg, attempts=1
    )

    backend.run(job_id)

    assert video_key(job_id) not in keys(storage, job_id)
    assert error_key(job_id) not in keys(storage, job_id)
    assert cancel_key(job_id) not in keys(storage, job_id)
    assert closed_key(job_id) in keys(storage, job_id)
    assert job_status(storage, job_id).state in RUNNING


def test_cancel_that_stopped_after_its_claim_is_finished_by_the_next_cancel(
    storage: Storage,
) -> None:
    job_id = "3f9a1c0b77e2"
    storage.put(spec_key(job_id), SPEC.to_json().encode())
    storage.put(open_key(job_id), b"")
    assert claim(storage, job_id, CANCEL)
    assert job_status(storage, job_id) == JobStatus(JobState.RENDERING, 0, 2)

    LocalBackend(storage).cancel(job_id)

    assert job_status(storage, job_id) == JobStatus(JobState.CANCELLED, 0, 2)


def test_cancel_that_stopped_after_its_claim_is_finished_by_the_job_process(
    storage: Storage,
    run_to_the_end: Callable[..., str],
    stand_in: Callable[[str], Path],
    record: Path,
) -> None:
    backend = LocalBackend(storage, blender=stand_in(NEVER_FINISHES))
    job_id = run_to_the_end(backend, wait=False)
    wait_until(lambda: started(record), "the render has started")

    assert claim(storage, job_id, CANCEL)
    wait_until(lambda: closed_key(job_id) in keys(storage, job_id), "the job is closed")

    assert backend.status(job_id) == JobStatus(JobState.CANCELLED, 0, 2)
    assert not is_running(started(record)[0])
    assert ended_on_their_own(record) == []


def test_only_one_of_a_cancel_and_a_result_claims_a_job(storage: Storage) -> None:
    endings = [CANCEL, RESULT]
    with ThreadPoolExecutor(max_workers=2) as pool:
        for round_number in range(300):
            job_id = f"race-{round_number}"
            together = threading.Barrier(2)

            claims = [
                pool.submit(claim_together, storage, together, job_id, ending)
                for ending in endings
            ]
            claimed = [claimant.result() for claimant in claims]

            assert sorted(claimed) == [False, True]
            assert storage.get(claim_key(job_id)) == endings[claimed.index(True)]


def test_unknown_job_has_no_status_and_cannot_be_cancelled(storage: Storage) -> None:
    backend = LocalBackend(storage)

    with pytest.raises(ObjectNotFoundError):
        backend.status("3f9a1c0b77e2")
    with pytest.raises(ObjectNotFoundError):
        backend.cancel("3f9a1c0b77e2")
    with pytest.raises(JobError):
        backend.cancel("Not A Job")
    assert storage.list("jobs/") == []


@pytest.mark.parametrize(
    "settings",
    [
        {"attempts": 0},
        {"attempts": 1.5},
        {"frame_timeout": timedelta(0)},
        {"stitch_timeout": timedelta(seconds=-1)},
    ],
)
def test_settings_that_allow_no_work_are_rejected(
    storage: Storage, settings: dict[str, Any]
) -> None:
    with pytest.raises(ValueError, match=next(iter(settings))):
        LocalBackend(storage, **settings)


def test_local_backend_has_every_operation_of_a_render_backend() -> None:
    assert get_protocol_members(RenderBackend) <= set(vars(LocalBackend))
    assert get_protocol_members(RenderBackend) == {
        "check",
        "submit",
        "status",
        "cancel",
    }


def test_tools_are_the_named_ones_then_the_variables_then_found_by_name(
    storage: Storage, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "nothing-installed"))
    monkeypatch.delenv(BLENDER_VARIABLE, raising=False)
    monkeypatch.delenv(FFMPEG_VARIABLE, raising=False)
    by_name = local_backend(storage)
    monkeypatch.setenv(BLENDER_VARIABLE, "/opt/blender/blender")
    monkeypatch.setenv(FFMPEG_VARIABLE, "/opt/ffmpeg")
    by_variable = local_backend(storage)
    named = local_backend(storage, "/named/blender", "/named/ffmpeg")

    assert (by_name.blender, by_name.ffmpeg) == ("blender", "ffmpeg")
    assert (by_variable.blender, by_variable.ffmpeg) == (
        "/opt/blender/blender",
        "/opt/ffmpeg",
    )
    assert (named.blender, named.ffmpeg) == ("/named/blender", "/named/ffmpeg")
    assert by_name.storage is storage


def test_blender_that_berd_installed_is_taken_before_the_one_on_path(
    storage: Storage,
    installed_stand_in: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data_home, installed = installed_stand_in
    monkeypatch.setenv("XDG_DATA_HOME", str(data_home))
    monkeypatch.delenv(BLENDER_VARIABLE, raising=False)
    without_a_setting = local_backend(storage)
    monkeypatch.setenv(BLENDER_VARIABLE, "/opt/blender/blender")
    by_variable = local_backend(storage)

    assert without_a_setting.blender == installed
    assert by_variable.blender == "/opt/blender/blender"


def test_tool_named_without_a_folder_is_looked_up_on_path(
    storage: Storage, stand_in: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    blender, ffmpeg = stand_in(BLENDER_OF_THE_JOB), stand_in(FFMPEG_WITH_THE_ENCODER)
    monkeypatch.setenv("PATH", str(blender.parent))
    by_name = LocalBackend(storage, blender=blender.name, ffmpeg=ffmpeg.name)

    by_name.check(SPEC)
    with pytest.raises(CannotRunJobError, match="Blender was not found as 'blender'"):
        LocalBackend(storage).check(SPEC)


def test_check_tells_whether_the_tools_can_run_the_job_and_starts_nothing(
    storage: Storage, stand_in: Callable[[str], Path]
) -> None:
    backend = LocalBackend(
        storage,
        blender=stand_in(BLENDER_OF_THE_JOB),
        ffmpeg=stand_in(FFMPEG_WITH_THE_ENCODER),
    )

    backend.check(SPEC)
    with pytest.raises(
        CannotRunJobError,
        match=r"is Blender 5\.2\.5, and the snapshot was saved with Blender 5\.3\.0",
    ):
        backend.check(replace(SPEC, blender_version="5.3.0"))

    assert storage.list("jobs/") == []


def test_check_asks_for_no_ffmpeg_of_a_backend_whose_video_blender_makes(
    storage: Storage, stand_in: Callable[[str], Path]
) -> None:
    blender = stand_in(BLENDER_OF_THE_JOB)

    LocalBackend(storage, blender, NO_FFMPEG, video_by_blender=True).check(SPEC)
    with pytest.raises(
        CannotRunJobError, match=f"ffmpeg was not found as '{NO_FFMPEG}'"
    ):
        LocalBackend(storage, blender, NO_FFMPEG).check(SPEC)

    assert storage.list("jobs/") == []


def snapshot_that_renders_with(storage: Storage, engine: str) -> None:
    manifest = Manifest(
        snapshot_id=SNAPSHOT_ID,
        created_at="2026-11-27T18:00:00+00:00",
        blender_version=SPEC.blender_version,
        source=None,
        scene="Scene",
        engine=engine,
        frame_start=SPEC.frame_start,
        frame_end=SPEC.frame_end,
        frame_step=1,
        frame_rate=SPEC.frame_rate,
        resolution=(16, 16),
        size=5,
        sha256="ab" * 32,
        files=(PackedFile(path="scene.blend", size=5, sha256="cd" * 32),),
        findings=(),
    )
    storage.put(manifest_key(SNAPSHOT_ID), manifest.to_json().encode())


@pytest.mark.parametrize(
    ("engine", "name"),
    [("BLENDER_EEVEE", "EEVEE"), ("BLENDER_WORKBENCH", "Workbench")],
)
def test_check_refuses_a_scene_that_is_drawn_where_blender_has_nothing_to_draw_with(
    storage: Storage,
    stand_in: Callable[[str], Path],
    monkeypatch: pytest.MonkeyPatch,
    engine: str,
    name: str,
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    blender = stand_in(BLENDER_WITH_NOTHING_TO_DRAW_WITH)
    backend = LocalBackend(
        storage, blender=blender, ffmpeg=stand_in(FFMPEG_WITH_THE_ENCODER)
    )
    snapshot_that_renders_with(storage, engine)

    with pytest.raises(CannotRunJobError) as refusal:
        backend.check(SPEC)

    assert str(refusal.value) == (
        f"The snapshot renders with {name}, which draws its frames with the "
        f"graphics libraries of the system, and {blender} in the background got "
        f"none to draw with on this machine: {NO_EGL}. On Debian and Ubuntu, as "
        "root: apt-get install --yes --no-install-recommends libegl1 libgl1 libice6 "
        "libsm6 libx11-6 libxext6 libxfixes3 libxi6 libxkbcommon0 libxrender1. Or "
        "set the render engine of the scene to Cycles, which needs none of them, "
        "and save a new snapshot."
    )
    assert storage.list("jobs/") == []


def test_check_asks_nothing_about_drawing_on_another_system_than_linux(
    storage: Storage, stand_in: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    backend = LocalBackend(
        storage,
        blender=stand_in(BLENDER_WITH_NOTHING_TO_DRAW_WITH),
        ffmpeg=stand_in(FFMPEG_WITH_THE_ENCODER),
    )
    snapshot_that_renders_with(storage, "BLENDER_EEVEE")

    backend.check(SPEC)


def test_check_refuses_a_gpu_for_a_job_on_this_machine_before_it_looks_for_blender(
    storage: Storage,
) -> None:
    backend = LocalBackend(
        storage, blender="no-such-blender", ffmpeg="no-such-ffmpeg", gpu_asked_for=True
    )

    with pytest.raises(CannotRunJobError) as refusal:
        backend.check(SPEC)

    assert str(refusal.value) == (
        "A job is given a GPU where it renders on Modal, and this job would render "
        "on this machine, because its storage is a folder. Submit it without a GPU: "
        "on this machine a scene that is set to GPU compute renders on the GPU of "
        "the machine by itself. Or name a Modal Volume as the storage."
    )
    assert storage.list("jobs/") == []


def test_check_takes_a_scene_that_is_drawn_where_blender_draws_in_the_background(
    storage: Storage, stand_in: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    backend = LocalBackend(
        storage,
        blender=stand_in(BLENDER_THAT_DRAWS),
        ffmpeg=stand_in(FFMPEG_WITH_THE_ENCODER),
    )
    snapshot_that_renders_with(storage, "BLENDER_EEVEE")

    backend.check(SPEC)


def test_check_asks_nothing_about_drawing_for_a_scene_that_renders_with_cycles(
    storage: Storage, stand_in: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    backend = LocalBackend(
        storage,
        blender=stand_in(BLENDER_WITH_NOTHING_TO_DRAW_WITH),
        ffmpeg=stand_in(FFMPEG_WITH_THE_ENCODER),
    )
    snapshot_that_renders_with(storage, "CYCLES")

    backend.check(SPEC)


def test_status_reads_the_state_and_the_error_from_storage(storage: Storage) -> None:
    job_id = "3f9a1c0b77e2"
    storage.put(spec_key(job_id), SPEC.to_json().encode())
    storage.put(frame_key(job_id, 1), b"frame")
    assert job_status(storage, job_id) == JobStatus(JobState.RENDERING, 1, 2)

    storage.put(error_key(job_id), b"Blender ran out of memory")

    assert job_status(storage, job_id) == JobStatus(
        JobState.FAILED, 1, 2, "Blender ran out of memory"
    )
