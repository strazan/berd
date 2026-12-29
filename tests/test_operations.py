import ast
import io
import json
import os
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from fractions import Fraction
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import pytest
from PIL import Image

from berd import operations
from berd.backends import local
from berd.backends.base import CannotRunJobError
from berd.backends.job_process import RESULT, claim, closed_key, open_key
from berd.backends.local import LocalBackend
from berd.blender_executable import BLENDER_VARIABLE, DATA_HOME_VARIABLE
from berd.core.job import (
    NO_GPU,
    Chunk,
    Device,
    Estimate,
    JobError,
    JobSpec,
    JobState,
    JobStatus,
    called_key,
    cancel_key,
    device_record,
    device_record_key,
    error_key,
    estimate_key,
    frame_key,
    spec_key,
    started_key,
    video_key,
    video_seconds,
)
from berd.core.live_blender import PORT_VARIABLE, LiveBlender
from berd.core.local_storage import LocalFolderStorage
from berd.core.snapshot import (
    Manifest,
    PackedFile,
    manifest_key,
    read_manifest,
    scene_key,
)
from berd.core.storage import Storage, StoredObject
from berd.operations import MAX_WAIT_SECONDS, OperationError
from berd.worker.stitch import MAX_FRAME_RATE_DENOMINATOR
from berd.workstation import WORKSTATION_VARIABLE

JOB_ID = "5c07d2e9a1b4"
MANIFEST = Manifest(
    snapshot_id="3f9a1c0b77e2",
    created_at="2026-11-25T23:10:00+00:00",
    blender_version="5.2.5",
    source=None,
    scene="Scene",
    engine="CYCLES",
    frame_start=3,
    frame_end=10,
    frame_step=1,
    frame_rate=24 / 1.001,
    resolution=(16, 16),
    size=5,
    sha256="ab" * 32,
    files=(PackedFile(path="scene.blend", size=5, sha256="cd" * 32),),
    findings=(),
)
SPEC = JobSpec(
    snapshot_id=MANIFEST.snapshot_id,
    blender_version=MANIFEST.blender_version,
    frame_start=3,
    frame_end=10,
    frame_rate=24 / 1.001,
    chunk_size=None,
)
WAIT_SECONDS = 120
AT_ONCE_SECONDS = 0.5
TIMES = ("seconds_running", "seconds_left")
FRAME_SECONDS = 1.2
LATER_SECONDS = 0.3
SOON_SECONDS = 1.5
RECORD_VARIABLE = "STAND_IN_RECORD"
BLENDER_THAT_NEVER_FINISHES = f"""#!{sys.executable}
import os
import sys
import time
from pathlib import Path

if sys.argv[1:] == ["--version"]:
    print("Blender VERSION LTS")
    print("\\tbuild date: 2026-11-24")
    sys.exit()
Path(os.environ["{RECORD_VARIABLE}"]).write_text(str(os.getpid()))
time.sleep(60)
"""
FFMPEG_WITH_ENCODERS = f"""#!{sys.executable}
import sys

if sys.argv[1:] == ["-hide_banner", "-encoders"]:
    print("Encoders:")
    print(" V....D ENCODER              H.264 / AVC / MPEG-4 AVC")
    print(" A....D aac                  AAC (Advanced Audio Coding)")
    sys.exit()
sys.exit("This ffmpeg must not encode.")
"""
SAYS_NOTHING = f"#!{sys.executable}\n"
NEVER_ANSWERS = f"#!{sys.executable}\nimport time\n\ntime.sleep(60)\n"
NOT_A_PROGRAM = "Blender 5.2.5\n"


class RecordingBackend:
    def __init__(self, refusal: Exception | None = None) -> None:
        self.refusal = refusal
        self.asked: list[tuple[str, JobSpec | str]] = []
        self.state = JobState.RENDERING

    def check(self, job: JobSpec) -> None:
        self.asked.append(("check", job))
        if self.refusal is not None:
            raise self.refusal

    def submit(self, job: JobSpec) -> str:
        self.asked.append(("submit", job))
        return JOB_ID

    def status(self, job_id: str) -> JobStatus:
        self.asked.append(("status", job_id))
        return JobStatus(self.state, 2, 8)

    def cancel(self, job_id: str) -> None:
        self.asked.append(("cancel", job_id))
        self.state = JobState.CANCELLED


class RecordsLinks(LocalFolderStorage):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.asked: list[tuple[str, timedelta]] = []

    def link(self, key: str, expires_in: timedelta) -> str:
        self.asked.append((key, expires_in))
        return super().link(key, expires_in)


class KeepsNoTimes(LocalFolderStorage):
    def __init__(self, root: Path, of: str = "") -> None:
        super().__init__(root)
        self.of = of

    def list(self, prefix: str = "") -> list[StoredObject]:
        return [
            StoredObject(stored.key, stored.size) if self.of in stored.key else stored
            for stored in super().list(prefix)
        ]


def wait_until(condition: Callable[[], bool], what: str) -> None:
    deadline = time.monotonic() + WAIT_SECONDS
    while not condition():
        if time.monotonic() > deadline:
            pytest.fail(f"Gave up waiting until {what}")
        time.sleep(0.02)


def timed[T](work: Callable[[], T]) -> tuple[T, float]:
    started = time.monotonic()
    result = work()
    return result, time.monotonic() - started


@contextmanager
def later(work: Callable[..., object], *arguments: object) -> Iterator[None]:
    timer = threading.Timer(LATER_SECONDS, work, arguments)
    timer.start()
    try:
        yield
    finally:
        timer.join()


def is_running(process_id: int) -> bool:
    try:
        os.kill(process_id, 0)
    except ProcessLookupError:
        return False
    return True


def keys(storage: Storage) -> set[str]:
    return {stored.key for stored in storage.list("jobs/")}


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


def write_at(tmp_path: Path, key: str, time: datetime) -> None:
    os.utime(tmp_path / "storage" / key, (time.timestamp(), time.timestamp()))


def png(
    size: tuple[int, int] = (16, 16),
    color: int | tuple[int, ...] = (128, 128, 128),
    mode: str = "RGB",
) -> bytes:
    data = io.BytesIO()
    Image.new(mode, size, color).save(data, format="PNG")
    return data.getvalue()


def decoded(jpeg: bytes) -> Image.Image:
    image = Image.open(io.BytesIO(jpeg))
    assert image.format == "JPEG"
    return image


def store_snapshot(storage: Storage, **changes: object) -> Manifest:
    manifest = replace(MANIFEST, **changes)
    storage.put(scene_key(manifest.snapshot_id), b"scene")
    storage.put(manifest_key(manifest.snapshot_id), manifest.to_json().encode())
    return manifest


def store_job(storage: Storage, frames: range | tuple[int, ...] = ()) -> None:
    storage.put(spec_key(JOB_ID), SPEC.to_json().encode())
    for frame in frames:
        storage.put(frame_key(JOB_ID, frame), png())


