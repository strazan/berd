import struct
import sys
import zlib
from collections.abc import Callable
from pathlib import Path

import pytest

from berd import blender_executable, demo, sample
from berd.backends.base import job_status
from berd.backends.job_process import (
    RESULT,
    cancel_job,
    claim,
    closed_key,
    open_job,
)
from berd.backends.local import BLENDER_VARIABLE
from berd.cli import main
from berd.core.blender_lock import pinned_version
from berd.core.job import JobSpec, JobState, JobStatus, frame_key, video_key
from berd.core.local_storage import LocalFolderStorage
from berd.core.snapshot import read_manifest
from berd.core.storage_setting import STORAGE_VARIABLE
from berd.operations import OperationError

SAMPLE = sample.manifest()
FRAMES = SAMPLE.frame_end - SAMPLE.frame_start + 1
WHAT_RENDERS = (
    "The sample scene of berd, Fold, renders on this machine: 48 frames of 640 by 800."
)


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


BLENDER_THAT_RENDERS_AND_ENCODES_AT_ONCE = f"""#!{sys.executable}
import json
import sys
from pathlib import Path

if sys.argv[1:] == ["--version"]:
    print("Blender VERSION LTS")
    sys.exit()
script = Path(sys.argv[sys.argv.index("--python") + 1]).name
arguments = sys.argv[sys.argv.index("--") + 1 :]
if script == "render_frames.py":
    _, _, output, *frames = arguments
    Path(output).mkdir()
    for frame in frames:
        image = Path(output) / f"{{frame}}.png"
        image.write_bytes(bytes.fromhex("{gray_png(16, 20).hex()}"))
        report = {{"frame": int(frame), "path": str(image), "scene_device": "CPU"}}
        print("berd-frame " + json.dumps(report), flush=True)
elif script == "encode_video.py":
    directory, pattern, first, last, _, _, video = arguments
    there = [
        frame
        for frame in range(int(first), int(last) + 1)
        if (Path(directory) / (pattern % frame)).is_file()
    ]
    Path(video).write_bytes(b"the video of the sample")
    Path(video).with_name("encoded").write_text(json.dumps({{"frames": len(there)}}))
else:
    sys.exit(f"This Blender was started for {{script}}.")
"""
BLENDER_THAT_RENDERS_NOTHING = f"""#!{sys.executable}
import sys

if sys.argv[1:] == ["--version"]:
    print("Blender VERSION LTS")
    sys.exit()
sys.exit("Blender has no room on its disk.")
"""


class Clock:
    def __init__(self) -> None:
        self.time = 0.0

    def now(self) -> float:
        return self.time


class RendersWhileItIsWaitedFor:
    """A backend whose job gets its frames as the wait goes on, on a clock of its own."""

    def __init__(self, storage: LocalFolderStorage, frames_a_pause: int) -> None:
        self.storage = storage
        self.frames_a_pause = frames_a_pause
        self.clock = Clock()
        self.job_id: str | None = None
        self.cancelled: list[str] = []
        self.rendered = 0

    def check(self, job: JobSpec) -> None:
        pass

    def submit(self, job: JobSpec) -> str:
        self.job_id = open_job(self.storage, job)
        return self.job_id

    def status(self, job_id: str) -> JobStatus:
        return job_status(self.storage, job_id)

    def cancel(self, job_id: str) -> None:
        self.cancelled.append(job_id)
        cancel_job(self.storage, job_id)

    def pause(self, seconds: float) -> None:
        self.clock.time += seconds
        if self.rendered == FRAMES:
            claim(self.storage, self.job_id, RESULT)
            self.storage.put(video_key(self.job_id), b"the video of the sample")
            self.storage.put(closed_key(self.job_id), b"")
            return
        more = min(self.frames_a_pause, FRAMES - self.rendered)
        for frame in range(self.rendered + 1, self.rendered + more + 1):
            self.storage.put(frame_key(self.job_id, frame), gray_png(16, 20))
        self.rendered += more


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "storage"
    monkeypatch.setenv(STORAGE_VARIABLE, str(folder))
    return folder


@pytest.fixture
def stand_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., Path]:
    def write(script: str, version: str = pinned_version()) -> Path:
        blender = tmp_path / "stand-in-blender"
        blender.write_text(script.replace("VERSION", version))
        blender.chmod(0o755)
        monkeypatch.setenv(BLENDER_VARIABLE, str(blender))
        return blender

    return write


@pytest.fixture
def no_tool_on_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    empty = tmp_path / "no-tools"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))


