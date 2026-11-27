from pathlib import Path

import pytest

from blendercloud.backends.chunk_start import (
    DEFAULT_START_MINUTES,
    LOOK_SECONDS,
    StartWatch,
    mark_started,
    never_started,
    started_chunks,
)
from blendercloud.backends.job_process import JobFailedError
from blendercloud.core.job import Chunk, started_key
from blendercloud.core.local_storage import LocalFolderStorage

FIRST, SECOND = Chunk(1, 8), Chunk(9, 16)


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


class Looks:
    def __init__(self, *started: Chunk) -> None:
        self.started = set(started)
        self.times = 0

    def __call__(self) -> set[Chunk]:
        self.times += 1
        return set(self.started)


@pytest.fixture
def storage(tmp_path: Path) -> LocalFolderStorage:
    return LocalFolderStorage(tmp_path / "storage")


def test_start_of_a_chunk_is_kept_beside_the_other_objects_of_its_job() -> None:
    assert started_key("5c07d2e9a1b4", Chunk(1, 8)) == (
        "jobs/5c07d2e9a1b4/started/frames_0001_0008"
    )


def test_chunks_that_were_marked_as_started_are_the_started_chunks_of_their_job(
    storage: LocalFolderStorage,
) -> None:
    assert started_chunks(storage, "job-a") == set()

    mark_started(storage, "job-a", FIRST)
    mark_started(storage, "job-a", Chunk(9993, 10000))
    mark_started(storage, "job-a", FIRST)
    mark_started(storage, "job-b", SECOND)
    storage.put("jobs/job-a/started/something-else", b"")

    assert started_chunks(storage, "job-a") == {FIRST, Chunk(9993, 10000)}
    assert started_chunks(storage, "job-b") == {SECOND}


def test_chunk_that_no_worker_took_within_the_limit_fails_the_job_and_is_named() -> (
    None
):
    clock = Clock()
    watch = StartWatch(10, Looks(FIRST), clock)
    watch.went(FIRST)
    clock.now += 30
    watch.went(SECOND)

    clock.now += 600 - LOOK_SECONDS
    watch.look()
    clock.now += LOOK_SECONDS
    with pytest.raises(JobFailedError) as failed:
        watch.look()

    assert DEFAULT_START_MINUTES == 10
    assert (
        str(failed.value)
        == str(never_started(SECOND, 10))
        == (
            "The worker for frames 9 to 16 never started: no worker took the chunk "
            "within 10 minutes of its call, so the job was stopped. Submit the snapshot "
            "again. If other jobs filled the workers, let a chunk wait longer: "
            "`bcloud submit --start-minutes`, or BLENDERCLOUD_START_MINUTES."
        )
    )


def test_limit_of_half_a_minute_is_told_as_it_was_given() -> None:
    assert "within 0.5 minutes of its call" in str(never_started(FIRST, 0.5))


def test_chunk_whose_worker_started_is_left_alone_however_long_it_renders() -> None:
    clock = Clock()
    started = Looks()
    watch = StartWatch(10, started, clock)
    watch.went(FIRST)
    clock.now += 599
    started.started.add(FIRST)

    watch.look()
    clock.now += 100_000
    watch.look()

    assert watch.waiting == 0
    assert started.times == 1


def test_start_that_shows_at_the_look_after_the_limit_still_counts() -> None:
    clock = Clock()
    started = Looks()
    watch = StartWatch(10, started, clock)
    watch.went(FIRST)
    watch.look()
    clock.now += 700
    started.started.add(FIRST)

    watch.look()

    assert watch.waiting == 0


def test_watch_counts_the_chunks_that_went_out_and_have_not_started() -> None:
    clock = Clock()
    started = Looks()
    watch = StartWatch(10, started, clock)

    assert watch.waiting == 0
    watch.went(FIRST)
    watch.went(SECOND)
    watch.look()
    assert watch.waiting == 2
    started.started.add(SECOND)
    clock.now += LOOK_SECONDS
    watch.look()
    assert watch.waiting == 1


def test_watch_looks_once_in_two_seconds_and_only_while_a_chunk_waits() -> None:
    clock = Clock()
    started = Looks()
    watch = StartWatch(10, started, clock)

    watch.look()
    assert started.times == 0
    watch.went(FIRST)
    for _ in range(40):
        watch.look()
        clock.now += 0.5
    assert LOOK_SECONDS == 2
    assert started.times == 10
    started.started.add(FIRST)
    for _ in range(40):
        watch.look()
        clock.now += 0.5
    assert started.times == 11


def test_watch_without_a_limit_fails_no_job() -> None:
    clock = Clock()
    watch = StartWatch(None, Looks(), clock)
    watch.went(FIRST)

    clock.now += 1_000_000
    watch.look()

    assert watch.waiting == 1