@pytest.fixture
def storage(tmp_path: Path) -> Iterator[Storage]:
    storage = LocalFolderStorage(tmp_path / "storage")
    yield storage
    for job_id in {key.split("/")[1] for key in keys(storage)}:
        if open_key(job_id) in keys(storage):
            LocalBackend(storage).cancel(job_id)
            wait_until(
                lambda job_id=job_id: closed_key(job_id) in keys(storage),
                "the job has ended",
            )


@pytest.fixture
def tool(tmp_path: Path) -> Callable[[str], Path]:
    def write(script: str) -> Path:
        path = tmp_path / f"tool-{len(list(tmp_path.glob('tool-*')))}"
        path.write_text(script)
        path.chmod(0o755)
        return path

    return write


@pytest.fixture
def stand_in_blender(tool: Callable[[str], Path]) -> Path:
    return tool(BLENDER_THAT_NEVER_FINISHES.replace("VERSION", "5.2.5"))


@pytest.fixture
def stand_in_ffmpeg(tool: Callable[[str], Path]) -> Path:
    return tool(FFMPEG_WITH_ENCODERS.replace("ENCODER", "libx264"))


@pytest.fixture
def record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "record"
    monkeypatch.setenv(RECORD_VARIABLE, str(path))
    return path


@pytest.fixture
def backend(
    storage: Storage, stand_in_blender: Path, stand_in_ffmpeg: Path, record: Path
) -> LocalBackend:
    return LocalBackend(storage, blender=stand_in_blender, ffmpeg=stand_in_ffmpeg)