@pytest.mark.usefixtures("no_tool_on_path")
def test_demo_renders_the_sample_on_this_machine_and_names_its_video(
    folder: Path, stand_in: Callable[..., Path], capsys: pytest.CaptureFixture[str]
) -> None:
    stand_in(BLENDER_THAT_RENDERS_AND_ENCODES_AT_ONCE)

    assert main(["demo"]) == 0

    printed = capsys.readouterr()
    storage = LocalFolderStorage(folder)
    [job_id] = {kept.key.split("/")[1] for kept in storage.list("jobs/")}
    video = folder / video_key(job_id)
    assert video.read_bytes() == b"the video of the sample"
    took = printed.out.removeprefix(
        f"{video} is the video of the sample: 48 frames, 2 seconds long, rendered "
        "on this machine in "
    )
    assert took.removesuffix(" seconds.\n").removesuffix(" second.\n").isdecimal()
    told = printed.err.splitlines()
    assert told[:2] == [WHAT_RENDERS, f"Job {job_id} renders. Ctrl-C stops it."]
    assert job_status(storage, job_id).state is JobState.DONE
    assert read_manifest(storage, SAMPLE.snapshot_id) == SAMPLE


def test_demo_says_how_far_the_job_is_every_five_seconds_while_frames_come(
    tmp_path: Path,
) -> None:
    storage = LocalFolderStorage(tmp_path / "storage")
    backend = RendersWhileItIsWaitedFor(storage, frames_a_pause=2)
    told: list[str] = []

    last = demo.render_the_sample(
        storage, backend, told.append, pause=backend.pause, now=backend.clock.now
    )

    job_id = backend.job_id
    assert told == [
        WHAT_RENDERS,
        f"Job {job_id} renders. Ctrl-C stops it.",
        "20 of 48 frames",
        "40 of 48 frames",
    ]
    assert last == (
        f"{storage.root / video_key(job_id)} is the video of the sample: 48 frames, "
        "2 seconds long, rendered on this machine in 12 seconds."
    )
    assert backend.cancelled == []


def test_demo_says_nothing_while_no_new_frame_has_come_and_then_the_new_count(
    tmp_path: Path,
) -> None:
    storage = LocalFolderStorage(tmp_path / "storage")
    backend = RendersWhileItIsWaitedFor(storage, frames_a_pause=0)
    told: list[str] = []
    pauses = []

    def pause(seconds: float) -> None:
        pauses.append(seconds)
        backend.frames_a_pause = FRAMES if len(pauses) == 40 else 0
        backend.pause(seconds)

    demo.render_the_sample(
        storage, backend, told.append, pause=pause, now=backend.clock.now
    )

    assert told == [
        WHAT_RENDERS,
        f"Job {backend.job_id} renders. Ctrl-C stops it.",
        "48 of 48 frames",
    ]
    assert set(pauses) == {demo.POLL_SECONDS}
    assert len(pauses) == 41


def test_ctrl_c_while_the_sample_renders_stops_the_job_and_then_the_command(
    tmp_path: Path,
) -> None:
    storage = LocalFolderStorage(tmp_path / "storage")
    backend = RendersWhileItIsWaitedFor(storage, frames_a_pause=2)
    told: list[str] = []

    def pause(seconds: float) -> None:
        backend.pause(seconds)
        if backend.rendered == 6:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        demo.render_the_sample(
            storage, backend, told.append, pause=pause, now=backend.clock.now
        )

    job_id = backend.job_id
    assert backend.cancelled == [job_id]
    assert told[-1] == f"Job {job_id} is stopped."
    assert job_status(storage, job_id) == JobStatus(JobState.CANCELLED, 6, 48)


def test_job_that_cannot_be_stopped_after_ctrl_c_is_named_with_the_command_that_stops_it(
    tmp_path: Path,
) -> None:
    storage = LocalFolderStorage(tmp_path / "storage")
    backend = RendersWhileItIsWaitedFor(storage, frames_a_pause=2)
    told: list[str] = []

    def interrupted(seconds: float) -> None:
        raise KeyboardInterrupt

    def no_cancel(job_id: str) -> None:
        raise OSError("The storage is not there.")

    backend.cancel = no_cancel
    with pytest.raises(KeyboardInterrupt):
        demo.render_the_sample(
            storage, backend, told.append, pause=interrupted, now=backend.clock.now
        )

    job_id = backend.job_id
    assert told[-1] == (
        f"Job {job_id} was not stopped: The storage is not there. Stop it with "
        f"`berd cancel {job_id}`."
    )


