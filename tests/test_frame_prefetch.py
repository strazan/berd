import time
from pathlib import Path

import pytest

from blendercloud.backends.frame_prefetch import (
    FETCH_EVERY_SECONDS,
    frames_fetched_as_they_come,
)
from blendercloud.core.job import JobSpec, frame_key, frame_name
from blendercloud.core.local_storage import LocalFolderStorage
from blendercloud.core.storage import StoredObject
from blendercloud.worker.stitch import FetchedFrames

from .test_stitch import gray

JOB_ID = "3f9a1c0b77e2"
SPEC = JobSpec(
    snapshot_id="launch-20261125",
    blender_version="5.2.5",
    frame_start=1,
    frame_end=6,
    frame_rate=24,
)
A_MOMENT = 0.01
PATIENCE_SECONDS = 10


class CannotBeListedAtFirst(LocalFolderStorage):
    def __init__(self, root: Path, failures: int) -> None:
        super().__init__(root)
        self.failures_left = failures
        self.listed = 0

    def list(self, prefix: str = "") -> list[StoredObject]:
        self.listed += 1
        if self.failures_left:
            self.failures_left -= 1
            raise OSError("The Volume did not answer")
        return super().list(prefix)


@pytest.fixture
def fetched(tmp_path: Path) -> FetchedFrames:
    folder = tmp_path / "fetched"
    folder.mkdir()
    return FetchedFrames(folder)


def wait_for(done, what: str) -> None:
    deadline = time.monotonic() + PATIENCE_SECONDS
    while not done():
        assert time.monotonic() < deadline, f"Waited {PATIENCE_SECONDS} s for {what}"
        time.sleep(A_MOMENT)


def test_frames_are_fetched_while_the_job_renders_as_they_are_stored(
    tmp_path: Path, fetched: FetchedFrames
) -> None:
    storage = LocalFolderStorage(tmp_path / "storage")
    seen_while_rendering = []

    with frames_fetched_as_they_come(storage, JOB_ID, SPEC, fetched, every=A_MOMENT):
        for frame in (1, 2, 5):
            storage.put(frame_key(JOB_ID, frame), gray(SPEC, frame))
            wait_for(lambda frame=frame: frame in fetched.sizes, f"frame {frame}")
            seen_while_rendering.append(sorted(fetched.sizes))

    assert seen_while_rendering == [[1], [1, 2], [1, 2, 5]]
    assert sorted(path.name for path in fetched.directory.iterdir()) == [
        frame_name(frame) for frame in (1, 2, 5)
    ]
    assert FETCH_EVERY_SECONDS == 2


def test_nothing_is_fetched_once_the_job_has_rendered(
    tmp_path: Path, fetched: FetchedFrames
) -> None:
    storage = LocalFolderStorage(tmp_path / "storage")

    with frames_fetched_as_they_come(storage, JOB_ID, SPEC, fetched, every=A_MOMENT):
        pass
    storage.put(frame_key(JOB_ID, 1), gray(SPEC, 1))
    time.sleep(20 * A_MOMENT)

    assert fetched.sizes == {}


def test_look_for_frames_that_fails_is_tried_again_and_fails_nobody(
    tmp_path: Path, fetched: FetchedFrames
) -> None:
    storage = CannotBeListedAtFirst(tmp_path / "storage", failures=3)
    storage.put(frame_key(JOB_ID, 1), gray(SPEC, 1))

    with frames_fetched_as_they_come(storage, JOB_ID, SPEC, fetched, every=A_MOMENT):
        wait_for(lambda: 1 in fetched.sizes, "frame 1")

    assert storage.listed > 3