def test_snapshot_returns_the_manifest_without_its_list_of_files(
    storage: Storage,
    live_blender: LiveBlender,
    startup_scene_size: tuple[int, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(PORT_VARIABLE, str(live_blender.port))

    saved = operations.snapshot(storage)

    manifest = read_manifest(storage, saved["snapshot_id"])
    assert json.loads(json.dumps(saved)) == {
        "snapshot_id": manifest.snapshot_id,
        "created_at": manifest.created_at,
        "blender_version": manifest.blender_version,
        "source": None,
        "scene": "Scene",
        "engine": manifest.engine,
        "frame_start": 1,
        "frame_end": 250,
        "frame_step": 1,
        "frame_rate": 24,
        "resolution": list(startup_scene_size),
        "size": manifest.size,
        "sha256": manifest.sha256,
        "findings": [],
    }


def test_snapshot_with_a_port_that_is_no_port_says_which_variable_is_wrong(
    storage: Storage, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(PORT_VARIABLE, "blender")

    with pytest.raises(OperationError, match=PORT_VARIABLE):
        operations.snapshot(storage)


def refuse_to_pick_a_blender() -> None:
    pytest.fail("A snapshot of a scene file asked for a Blender that is open.")


def test_snapshot_of_a_scene_file_asks_no_blender_that_is_open_and_no_workstation(
    storage: Storage,
    scene_file: Path,
    blender: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(BLENDER_VARIABLE, str(blender))
    monkeypatch.setenv(PORT_VARIABLE, "blender")
    monkeypatch.setenv(WORKSTATION_VARIABLE, "bert")
    monkeypatch.setattr(operations, "chosen_blender", refuse_to_pick_a_blender)

    saved = operations.snapshot(storage, scene=scene_file)

    manifest = read_manifest(storage, saved["snapshot_id"])
    assert saved == operations.summary(manifest)
    assert (saved["source"], saved["engine"], saved["findings"]) == (
        str(scene_file),
        "CYCLES",
        (),
    )
    assert (saved["frame_start"], saved["frame_end"]) == (1, 250)


def test_snapshot_of_a_scene_file_below_the_home_folder_finds_it_by_the_tilde(
    storage: Storage,
    scene_file: Path,
    blender: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(BLENDER_VARIABLE, str(blender))
    monkeypatch.setenv("HOME", str(scene_file.parent))

    saved = operations.snapshot(storage, scene=Path("~", scene_file.name))

    assert saved["source"] == str(scene_file)


@pytest.mark.parametrize(
    ("named", "found_as"),
    [(None, "blender"), ("/no/such/blender", "/no/such/blender")],
    ids=["no-blender-on-the-machine", "the-variable-names-no-blender"],
)
def test_snapshot_of_a_scene_file_without_a_blender_to_open_it_says_how_to_get_one(
    storage: Storage,
    scene_file: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    named: str | None,
    found_as: str,
) -> None:
    monkeypatch.delenv(BLENDER_VARIABLE, raising=False)
    if named:
        monkeypatch.setenv(BLENDER_VARIABLE, named)
    monkeypatch.setenv(DATA_HOME_VARIABLE, str(tmp_path / "data-home"))
    monkeypatch.setenv("PATH", str(tmp_path))

    with pytest.raises(OperationError) as refused:
        operations.snapshot(storage, scene=scene_file)

    assert str(refused.value) == (
        f"Blender was not found as '{found_as}', and a snapshot of a scene file is "
        "made by a Blender on this machine. Run `berd blender install`, which "
        "installs the Blender berd is pinned to, or set BERD_BLENDER to a Blender "
        "executable."
    )
    assert list(storage.list()) == []


def test_submit_starts_a_job_with_the_frames_and_the_frame_rate_of_the_snapshot(
    storage: Storage, backend: LocalBackend, record: Path
) -> None:
    store_snapshot(storage)

    submitted = operations.submit(storage, backend, MANIFEST.snapshot_id)

    job_id = submitted["job_id"]
    assert submitted == {
        "job_id": job_id,
        "snapshot_id": MANIFEST.snapshot_id,
        "frame_start": 3,
        "frame_end": 10,
        "frame_rate": 24 / 1.001,
        "resolution": [16, 16],
        "samples": None,
        "max_workers": 1,
        "max_cost": None,
        "gpu": None,
    }
    spec = JobSpec.from_json(storage.get(spec_key(job_id)))
    assert spec == SPEC
    assert Fraction(spec.frame_rate).limit_denominator(
        MAX_FRAME_RATE_DENOMINATOR
    ) == Fraction(24000, 1001)
    wait_until(record.exists, "the render has started")
    assert progress(operations.status(storage, job_id)) == {
        "job_id": job_id,
        "state": "rendering",
        "frames_done": 0,
        "frames_total": 8,
        "last_error": None,
    }


@pytest.mark.parametrize(
    ("frames", "first", "last"),
    [("5", 5, 5), ("4-9", 4, 9), ("3-10", 3, 10), ("3", 3, 3), ("10", 10, 10)],
)
def test_submit_starts_a_job_of_the_frames_it_is_asked_for(
    storage: Storage, backend: LocalBackend, frames: str, first: int, last: int
) -> None:
    store_snapshot(storage)

    submitted = operations.submit(storage, backend, MANIFEST.snapshot_id, frames)

    spec = JobSpec.from_json(storage.get(spec_key(submitted["job_id"])))
    assert (submitted["frame_start"], submitted["frame_end"]) == (first, last)
    assert spec == replace(SPEC, frame_start=first, frame_end=last)
    assert list(spec.frames) == list(range(first, last + 1))


@pytest.mark.parametrize("frames", [None, ""])
def test_submit_that_asks_for_no_frames_renders_every_frame_of_the_scene(
    storage: Storage, backend: LocalBackend, frames: str | None
) -> None:
    store_snapshot(storage)

    submitted = operations.submit(storage, backend, MANIFEST.snapshot_id, frames)

    assert JobSpec.from_json(storage.get(spec_key(submitted["job_id"]))) == SPEC


@pytest.mark.parametrize(
    ("frames", "named"),
    [
        ("2", "frame 2 is"),
        ("11", "frame 11 is"),
        ("2-5", "2 to 5 are"),
        ("9-11", "9 to 11 are"),
        ("0-1048574", "0 to 1048574 are"),
    ],
)
def test_submit_refuses_frames_that_are_not_among_those_of_the_scene_and_starts_nothing(
    storage: Storage, backend: LocalBackend, frames: str, named: str
) -> None:
    store_snapshot(storage)

    with pytest.raises(OperationError) as refused:
        operations.submit(storage, backend, MANIFEST.snapshot_id, frames)

    assert str(refused.value) == (
        f"Snapshot {MANIFEST.snapshot_id} has the frames 3 to 10, and {named} not "
        "among them. Ask for frames from 3 to 10, or name none, which renders "
        "them all."
    )
    assert storage.list("jobs/") == []


@pytest.mark.parametrize(
    ("resolution", "width", "height"),
    [
        ("50%", 960, 540),
        ("100%", 1920, 1080),
        ("200%", 3840, 2160),
        ("33%", 633, 356),
        ("1%", 19, 10),
        ("1280x720", 1280, 720),
        ("720x1280", 720, 1280),
        ("4x4", 4, 4),
    ],
)
def test_submit_starts_a_job_at_the_resolution_it_is_asked_for(
    storage: Storage,
    backend: LocalBackend,
    resolution: str,
    width: int,
    height: int,
) -> None:
    store_snapshot(storage, resolution=(1920, 1080))

    submitted = operations.submit(
        storage, backend, MANIFEST.snapshot_id, None, resolution
    )

    spec = JobSpec.from_json(storage.get(spec_key(submitted["job_id"])))
    assert spec == replace(SPEC, width=width, height=height)
    assert spec.resolution == (width, height)
    assert submitted["resolution"] == [width, height]


@pytest.mark.parametrize("resolution", [None, ""])
def test_submit_that_asks_for_no_resolution_renders_at_the_one_of_the_scene(
    storage: Storage, backend: LocalBackend, resolution: str | None
) -> None:
    store_snapshot(storage, resolution=(1920, 1080))

    submitted = operations.submit(
        storage, backend, MANIFEST.snapshot_id, None, resolution
    )

    spec = JobSpec.from_json(storage.get(spec_key(submitted["job_id"])))
    assert spec == SPEC
    assert (spec.width, spec.height, spec.resolution) == (None, None, None)
    assert submitted["resolution"] == [1920, 1080]


def test_submit_takes_frames_and_a_resolution_together(
    storage: Storage, backend: LocalBackend
) -> None:
    store_snapshot(storage, resolution=(1920, 1080))

    submitted = operations.submit(storage, backend, MANIFEST.snapshot_id, "4-5", "50%")

    spec = JobSpec.from_json(storage.get(spec_key(submitted["job_id"])))
    assert spec == replace(SPEC, frame_start=4, frame_end=5, width=960, height=540)


@pytest.mark.parametrize(
    ("resolution", "of_the_scene", "comes_to"),
    [
        ("1%", (320, 180), "3 by 1"),
        ("24%", (16, 16), "3 by 3"),
        ("9999%", (1920, 1080), "191980 by 107989"),
        ("3500%", (1920, 16), "67200 by 560"),
    ],
)
def test_submit_refuses_a_share_that_gives_no_frame_blender_renders_and_starts_nothing(
    storage: Storage,
    backend: LocalBackend,
    resolution: str,
    of_the_scene: tuple[int, int],
    comes_to: str,
) -> None:
    store_snapshot(storage, resolution=of_the_scene)

    with pytest.raises(OperationError) as refused:
        operations.submit(storage, backend, MANIFEST.snapshot_id, None, resolution)

    assert str(refused.value) == (
        f"{resolution} of the {of_the_scene[0]} by {of_the_scene[1]} of snapshot "
        f"{MANIFEST.snapshot_id} is {comes_to}, and a frame is 4 to 65536 pixels "
        "wide and high. Ask for another share, or for a width and a height, as "
        "1280x720."
    )
    assert storage.list("jobs/") == []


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
        (
            "../snapshots",
            "A resolution is a share of the scene's, as 50%, or a width and a height "
            "in pixels, as 1280x720, got '../snapshots'.",
        ),
        ("0%", "0% of a frame is no frame. Ask for 1% or more."),
        (
            "3x3",
            "A frame is 4 to 65536 pixels wide and high, and 3 by 3 is not.",
        ),
        (
            "99999x720",
            "A frame is 4 to 65536 pixels wide and high, and 99999 by 720 is not.",
        ),
    ],
)
def test_submit_refuses_a_resolution_that_is_none_and_starts_nothing(
    storage: Storage, backend: LocalBackend, resolution: str, refusal: str
) -> None:
    store_snapshot(storage)

    with pytest.raises(OperationError) as refused:
        operations.submit(storage, backend, MANIFEST.snapshot_id, None, resolution)

    assert str(refused.value) == refusal
    assert storage.list("jobs/") == []


@pytest.mark.parametrize("engine", ["CYCLES", "BLENDER_EEVEE"])
@pytest.mark.parametrize("samples", [1, 250, 16_777_216])
def test_submit_starts_a_job_with_the_samples_it_is_asked_for(
    storage: Storage, engine: str, samples: int
) -> None:
    store_snapshot(storage, engine=engine)
    backend = RecordingBackend()
    with_samples = replace(SPEC, samples=samples)
    storage.put(spec_key(JOB_ID), with_samples.to_json().encode())

    submitted = operations.submit(
        storage, backend, MANIFEST.snapshot_id, None, None, samples
    )

    assert backend.asked == [("check", with_samples), ("submit", with_samples)]
    assert submitted["samples"] == samples


@pytest.mark.parametrize("samples", [None, 0])
@pytest.mark.parametrize("engine", ["CYCLES", "BLENDER_EEVEE", "BLENDER_WORKBENCH"])
def test_submit_that_asks_for_no_samples_renders_with_those_of_the_scene(
    storage: Storage, engine: str, samples: int | None
) -> None:
    store_snapshot(storage, engine=engine)
    backend = RecordingBackend()
    storage.put(spec_key(JOB_ID), SPEC.to_json().encode())

    submitted = operations.submit(
        storage, backend, MANIFEST.snapshot_id, None, None, samples
    )

    assert backend.asked == [("check", SPEC), ("submit", SPEC)]
    assert SPEC.samples is None
    assert submitted["samples"] is None


def test_submit_takes_frames_a_resolution_and_samples_together(
    storage: Storage, backend: LocalBackend
) -> None:
    store_snapshot(storage, resolution=(1920, 1080))

    submitted = operations.submit(
        storage, backend, MANIFEST.snapshot_id, "4-5", "50%", 64
    )

    spec = JobSpec.from_json(storage.get(spec_key(submitted["job_id"])))
    assert spec == replace(
        SPEC, frame_start=4, frame_end=5, width=960, height=540, samples=64
    )
    assert submitted["samples"] == 64


@pytest.mark.parametrize(
    ("engine", "named", "why"),
    [
        ("BLENDER_WORKBENCH", "Workbench", "Workbench has no such number"),
        ("LUXCORE", "LUXCORE", "berd knows the samples of no other engine"),
    ],
)
def test_submit_refuses_samples_for_a_snapshot_whose_engine_takes_none_and_asks_no_backend(
    storage: Storage, engine: str, named: str, why: str
) -> None:
    store_snapshot(storage, engine=engine)
    backend = RecordingBackend()

    with pytest.raises(OperationError) as refused:
        operations.submit(storage, backend, MANIFEST.snapshot_id, None, None, 250)

    assert str(refused.value) == (
        f"Snapshot {MANIFEST.snapshot_id} renders with {named}, and a job is given "
        f"a number of samples for Cycles and EEVEE only: {why}. Submit the snapshot "
        "without samples."
    )
    assert backend.asked == []
    assert storage.list("jobs/") == []


@pytest.mark.parametrize("samples", [-1, 16_777_217, 2.5, "250", [250], True])
def test_submit_refuses_samples_that_are_no_number_of_samples_and_asks_no_backend(
    storage: Storage, samples: object
) -> None:
    store_snapshot(storage)
    backend = RecordingBackend()

    with pytest.raises(OperationError) as refused:
        operations.submit(storage, backend, MANIFEST.snapshot_id, None, None, samples)

    assert str(refused.value) == (
        f"A job renders with 1 to 16777216 samples, not with {samples!r}."
    )
    assert backend.asked == []
    assert storage.list("jobs/") == []


@pytest.mark.parametrize("frames", ["five", "5-", "5 6", "5;6", "../jobs", "9-4"])
def test_submit_refuses_frames_that_are_no_numbers_and_starts_nothing(
    storage: Storage, backend: LocalBackend, frames: str
) -> None:
    store_snapshot(storage)

    with pytest.raises(OperationError) as refused:
        operations.submit(storage, backend, MANIFEST.snapshot_id, frames)

    assert str(refused.value).endswith(".")
    assert ("as 37" in str(refused.value)) or ("as 4-9" in str(refused.value))
    assert storage.list("jobs/") == []


@pytest.mark.parametrize("snapshot_id", ["3f9a1c0b77e2", "no snapshot", "../jobs"])
def test_submit_of_a_snapshot_that_is_not_in_storage_starts_nothing(
    storage: Storage, backend: LocalBackend, snapshot_id: str
) -> None:
    store_snapshot(storage, snapshot_id="another")

    with pytest.raises(OperationError, match=f"no snapshot {snapshot_id}"):
        operations.submit(storage, backend, snapshot_id)

    assert storage.list("jobs/") == []


def test_snapshot_without_a_manifest_is_not_complete_and_is_not_submitted(
    storage: Storage, backend: LocalBackend
) -> None:
    storage.put(scene_key(MANIFEST.snapshot_id), b"scene")

    with pytest.raises(OperationError, match="no snapshot"):
        operations.submit(storage, backend, MANIFEST.snapshot_id)

    assert storage.list("jobs/") == []


def test_snapshot_of_a_scene_that_skips_frames_is_refused(
    storage: Storage, backend: LocalBackend
) -> None:
    store_snapshot(storage, frame_step=2)

    with pytest.raises(OperationError, match="frame step of 2"):
        operations.submit(storage, backend, MANIFEST.snapshot_id)

    assert storage.list("jobs/") == []


@pytest.mark.parametrize(
    ("blender_script", "ffmpeg_script", "message"),
    [
        (None, FFMPEG_WITH_ENCODERS, "Blender was not found as '.*/missing'"),
        (SAYS_NOTHING, FFMPEG_WITH_ENCODERS, "did not report a Blender version"),
        (NOT_A_PROGRAM, FFMPEG_WITH_ENCODERS, "did not report a Blender version"),
        (
            BLENDER_THAT_NEVER_FINISHES.replace("VERSION", "4.2.1"),
            FFMPEG_WITH_ENCODERS,
            r"is Blender 4\.2\.1, and the snapshot was saved with Blender 5\.2\.5",
        ),
        (BLENDER_THAT_NEVER_FINISHES, None, "ffmpeg was not found as '.*/missing'"),
        (
            BLENDER_THAT_NEVER_FINISHES,
            FFMPEG_WITH_ENCODERS.replace("ENCODER", "libx265"),
            "does not list the encoder libx264",
        ),
        (BLENDER_THAT_NEVER_FINISHES, SAYS_NOTHING, "does not list the encoder"),
    ],
    ids=[
        "no-blender",
        "not-a-blender",
        "blender-that-cannot-run",
        "another-blender-version",
        "no-ffmpeg",
        "ffmpeg-without-the-encoder",
        "not-an-ffmpeg",
    ],
)
def test_submit_without_the_tools_the_job_needs_says_so_and_starts_nothing(
    storage: Storage,
    tool: Callable[[str], Path],
    tmp_path: Path,
    record: Path,
    blender_script: str | None,
    ffmpeg_script: str | None,
    message: str,
) -> None:
    store_snapshot(storage)
    tools = [
        tmp_path / "missing"
        if script is None
        else tool(script.replace("VERSION", "5.2.5").replace("ENCODER", "libx264"))
        for script in (blender_script, ffmpeg_script)
    ]
    backend = LocalBackend(storage, blender=tools[0], ffmpeg=tools[1])

    with pytest.raises(OperationError, match=message):
        operations.submit(storage, backend, MANIFEST.snapshot_id)

    assert storage.list("jobs/") == []
    assert not record.exists()


def test_blender_that_does_not_answer_is_not_waited_for(
    storage: Storage,
    tool: Callable[[str], Path],
    stand_in_ffmpeg: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(local, "TOOL_SECONDS", 0.2)
    store_snapshot(storage)
    backend = LocalBackend(storage, blender=tool(NEVER_ANSWERS), ffmpeg=stand_in_ffmpeg)

    with pytest.raises(OperationError, match="did not report a Blender version"):
        operations.submit(storage, backend, MANIFEST.snapshot_id)

    assert storage.list("jobs/") == []


def test_submit_has_the_backend_check_the_job_and_then_submit_it(
    storage: Storage,
) -> None:
    store_snapshot(storage)
    backend = RecordingBackend()
    limited = replace(SPEC, max_workers=4, max_cost=2.5)
    storage.put(spec_key(JOB_ID), limited.to_json().encode())

    submitted = operations.submit(storage, backend, MANIFEST.snapshot_id)

    assert submitted["job_id"] == JOB_ID
    assert backend.asked == [("check", SPEC), ("submit", SPEC)]
    assert (submitted["max_workers"], submitted["max_cost"]) == (4, 2.5)


def test_job_the_backend_cannot_run_is_not_submitted_and_its_reason_is_the_error(
    storage: Storage,
) -> None:
    store_snapshot(storage)
    backend = RecordingBackend(
        refusal=CannotRunJobError("No worker has Blender 5.2.5. Deploy it.")
    )

    with pytest.raises(OperationError) as refused:
        operations.submit(storage, backend, MANIFEST.snapshot_id)

    assert str(refused.value) == "No worker has Blender 5.2.5. Deploy it."
    assert backend.asked == [("check", SPEC)]


def test_check_that_breaks_is_not_reported_as_a_job_the_backend_cannot_run(
    storage: Storage,
) -> None:
    store_snapshot(storage)
    backend = RecordingBackend(refusal=RuntimeError("The network is down."))

    with pytest.raises(RuntimeError, match="The network is down"):
        operations.submit(storage, backend, MANIFEST.snapshot_id)

    assert backend.asked == [("check", SPEC)]


@pytest.mark.parametrize(
    "changes",
    [{"snapshot_id": "another"}, {"frame_step": 2}],
    ids=["no-snapshot", "frame-step"],
)
def test_backend_is_not_asked_about_a_snapshot_that_cannot_be_a_job(
    storage: Storage, changes: dict[str, Any]
) -> None:
    store_snapshot(storage, **changes)
    backend = RecordingBackend()

    with pytest.raises(OperationError):
        operations.submit(storage, backend, MANIFEST.snapshot_id)

    assert backend.asked == []


def test_cancel_asks_the_backend_and_returns_the_status_it_gives() -> None:
    backend = RecordingBackend()

    cancelled = operations.cancel(backend, JOB_ID)

    assert cancelled == {
        "job_id": JOB_ID,
        "state": "cancelled",
        "frames_done": 2,
        "frames_total": 8,
        "last_error": None,
        "seconds_running": None,
        "seconds_left": None,
        "rendered_on": [],
        "estimated_seconds": None,
        "estimated_cost": None,
        "estimated_from": None,
        "gpu": None,
        "max_cost": None,
        "counted_cost": None,
        "counted_at": None,
        "counted_final": None,
        "waiting_for_a_worker": None,
        "workers": None,
    }
    assert backend.asked == [("cancel", JOB_ID), ("status", JOB_ID)]


def test_operations_name_no_backend_but_the_interface_of_one() -> None:
    module = ast.parse(Path(operations.__file__).read_text())
    imported = {
        node.module
        for node in ast.walk(module)
        if isinstance(node, ast.ImportFrom) and node.module
    } | {
        alias.name
        for node in ast.walk(module)
        if isinstance(node, ast.Import)
        for alias in node.names
    }

    assert {name for name in imported if name.startswith("berd.backends")} == {
        "berd.backends.base"
    }


def test_status_tells_the_state_the_frames_and_the_last_error(storage: Storage) -> None:
    store_job(storage, frames=(3, 4, 7))
    rendering = progress(operations.status(storage, JOB_ID))
    storage.put(error_key(JOB_ID), b"Rendering frames 3 to 10 failed")

    failed = progress(operations.status(storage, JOB_ID))

    assert rendering == {
        "job_id": JOB_ID,
        "state": "rendering",
        "frames_done": 3,
        "frames_total": 8,
        "last_error": None,
    }
    assert failed == {
        **rendering,
        "state": "failed",
        "last_error": "Rendering frames 3 to 10 failed",
    }
    assert type(failed["state"]) is str
    assert json.loads(json.dumps(failed)) == failed


def test_status_tells_what_each_range_of_frames_rendered_on(storage: Storage) -> None:
    store_job(storage, frames=range(3, 11))
    record = device_record("GPU", [Device("CPU", "Apple M5 Max")])
    storage.put(device_record_key(JOB_ID, Chunk(3, 10), record), record)

    found = operations.status(storage, JOB_ID)

    assert found["rendered_on"] == [
        {
            "frame_start": 3,
            "frame_end": 10,
            "scene_device": "GPU",
            "devices": [{"type": "CPU", "name": "Apple M5 Max"}],
            "note": NO_GPU,
        }
    ]
    assert json.loads(json.dumps(found)) == found


def test_status_tells_what_drew_the_frames_of_a_scene_that_does_not_render_with_cycles(
    storage: Storage,
) -> None:
    store_job(storage, frames=range(3, 11))
    card = Device("OPENGL", "NVIDIA RTX PRO 6000 Blackwell Server Edition/PCIe/SSE2")
    record = device_record(None, [card])
    storage.put(device_record_key(JOB_ID, Chunk(3, 10), record), record)

    found = operations.status(storage, JOB_ID)

    assert found["rendered_on"] == [
        {
            "frame_start": 3,
            "frame_end": 10,
            "scene_device": None,
            "devices": [{"type": "OPENGL", "name": card.name}],
            "note": None,
        }
    ]
    assert json.loads(json.dumps(found)) == found


def test_status_of_a_job_that_renders_tells_the_chunks_that_wait_for_a_worker(
    storage: Storage,
) -> None:
    store_job(storage)
    before = operations.status(storage, JOB_ID)
    storage.put_all({called_key(JOB_ID, chunk): b"" for chunk in SPEC.chunks()})
    called = operations.status(storage, JOB_ID)
    storage.put(started_key(JOB_ID, SPEC.chunks()[0]), b"a container")
    started = operations.status(storage, JOB_ID)

    assert len(SPEC.chunks()) == 1
    assert before["waiting_for_a_worker"] is None
    assert called["state"] == "rendering"
    assert called["waiting_for_a_worker"]["chunks"] == 1
    assert 0 <= called["waiting_for_a_worker"]["seconds"] <= WAIT_SECONDS
    assert json.loads(json.dumps(called)) == called
    assert started["waiting_for_a_worker"] is None


@pytest.mark.parametrize("ended_with", ["error.txt", "cancelled"])
def test_status_of_a_job_that_ended_tells_of_no_chunk_that_waits(
    storage: Storage, ended_with: str
) -> None:
    store_job(storage)
    storage.put_all({called_key(JOB_ID, chunk): b"" for chunk in SPEC.chunks()})
    storage.put(f"jobs/{JOB_ID}/{ended_with}", b"The job ended")

    found = operations.status(storage, JOB_ID)

    assert found["state"] in ("failed", "cancelled")
    assert found["waiting_for_a_worker"] is None
    assert found["workers"] is None


def test_status_of_a_job_that_renders_tells_how_many_workers_render_and_were_asked_for(
    storage: Storage,
) -> None:
    store_job(storage)
    before = operations.status(storage, JOB_ID)
    storage.put_all({called_key(JOB_ID, chunk): b"" for chunk in SPEC.chunks()})
    called = operations.status(storage, JOB_ID)
    storage.put(started_key(JOB_ID, SPEC.chunks()[0]), b"a container")
    started = operations.status(storage, JOB_ID)

    assert before["workers"] is None
    assert called["workers"] == {"rendering": 0, "asked": SPEC.max_workers}
    assert started["workers"] == {"rendering": 1, "asked": SPEC.max_workers}
    assert json.loads(json.dumps(started)) == started


def test_status_tells_the_gpu_of_a_job_from_its_job_json(storage: Storage) -> None:
    store_job(storage)
    without = operations.status(storage, JOB_ID)
    storage.put(spec_key(JOB_ID), replace(SPEC, gpu="RTX-PRO-6000").to_json().encode())

    with_a_gpu = operations.status(storage, JOB_ID)

    assert (without["gpu"], with_a_gpu["gpu"]) == (None, "RTX-PRO-6000")


def test_status_tells_the_cost_limit_of_a_job_from_its_job_json(
    storage: Storage,
) -> None:
    store_job(storage)
    without = operations.status(storage, JOB_ID)
    storage.put(spec_key(JOB_ID), replace(SPEC, max_cost=2.5).to_json().encode())

    with_a_limit = operations.status(storage, JOB_ID)

    assert (without["max_cost"], with_a_limit["max_cost"]) == (None, 2.5)


def test_status_tells_how_long_a_job_has_run_and_about_how_long_the_rest_takes(
    storage: Storage, tmp_path: Path
) -> None:
    store_job(storage, frames=(3, 4))
    now = datetime.now(UTC)
    write_at(tmp_path, spec_key(JOB_ID), now - timedelta(seconds=100))
    write_at(tmp_path, frame_key(JOB_ID, 3), now - timedelta(seconds=70))
    write_at(tmp_path, frame_key(JOB_ID, 4), now - timedelta(seconds=40))

    found = operations.status(storage, JOB_ID)

    assert set(TIMES) <= set(found)
    assert 100 <= found["seconds_running"] <= 100 + SOON_SECONDS
    video = round(video_seconds(len(SPEC.frames)))
    assert found["seconds_left"] == 30 * 6 - 40 + video
    assert json.loads(json.dumps(found)) == found


def test_status_tells_the_times_from_what_any_storage_keeps(
    each_storage: Storage,
) -> None:
    clock = time.monotonic
    submitted = clock()
    each_storage.put(spec_key(JOB_ID), SPEC.to_json().encode())
    began = {}
    for frame in (3, 4):
        time.sleep(FRAME_SECONDS)
        began[frame] = clock()
        each_storage.put(f"jobs/{JOB_ID}/incoming/5f2c/frame.png", png())
        each_storage.rename(
            f"jobs/{JOB_ID}/incoming/5f2c/frame.png", frame_key(JOB_ID, frame)
        )
    both_stored = clock()

    rendering = operations.status(each_storage, JOB_ID)
    told = clock()
    time.sleep(FRAME_SECONDS)
    each_storage.put(error_key(JOB_ID), b"Rendering frames 3 to 10 failed")
    error_stored = clock()
    failed = operations.status(each_storage, JOB_ID)
    time.sleep(FRAME_SECONDS)

    assert 2 <= rendering["seconds_running"] <= told - submitted + SOON_SECONDS
    video = video_seconds(len(SPEC.frames))
    assert rendering["seconds_left"] >= (
        6 * 1 - (told - began[4]) - SOON_SECONDS + video
    )
    assert rendering["seconds_left"] <= (
        6 * (both_stored - began[3] + SOON_SECONDS) + video
    )
    assert 3 <= failed["seconds_running"] <= error_stored - submitted + SOON_SECONDS
    assert failed["seconds_left"] is None
    assert operations.status(each_storage, JOB_ID) == failed


def test_status_has_no_times_with_a_storage_that_keeps_none(tmp_path: Path) -> None:
    storage = KeepsNoTimes(tmp_path / "storage")
    store_job(storage, frames=(3, 4))

    found = operations.status(storage, JOB_ID)

    assert (found["seconds_running"], found["seconds_left"]) == (None, None)
    assert (found["state"], found["frames_done"]) == ("rendering", 2)


def test_status_estimates_nothing_with_a_storage_that_keeps_no_times_of_the_frames(
    tmp_path: Path,
) -> None:
    storage = KeepsNoTimes(tmp_path / "storage", of="/frames/")
    store_job(storage, frames=(3, 4))
    write_at(tmp_path, spec_key(JOB_ID), datetime.now(UTC) - timedelta(seconds=100))

    found = operations.status(storage, JOB_ID)

    assert 100 <= found["seconds_running"] <= 100 + SOON_SECONDS
    assert (found["frames_done"], found["seconds_left"]) == (2, None)


def test_status_of_a_job_that_has_ended_tells_how_long_it_ran_and_nothing_left(
    storage: Storage, tmp_path: Path
) -> None:
    store_job(storage, frames=SPEC.frames)
    storage.put(video_key(JOB_ID), b"the video")
    submitted = datetime.now(UTC) - timedelta(hours=3)
    for key in keys(storage):
        write_at(tmp_path, key, submitted + timedelta(seconds=200))
    write_at(tmp_path, spec_key(JOB_ID), submitted)
    write_at(tmp_path, video_key(JOB_ID), submitted + timedelta(seconds=250))

    found = operations.status(storage, JOB_ID)

    assert (found["state"], found["seconds_running"], found["seconds_left"]) == (
        "done",
        250,
        None,
    )


def test_status_answers_at_once_unless_it_is_asked_to_wait(storage: Storage) -> None:
    store_job(storage, frames=(3, 4))

    found, seconds = timed(lambda: operations.status(storage, JOB_ID))

    assert (found["state"], found["frames_done"]) == ("rendering", 2)
    assert seconds < AT_ONCE_SECONDS


def test_status_that_waits_is_not_ended_by_a_frame_and_shows_it_when_the_wait_ends(
    storage: Storage,
) -> None:
    store_job(storage, frames=(3, 4))

    with later(storage.put, frame_key(JOB_ID, 5), png()):
        found, seconds = timed(lambda: operations.status(storage, JOB_ID, 1))

    assert (found["state"], found["frames_done"]) == ("rendering", 3)
    assert 1 <= seconds < 1 + AT_ONCE_SECONDS


@pytest.mark.parametrize(
    ("frames", "written", "state", "frames_done"),
    [
        (SPEC.frames[:-1], frame_key(JOB_ID, SPEC.frame_end), "stitching", 8),
        (SPEC.frames, video_key(JOB_ID), "done", 8),
        ((3, 4), cancel_key(JOB_ID), "cancelled", 2),
        ((3, 4), error_key(JOB_ID), "failed", 2),
    ],
    ids=["stitching", "done", "cancelled", "failed"],
)
def test_status_that_waits_answers_as_soon_as_the_state_changes(
    storage: Storage,
    frames: tuple[int, ...],
    written: str,
    state: str,
    frames_done: int,
) -> None:
    store_job(storage, frames=frames)
    before = operations.status(storage, JOB_ID)

    with later(storage.put, written, png()):
        found, seconds = timed(lambda: operations.status(storage, JOB_ID, 30))

    assert before["state"] in ("rendering", "stitching")
    assert (found["state"], found["frames_done"]) == (state, frames_done)
    assert seconds < LATER_SECONDS + SOON_SECONDS


def test_status_that_waits_answers_after_the_wait_when_the_state_has_not_changed(
    storage: Storage, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(operations, "WAIT_POLL_SECONDS", 0.9)
    store_job(storage, frames=(3, 4))

    found, seconds = timed(lambda: operations.status(storage, JOB_ID, 1))

    assert progress(found) == progress(operations.status(storage, JOB_ID))
    assert 1 <= seconds < 1 + AT_ONCE_SECONDS


@pytest.mark.parametrize(
    ("frames", "marker"),
    [
        (SPEC.frames, video_key(JOB_ID)),
        ((3, 4), cancel_key(JOB_ID)),
        ((3, 4), error_key(JOB_ID)),
    ],
    ids=["done", "cancelled", "failed"],
)
def test_status_of_a_job_that_has_ended_does_not_wait(
    storage: Storage, frames: tuple[int, ...], marker: str
) -> None:
    store_job(storage, frames=frames)
    storage.put(marker, b"Blender exited with status 1")

    found, seconds = timed(lambda: operations.status(storage, JOB_ID, MAX_WAIT_SECONDS))

    assert found == operations.status(storage, JOB_ID)
    assert seconds < AT_ONCE_SECONDS


@pytest.mark.parametrize(
    ("first", "found", "ends_wait"),
    [
        ((JobState.RENDERING, 2), (JobState.RENDERING, 2), False),
        ((JobState.RENDERING, 2), (JobState.RENDERING, 3), False),
        ((JobState.RENDERING, 7), (JobState.STITCHING, 8), True),
        ((JobState.STITCHING, 8), (JobState.STITCHING, 8), False),
        ((JobState.STITCHING, 8), (JobState.DONE, 8), True),
        ((JobState.RENDERING, 2), (JobState.FAILED, 2), True),
        ((JobState.DONE, 8), (JobState.DONE, 8), True),
    ],
    ids=[
        "nothing-new",
        "another-frame",
        "all-frames",
        "stitching",
        "video",
        "failed",
        "ended-before",
    ],
)
def test_wait_ends_when_the_state_is_another_one_or_the_job_has_ended(
    first: tuple[JobState, int], found: tuple[JobState, int], ends_wait: bool
) -> None:
    assert operations.ends_wait(JobStatus(*first, 8), JobStatus(*found, 8)) is ends_wait


@pytest.mark.parametrize(
    ("first", "found", "ends_wait"),
    [
        ((None, None), (None, None), False),
        ((None, None), (35, 0.1264), True),
        ((35, 0.1264), (35, 0.1264), False),
        ((35, 0.1264), (38, 0.133), True),
        ((35, 0.1264), (35, 0.133), True),
    ],
    ids=["none", "appears", "the-same", "another-one", "another-cost"],
)
def test_wait_ends_when_the_estimate_is_there_or_is_another_one(
    first: tuple[int | None, float | None],
    found: tuple[int | None, float | None],
    ends_wait: bool,
) -> None:
    def rendering(estimate: tuple[int | None, float | None]) -> JobStatus:
        seconds, cost = estimate
        return JobStatus(
            JobState.RENDERING, 2, 8, estimated_seconds=seconds, estimated_cost=cost
        )

    assert operations.ends_wait(rendering(first), rendering(found)) is ends_wait


@pytest.mark.parametrize(
    "before", [None, Estimate(seconds=35, cost=0.1264, frames=3, seconds_per_frame=0.5)]
)
def test_status_that_waits_answers_as_soon_as_the_estimate_is_there_or_another_one(
    storage: Storage, before: Estimate | None
) -> None:
    store_job(storage, frames=(3, 4))
    if before:
        storage.put(estimate_key(JOB_ID), before.to_json().encode())
    written = Estimate(seconds=38, cost=0.133, frames=3, seconds_per_frame=0.5)

    with later(storage.put, estimate_key(JOB_ID), written.to_json().encode()):
        found, seconds = timed(lambda: operations.status(storage, JOB_ID, 30))

    assert (found["state"], found["frames_done"]) == ("rendering", 2)
    assert (found["estimated_seconds"], found["estimated_cost"]) == (38, 0.133)
    assert seconds < LATER_SECONDS + SOON_SECONDS


@pytest.mark.parametrize("wait_seconds", [31, 3600, -1])
def test_wait_longer_than_half_a_minute_is_refused_at_once(
    storage: Storage, wait_seconds: int
) -> None:
    store_job(storage, frames=(3, 4))

    with pytest.raises(OperationError) as refused:
        operations.status(storage, JOB_ID, wait_seconds)

    assert MAX_WAIT_SECONDS == 30
    assert str(refused.value) == (
        f"A wait is 0 to 30 seconds, not {wait_seconds}. To wait longer, call again."
    )


def test_job_that_is_not_in_storage_is_reported_by_every_operation(
    storage: Storage,
) -> None:
    for operation in (
        operations.status,
        operations.fetch_preview,
        operations.fetch_video,
    ):
        with pytest.raises(OperationError, match=f"There is no job {JOB_ID}"):
            operation(storage, JOB_ID)
    with pytest.raises(OperationError, match=f"There is no job {JOB_ID}"):
        operations.cancel(LocalBackend(storage), JOB_ID)
    with pytest.raises(JobError, match="Job id"):
        operations.status(storage, "Not A Job")


def test_cancel_stops_a_running_job_and_returns_its_state(
    storage: Storage, backend: LocalBackend, record: Path
) -> None:
    store_snapshot(storage)
    job_id = operations.submit(storage, backend, MANIFEST.snapshot_id)["job_id"]
    wait_until(record.exists, "the render has started")

    cancelled = operations.cancel(backend, job_id)

    assert progress(cancelled) == {
        "job_id": job_id,
        "state": "cancelled",
        "frames_done": 0,
        "frames_total": 8,
        "last_error": None,
    }
    assert cancelled["seconds_left"] is None
    assert 0 <= cancelled["seconds_running"] < WAIT_SECONDS
    wait_until(lambda: closed_key(job_id) in keys(storage), "the job has ended")
    assert not is_running(int(record.read_text()))
    assert progress(operations.status(storage, job_id)) == progress(cancelled)
    assert progress(operations.cancel(backend, job_id)) == progress(cancelled)


def test_cancel_of_a_finished_job_returns_it_as_done(storage: Storage) -> None:
    store_job(storage, frames=SPEC.frames)
    assert claim(storage, JOB_ID, RESULT)
    storage.put(video_key(JOB_ID), b"video")

    assert operations.cancel(LocalBackend(storage), JOB_ID)["state"] == "done"
    assert cancel_key(JOB_ID) not in keys(storage)


def test_preview_without_a_frame_shows_the_last_frame_rendered(
    storage: Storage,
) -> None:
    store_job(storage, frames=(3, 4, 7))
    storage.put(frame_key(JOB_ID, 7), png(color=(200, 30, 30)))

    preview = operations.fetch_preview(storage, JOB_ID)

    assert (preview.job_id, preview.frame) == (JOB_ID, 7)
    assert (preview.width, preview.height) == (16, 16)
    red, green, blue = decoded(preview.image).convert("RGB").getpixel((8, 8))
    assert abs(red - 200) < 8 and abs(green - 30) < 8 and abs(blue - 30) < 8


def test_preview_of_a_named_frame_shows_that_frame(storage: Storage) -> None:
    store_job(storage, frames=(3, 4, 7))
    storage.put(frame_key(JOB_ID, 4), png(color=(30, 200, 30)))

    preview = operations.fetch_preview(storage, JOB_ID, frame=4)

    assert preview.frame == 4
    assert decoded(preview.image).convert("RGB").getpixel((8, 8))[1] > 190


@pytest.mark.parametrize(
    ("rendered", "frame", "message"),
    [
        ((), None, f"No frame of job {JOB_ID} is rendered yet"),
        ((3, 4), 5, "Frame 5 .* is not rendered yet: 2 of 8 frames are done"),
        ((3, 4), 11, "renders frames 3 to 10, and 11 is not one of them"),
        ((3, 4), 2, "renders frames 3 to 10, and 2 is not one of them"),
    ],
)
def test_preview_of_a_frame_that_is_not_there_says_how_far_the_job_is(
    storage: Storage, rendered: tuple[int, ...], frame: int | None, message: str
) -> None:
    store_job(storage, frames=rendered)

    with pytest.raises(OperationError, match=message):
        operations.fetch_preview(storage, JOB_ID, frame)


@pytest.mark.parametrize(
    ("frame_size", "size", "preview_size"),
    [
        ((3840, 2160), 1024, (1024, 576)),
        ((3840, 2160), 512, (512, 288)),
        ((1080, 1920), 800, (450, 800)),
        ((640, 360), 1024, (640, 360)),
    ],
)
def test_preview_is_scaled_down_to_the_size_and_never_up(
    storage: Storage,
    frame_size: tuple[int, int],
    size: int,
    preview_size: tuple[int, int],
) -> None:
    store_job(storage)
    storage.put(frame_key(JOB_ID, 3), png(size=frame_size))

    preview = operations.fetch_preview(storage, JOB_ID, size=size)

    assert (preview.width, preview.height) == preview_size
    assert decoded(preview.image).size == preview_size


def test_preview_size_defaults_to_the_largest_allowed(storage: Storage) -> None:
    store_job(storage)
    storage.put(frame_key(JOB_ID, 3), png(size=(2048, 2048)))

    assert operations.fetch_preview(storage, JOB_ID).width == 1024


@pytest.mark.parametrize("size", [511, 1025, 0])
def test_preview_size_outside_the_range_is_refused(storage: Storage, size: int) -> None:
    store_job(storage, frames=(3,))

    with pytest.raises(OperationError, match=f"512 to 1024 pixels .* not {size}"):
        operations.fetch_preview(storage, JOB_ID, size=size)


def test_preview_of_a_transparent_frame_shows_it_over_black(storage: Storage) -> None:
    store_job(storage)
    frame = Image.new("RGBA", (16, 16), (255, 255, 255, 0))
    frame.paste((255, 255, 255, 255), (0, 0, 8, 16))
    data = io.BytesIO()
    frame.save(data, format="PNG")
    storage.put(frame_key(JOB_ID, 3), data.getvalue())

    shown = decoded(operations.fetch_preview(storage, JOB_ID).image).convert("L")

    assert shown.getpixel((2, 8)) > 240
    assert shown.getpixel((13, 8)) < 15


def test_preview_of_a_16_bit_gray_frame_keeps_its_brightness(storage: Storage) -> None:
    store_job(storage)
    storage.put(frame_key(JOB_ID, 3), png(color=96 * 256, mode="I;16"))

    shown = decoded(operations.fetch_preview(storage, JOB_ID).image)

    assert abs(shown.convert("L").getpixel((8, 8)) - 96) < 3


def test_video_of_a_finished_job_is_a_link_with_its_size_and_duration(
    storage: Storage,
) -> None:
    store_job(storage, frames=SPEC.frames)
    storage.put(video_key(JOB_ID), b"the video")
    before = datetime.now(UTC).replace(microsecond=0)

    video = operations.fetch_video(storage, JOB_ID, timedelta(minutes=5))

    assert set(video) == {"job_id", "link", "size", "duration", "expires_at"}
    assert Path(unquote(urlparse(video["link"]).path)).read_bytes() == b"the video"
    assert (video["job_id"], video["size"]) == (JOB_ID, 9)
    assert video["duration"] == 0.334
    expires_at = datetime.fromisoformat(video["expires_at"])
    assert timedelta(minutes=5) <= expires_at - before <= timedelta(minutes=6)
    assert json.loads(json.dumps(video)) == video


def test_video_link_is_asked_of_storage_for_the_lifetime_given(tmp_path: Path) -> None:
    storage = RecordsLinks(tmp_path / "storage")
    store_job(storage)
    storage.put(video_key(JOB_ID), b"the video")

    operations.fetch_video(storage, JOB_ID, timedelta(minutes=5))
    operations.fetch_video(storage, JOB_ID)

    assert storage.asked == [
        (video_key(JOB_ID), timedelta(minutes=5)),
        (video_key(JOB_ID), timedelta(hours=1)),
    ]


def test_video_link_lasts_an_hour_unless_told_otherwise(storage: Storage) -> None:
    store_job(storage)
    storage.put(video_key(JOB_ID), b"the video")

    expires_at = operations.fetch_video(storage, JOB_ID)["expires_at"]

    lifetime = datetime.fromisoformat(expires_at) - datetime.now(UTC)
    assert timedelta(minutes=59) < lifetime <= timedelta(hours=1)


def test_video_of_a_cancelled_job_is_refused_also_when_a_video_is_in_storage(
    tmp_path: Path,
) -> None:
    storage = RecordsLinks(tmp_path / "storage")
    store_job(storage, frames=SPEC.frames)
    storage.put(video_key(JOB_ID), b"video")
    storage.put(cancel_key(JOB_ID), b"")

    with pytest.raises(OperationError) as refused:
        operations.fetch_video(storage, JOB_ID)

    assert str(refused.value) == (
        f"Job {JOB_ID} has no video: it was cancelled after 8 of 8 frames."
    )
    assert storage.asked == []
    assert operations.status(storage, JOB_ID)["state"] == "cancelled"


@pytest.mark.parametrize(
    ("frames", "marker", "message"),
    [
        ((3, 4), None, "has no video: it is rendering, 2 of 8 frames are done"),
        (SPEC.frames, None, "has no video: it is stitching, 8 of 8 frames are done"),
        (
            (3, 4),
            error_key(JOB_ID),
            r"has no video: it failed after 2 of 8 frames\. Blender exited",
        ),
        ((3,), cancel_key(JOB_ID), "has no video: it was cancelled after 1 of 8"),
    ],
    ids=["rendering", "stitching", "failed", "cancelled"],
)
def test_video_of_a_job_that_is_not_done_says_where_the_job_stands(
    storage: Storage, frames: tuple[int, ...], marker: str | None, message: str
) -> None:
    store_job(storage, frames=frames)
    if marker:
        storage.put(marker, b"Blender exited with status 1")

    with pytest.raises(OperationError, match=message):
        operations.fetch_video(storage, JOB_ID)