def test_sample_that_does_not_render_ends_the_demo_with_what_the_job_said(
    folder: Path, stand_in: Callable[..., Path], capsys: pytest.CaptureFixture[str]
) -> None:
    stand_in(BLENDER_THAT_RENDERS_NOTHING)

    assert main(["demo"]) == 1

    printed = capsys.readouterr()
    [job_id] = {
        kept.key.split("/")[1] for kept in LocalFolderStorage(folder).list("jobs/")
    }
    assert printed.out == ""
    error = printed.err.splitlines()[2:]
    assert error[0] == (
        f"berd demo: The sample did not render into a video: job {job_id} failed "
        "after 0 of 48 frames. Rendering frames 1 to 8 failed, attempt 3 of 3: "
        "Blender exited with status 1:"
    )
    assert error[-1] == "Blender has no room on its disk."


def test_demo_with_a_named_blender_of_another_version_is_refused_and_starts_no_job(
    folder: Path, stand_in: Callable[..., Path], capsys: pytest.CaptureFixture[str]
) -> None:
    blender = stand_in(BLENDER_THAT_RENDERS_NOTHING, version="4.2.1")

    assert main(["demo"]) == 1

    printed = capsys.readouterr()
    assert printed.out == ""
    assert printed.err.splitlines() == [
        WHAT_RENDERS,
        f"berd demo: {blender} is Blender 4.2.1, and the snapshot was saved with "
        f"Blender {SAMPLE.blender_version}. A snapshot renders with the version "
        f"that saved it. Set {BLENDER_VARIABLE} to a Blender {SAMPLE.blender_version}.",
    ]
    assert LocalFolderStorage(folder).list("jobs/") == []


def test_job_that_ends_without_a_video_is_an_error_of_the_demo(tmp_path: Path) -> None:
    storage = LocalFolderStorage(tmp_path / "storage")
    backend = RendersWhileItIsWaitedFor(storage, frames_a_pause=2)

    def cancelled_elsewhere(seconds: float) -> None:
        backend.pause(seconds)
        cancel_job(storage, backend.job_id)

    with pytest.raises(OperationError) as failure:
        demo.render_the_sample(
            storage,
            backend,
            lambda line: None,
            pause=cancelled_elsewhere,
            now=backend.clock.now,
        )

    assert str(failure.value) == (
        f"The sample did not render into a video: job {backend.job_id} was "
        "cancelled after 2 of 48 frames."
    )


def test_blender_that_is_named_or_installed_renders_the_sample_and_nothing_is_fetched(
    installed_stand_in: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    data_home, installed = installed_stand_in
    monkeypatch.setattr(demo, "install", pytest.fail)
    monkeypatch.setenv(blender_executable.DATA_HOME_VARIABLE, str(data_home))
    told: list[str] = []

    monkeypatch.delenv(BLENDER_VARIABLE, raising=False)
    assert demo.blender_for_the_sample(told.append) == installed
    monkeypatch.setenv(BLENDER_VARIABLE, "/opt/blender/blender")
    assert demo.blender_for_the_sample(told.append) == "/opt/blender/blender"

    assert told == []


def test_machine_without_the_pinned_blender_fetches_it_first_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    build = blender_executable.pinned_build()
    fetched = tmp_path / "fetched" / "blender"
    done: list[tuple[object, ...]] = []

    def install(build: object, root: Path) -> blender_executable.Installed:
        done.append(("install", build, root))
        return blender_executable.Installed(fetched, source="https://a.mirror/")

    def check_it_starts(blender: Path, version: str) -> None:
        done.append(("check", blender, version))

    monkeypatch.delenv(BLENDER_VARIABLE, raising=False)
    monkeypatch.setenv(blender_executable.DATA_HOME_VARIABLE, str(tmp_path / "data"))
    monkeypatch.setattr(demo, "install", install)
    monkeypatch.setattr(demo, "check_it_starts", check_it_starts)
    told: list[str] = []

    assert demo.blender_for_the_sample(told.append) == fetched

    megabytes = build.size // blender_executable.MEGABYTE
    assert told == [
        f"This machine has no Blender {build.version} yet. It is fetched once, "
        f"{megabytes} MB."
    ]
    assert done == [
        ("install", build, tmp_path / "data" / "berd" / "blender"),
        ("check", fetched, build.version),
    ]


def test_blender_that_cannot_be_fetched_ends_the_demo_with_the_reason(
    folder: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def install(build: object, root: Path) -> None:
        raise blender_executable.InstallError("No source delivered the archive.")

    monkeypatch.delenv(BLENDER_VARIABLE, raising=False)
    monkeypatch.setenv(blender_executable.DATA_HOME_VARIABLE, str(folder / "data"))
    monkeypatch.setattr(demo, "install", install)

    assert main(["demo"]) == 1

    printed = capsys.readouterr()
    assert printed.out == ""
    assert printed.err.splitlines()[-1] == "berd demo: No source delivered the archive."
    assert not (folder / "jobs").exists()
