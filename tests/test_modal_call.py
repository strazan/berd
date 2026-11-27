from pathlib import Path

import pytest

from blendercloud.backends.job_process import (
    CANCEL,
    RESULT,
    JobCancelledError,
    claim,
    open_job,
)
from blendercloud.backends.modal_call import WATCH_SECONDS, EndWatch, call_key
from blendercloud.core.job import JobSpec
from blendercloud.core.local_storage import LocalFolderStorage

SPEC = JobSpec(
    snapshot_id="launch-20261127",
    blender_version="5.2.5",
    frame_start=1,
    frame_end=4,
    frame_rate=24,
)


class CountsReads(LocalFolderStorage):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.read: list[str] = []

    def get(self, key: str) -> bytes:
        self.read.append(key)
        return super().get(key)


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def storage(tmp_path: Path) -> CountsReads:
    return CountsReads(tmp_path / "storage")


def test_call_of_a_job_is_kept_beside_its_other_objects() -> None:
    assert call_key("5c07d2e9a1b4") == "jobs/5c07d2e9a1b4/modal-call"


@pytest.mark.parametrize("ending", [CANCEL, RESULT])
def test_watch_stops_the_work_of_a_job_that_was_ended_from_outside(
    storage: CountsReads, ending: bytes
) -> None:
    job_id = open_job(storage, SPEC)
    watch = EndWatch(storage, job_id, Clock())
    watch.look()
    assert claim(storage, job_id, ending)

    watch.looked = None
    with pytest.raises(JobCancelledError):
        watch.look()


@pytest.mark.parametrize("ending", [CANCEL, RESULT])
def test_watch_says_whether_it_sees_the_end_without_stopping_the_one_who_asks(
    storage: CountsReads, ending: bytes
) -> None:
    job_id = open_job(storage, SPEC)
    clock = Clock()
    watch = EndWatch(storage, job_id, clock)

    assert not watch.sees_the_end()
    assert claim(storage, job_id, ending)
    assert not watch.sees_the_end()
    clock.now += WATCH_SECONDS
    assert watch.sees_the_end()
    assert len(storage.read) == 2


def test_watch_reads_storage_once_in_five_seconds_however_often_it_is_asked(
    storage: CountsReads,
) -> None:
    job_id = open_job(storage, SPEC)
    clock = Clock()
    watch = EndWatch(storage, job_id, clock)

    for _ in range(40):
        watch.look()
        clock.now += 0.5

    assert WATCH_SECONDS == 5
    assert len(storage.read) == 4


def test_job_ended_between_two_looks_is_seen_at_the_next_look(
    storage: CountsReads,
) -> None:
    job_id = open_job(storage, SPEC)
    clock = Clock()
    watch = EndWatch(storage, job_id, clock)
    watch.look()
    assert claim(storage, job_id, CANCEL)

    clock.now += WATCH_SECONDS - 0.1
    watch.look()
    clock.now += 0.1
    with pytest.raises(JobCancelledError):
        watch.look()
