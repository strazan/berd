from datetime import timedelta
from pathlib import Path

import pytest

from blendercloud.backends.chunk_start import (
    DEFAULT_START_MINUTES,
    LOOK_SECONDS,
    StartWatch,
    container_of,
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
        self.started = dict.fromkeys(started, 0.0)
        self.times = 0

    def __call__(self) -> dict[Chunk, float]:
        self.times += 1
        return dict(self.started)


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
    assert started_chunks(storage, "job-a") == {}

    mark_started(storage, "job-a", FIRST)
    mark_started(storage, "job-a", Chunk(9993, 10000))
    mark_started(storage, "job-a", FIRST)
    mark_started(storage, "job-b", SECOND)
    storage.put("jobs/job-a/started/something-else", b"")

    assert set(started_chunks(storage, "job-a")) == {FIRST, Chunk(9993, 10000)}
    assert set(started_chunks(storage, "job-b")) == {SECOND}


def test_worker_that_marks_its_start_says_which_container_it_is(
    storage: LocalFolderStorage,
) -> None:
    mark_started(storage, "job-a", FIRST, "ta-1")
    mark_started(storage, "job-a", SECOND, "ta-2")
    mark_started(storage, "job-a", FIRST, "ta-3")

    assert container_of(storage, "job-a", FIRST) == "ta-3"
    assert container_of(storage, "job-a", SECOND) == "ta-2"
    assert set(started_chunks(storage, "job-a")) == {FIRST, SECOND}


def test_chunk_has_no_container_when_it_is_not_started_or_its_worker_did_not_say(
    storage: LocalFolderStorage,
) -> None:
    mark_started(storage, "job-a", FIRST)

    assert container_of(storage, "job-a", FIRST) is None
    assert container_of(storage, "job-a", SECOND) is None


def test_started_chunk_is_told_with_the_seconds_since_its_worker_wrote_so(
    storage: LocalFolderStorage,
) -> None:
    mark_started(storage, "job-a", FIRST)
    (written,) = [stored.modified for stored in storage.list("jobs/job-a/started/")]

    assert started_chunks(storage, "job-a", written + timedelta(seconds=30)) == {
        FIRST: 30
    }
    assert started_chunks(storage, "job-a", written - timedelta(seconds=5)) == {
        FIRST: 0
    }
    assert 0 <= started_chunks(storage, "job-a")[FIRST] < 5


def test_seconds_a_worker_was_at_work_before_the_watch_saw_it_are_told_once() -> None:
    clock = Clock()
    started = Looks()
    watch = StartWatch(10, started, clock)
    watch.went(FIRST)
    watch.look()
    assert watch.seconds_not_counted() == 0

    clock.now += LOOK_SECONDS
    started.started[FIRST] = 1.5
    watch.look()

    assert watch.seconds_not_counted() == 1.5
    assert watch.seconds_not_counted() == 0
    clock.now += LOOK_SECONDS
    watch.look()
    assert watch.seconds_not_counted() == 0


def test_worker_is_not_taken_to_have_started_before_its_chunk_went_out() -> None:
    clock = Clock()
    watch = StartWatch(10, Looks(), clock)
    watch.started.started[FIRST] = 3600.0
    watch.went(FIRST)
    watch.went(SECOND)

    clock.now += 4
    watch.look()

    assert watch.seconds_not_counted() == 4
    assert watch.waiting == 1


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
    started.started[FIRST] = 0.0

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
    started.started[FIRST] = 0.0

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
    started.started[SECOND] = 0.0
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
    started.started[FIRST] = 0.0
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
