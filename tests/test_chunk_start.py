from datetime import timedelta
from pathlib import Path

import pytest

from berd.backends.chunk_start import (
    DEFAULT_START_MINUTES,
    LOOK_SECONDS,
    THIS_CONTAINER,
    Started,
    StartWatch,
    call_named,
    container_of,
    forget_marks,
    mark_called,
    mark_started,
    never_started,
    started_chunks,
)
from berd.backends.job_process import JobFailedError
from berd.core.job import Chunk, called_key, started_key
from berd.core.local_storage import LocalFolderStorage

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
    watch.look(out=1)
    assert watch.newly_started() == []

    clock.now += LOOK_SECONDS
    started.started[FIRST] = 1.5
    watch.look(out=1)

    assert watch.newly_started() == [Started(FIRST, 1.5, in_a_new_container=True)]
    assert watch.newly_started() == []
    clock.now += LOOK_SECONDS
    watch.look(out=1)
    assert watch.newly_started() == []


def test_worker_is_not_taken_to_have_started_before_its_chunk_went_out() -> None:
    clock = Clock()
    watch = StartWatch(10, Looks(), clock)
    watch.started.started[FIRST] = 3600.0
    watch.went(FIRST)
    watch.went(SECOND)

    clock.now += 4
    watch.look(out=1)

    assert watch.newly_started() == [Started(FIRST, 4, in_a_new_container=True)]
    assert watch.waiting == 1


def test_chunk_that_no_worker_took_within_the_limit_fails_the_job_and_is_named() -> (
    None
):
    clock = Clock()
    watch = StartWatch(10, Looks(), clock)
    watch.went(FIRST)
    clock.now += 30
    watch.went(SECOND)

    clock.now += 570 - LOOK_SECONDS
    watch.look(out=2)
    clock.now += LOOK_SECONDS
    with pytest.raises(JobFailedError) as failed:
        watch.look(out=2)

    assert DEFAULT_START_MINUTES == 10
    assert (
        str(failed.value)
        == str(never_started(FIRST, 10))
        == (
            "The worker for frames 1 to 8 never started: no worker took the chunk "
            "within 10 minutes of its call, so the job was stopped. Submit the snapshot "
            "again. If other jobs filled the workers, let a chunk wait longer: "
            "`berd submit --start-minutes`, or BERD_START_MINUTES."
        )
    )


def one_renders_and_one_waits() -> tuple[StartWatch, Clock]:
    clock = Clock()
    watch = StartWatch(10, Looks(FIRST), clock)
    watch.went(FIRST)
    watch.went(SECOND)
    watch.look(out=2)
    return watch, clock


def test_chunk_may_wait_for_a_worker_as_long_as_another_chunk_renders() -> None:
    watch, clock = one_renders_and_one_waits()

    for _ in range(100):
        clock.now += 600
        watch.look(out=2)

    assert watch.waiting == 1


def test_job_fails_when_a_chunk_waits_and_no_worker_has_rendered_for_the_limit() -> (
    None
):
    watch, clock = one_renders_and_one_waits()
    clock.now += 5_000
    watch.look(out=2)

    clock.now += 600 - LOOK_SECONDS
    watch.look(out=1)
    clock.now += LOOK_SECONDS
    with pytest.raises(JobFailedError) as failed:
        watch.look(out=1)

    assert (
        str(failed.value)
        == str(never_started(SECOND, 10, rendered_meanwhile=True))
        == (
            "The worker for frames 9 to 16 never started: no worker took the chunk, "
            "and for 10 minutes no worker of the job rendered, so the job was stopped. "
            "Submit the snapshot again. If other jobs filled the workers, let a chunk "
            "wait longer: `berd submit --start-minutes`, or BERD_START_MINUTES."
        )
    )


def test_limit_begins_again_whenever_a_worker_of_the_job_renders() -> None:
    watch, clock = one_renders_and_one_waits()
    third = Chunk(17, 24)

    clock.now += 500
    watch.look(out=1)
    watch.went(third)
    watch.started.started[third] = 0.0
    clock.now += 50
    watch.look(out=2)
    clock.now += 599
    watch.look(out=1)
    clock.now += LOOK_SECONDS
    with pytest.raises(JobFailedError, match="frames 9 to 16 never started"):
        watch.look(out=1)


def test_chunk_that_went_out_after_the_last_worker_rendered_has_the_limit_from_its_call() -> (
    None
):
    clock = Clock()
    watch = StartWatch(10, Looks(FIRST), clock)
    watch.went(FIRST)
    watch.went(SECOND)
    watch.look(out=2)
    clock.now += 100
    watch.came_back(SECOND)
    clock.now += 100
    watch.went(SECOND)

    clock.now += 600 - LOOK_SECONDS
    watch.look(out=1)
    clock.now += LOOK_SECONDS
    with pytest.raises(JobFailedError) as failed:
        watch.look(out=1)

    assert str(failed.value) == str(never_started(SECOND, 10))


def test_limit_of_half_a_minute_is_told_as_it_was_given() -> None:
    assert "within 0.5 minutes of its call" in str(never_started(FIRST, 0.5))
    assert "for 0.5 minutes no worker of the job rendered" in str(
        never_started(FIRST, 0.5, rendered_meanwhile=True)
    )


def test_chunk_whose_worker_started_is_left_alone_however_long_it_renders() -> None:
    clock = Clock()
    started = Looks()
    watch = StartWatch(10, started, clock)
    watch.went(FIRST)
    clock.now += 599
    started.started[FIRST] = 0.0

    watch.look(out=1)
    clock.now += 100_000
    watch.look(out=1)

    assert watch.waiting == 0
    assert started.times == 1


def test_start_that_shows_at_the_look_after_the_limit_still_counts() -> None:
    clock = Clock()
    started = Looks()
    watch = StartWatch(10, started, clock)
    watch.went(FIRST)
    watch.look(out=1)
    clock.now += 700
    started.started[FIRST] = 0.0

    watch.look(out=1)

    assert watch.waiting == 0


def test_watch_counts_the_chunks_that_went_out_and_have_not_started() -> None:
    clock = Clock()
    started = Looks()
    watch = StartWatch(10, started, clock)

    assert watch.waiting == 0
    watch.went(FIRST)
    watch.went(SECOND)
    watch.look(out=1)
    assert watch.waiting == 2
    started.started[SECOND] = 0.0
    clock.now += LOOK_SECONDS
    watch.look(out=1)
    assert watch.waiting == 1


def test_watch_looks_once_in_two_seconds_and_only_while_a_chunk_waits() -> None:
    clock = Clock()
    started = Looks()
    watch = StartWatch(10, started, clock)

    watch.look(out=1)
    assert started.times == 0
    watch.went(FIRST)
    for _ in range(40):
        watch.look(out=1)
        clock.now += 0.5
    assert LOOK_SECONDS == 2
    assert started.times == 10
    started.started[FIRST] = 0.0
    for _ in range(40):
        watch.look(out=1)
        clock.now += 0.5
    assert started.times == 11


def test_watch_without_a_limit_fails_no_job() -> None:
    clock = Clock()
    watch = StartWatch(None, Looks(), clock)
    watch.went(FIRST)

    clock.now += 1_000_000
    watch.look(out=1)

    assert watch.waiting == 1


def test_start_of_a_chunk_names_the_container_that_wrote_it(
    storage: LocalFolderStorage,
) -> None:
    mark_started(storage, "job-a", FIRST)
    mark_started(storage, "job-a", SECOND, "another-container")
    storage.put(started_key("job-a", Chunk(17, 24)), b"")
    storage.put(started_key("job-a", Chunk(25, 32)), b"\xff\xfe")

    assert len(THIS_CONTAINER) == 32
    assert int(THIS_CONTAINER, 16) >= 0
    assert container_of(storage, "job-a", FIRST) == THIS_CONTAINER
    assert container_of(storage, "job-a", SECOND) == "another-container"
    assert container_of(storage, "job-a", Chunk(17, 24)) is None
    assert container_of(storage, "job-a", Chunk(25, 32)) is None
    assert container_of(storage, "job-a", Chunk(33, 40)) is None
    assert set(started_chunks(storage, "job-a")) == {
        FIRST,
        SECOND,
        Chunk(17, 24),
        Chunk(25, 32),
    }


def watch_of(containers: dict[Chunk, str | None]) -> tuple[StartWatch, Clock]:
    clock = Clock()
    watch = StartWatch(10, Looks(), clock, containers.get)
    return watch, clock


def start(watch: StartWatch, clock: Clock, *chunks: Chunk) -> int:
    for chunk in chunks:
        watch.went(chunk)
        watch.started.started[chunk] = 0.0
    clock.now += LOOK_SECONDS
    watch.look(out=1)
    return new_containers(watch)


def new_containers(watch: StartWatch) -> int:
    return sum(began.in_a_new_container for began in watch.newly_started())


def test_container_that_starts_on_one_chunk_after_another_is_told_once() -> None:
    third, fourth = Chunk(17, 24), Chunk(25, 32)
    watch, clock = watch_of({FIRST: "a", SECOND: "b", third: "a", fourth: "c"})

    assert start(watch, clock, FIRST, SECOND) == 2
    assert new_containers(watch) == 0
    assert watch.later == set()
    assert start(watch, clock, third) == 0
    assert start(watch, clock, fourth) == 1
    assert watch.containers == {"a", "b", "c"}
    assert watch.later == {third}


def test_watch_tells_when_a_new_container_last_started_on_a_chunk() -> None:
    third, fourth = Chunk(17, 24), Chunk(25, 32)
    watch, clock = watch_of({FIRST: "a", SECOND: "b", third: "a", fourth: None})
    before_any = watch.came_at
    for chunk in (FIRST, SECOND, third, fourth):
        watch.went(chunk)

    clock.now = 110.0
    watch.started.started[FIRST] = 4.0
    watch.look(out=4)
    first_came = watch.came_at
    clock.now = 120.0
    watch.started.started[SECOND] = 13.0
    watch.look(out=4)
    one_that_came_sooner_was_seen_later = watch.came_at
    clock.now = 130.0
    watch.started.started[third] = 1.0
    watch.look(out=4)
    the_first_took_its_next_chunk = watch.came_at
    clock.now = 140.0
    watch.started.started[fourth] = 2.0
    watch.look(out=4)

    assert before_any is None
    assert first_came == 106.0
    assert one_that_came_sooner_was_seen_later == 107.0
    assert the_first_took_its_next_chunk == 107.0
    assert watch.came_at == 138.0


def test_container_seen_after_one_that_came_later_does_not_move_that_time_back() -> (
    None
):
    watch, clock = watch_of({FIRST: "a", SECOND: "b"})
    watch.went(FIRST)
    watch.went(SECOND)

    clock.now = 110.0
    watch.started.started[FIRST] = 1.0
    watch.look(out=2)
    clock.now = 120.0
    watch.started.started[SECOND] = 15.0
    watch.look(out=2)

    assert watch.came_at == 109.0


def test_chunk_whose_start_names_no_container_is_taken_for_a_container_of_its_own() -> (
    None
):
    third = Chunk(17, 24)
    watch, clock = watch_of({FIRST: None, SECOND: "a", third: None})

    assert start(watch, clock, FIRST) == 1
    assert start(watch, clock, SECOND) == 1
    assert start(watch, clock, third) == 1
    assert watch.later == set()
    assert StartWatch(10, Looks(), clock).container(FIRST) is None


def test_each_chunk_that_started_is_told_with_its_seconds_and_whether_its_container_is_new() -> (
    None
):
    third = Chunk(17, 24)
    watch, clock = watch_of({FIRST: "a", SECOND: "b", third: "a"})
    for chunk, at_work in ((FIRST, 0.5), (SECOND, 1.0)):
        watch.went(chunk)
        watch.started.started[chunk] = at_work
    clock.now += LOOK_SECONDS
    watch.look(out=2)

    assert watch.newly_started() == [
        Started(FIRST, 0.5, in_a_new_container=True),
        Started(SECOND, 1.0, in_a_new_container=True),
    ]

    watch.went(third)
    watch.started.started[third] = 0.25
    clock.now += LOOK_SECONDS
    watch.look(out=3)

    assert watch.newly_started() == [Started(third, 0.25, in_a_new_container=False)]
    assert watch.newly_started() == []


def test_container_of_a_chunk_no_worker_started_on_is_not_told() -> None:
    watch, clock = watch_of({FIRST: "a", SECOND: "b"})
    watch.went(FIRST)
    watch.went(SECOND)
    watch.started.started[FIRST] = 0.0
    clock.now += LOOK_SECONDS

    watch.look(out=1)

    assert new_containers(watch) == 1
    assert watch.containers == {"a"}


def test_marks_of_chunks_that_wait_again_are_removed_and_those_of_others_stay(
    storage: LocalFolderStorage,
) -> None:
    third = Chunk(17, 24)
    mark_called(storage, "job-a", [FIRST, SECOND, third])
    mark_started(storage, "job-a", FIRST)
    mark_started(storage, "job-a", SECOND)

    forget_marks(storage, "job-a", [SECOND, third])

    assert sorted(stored.key for stored in storage.list("jobs/job-a/")) == sorted(
        [called_key("job-a", FIRST), started_key("job-a", FIRST)]
    )
    assert list(started_chunks(storage, "job-a")) == [FIRST]


def test_marks_that_are_not_there_are_not_missed(storage: LocalFolderStorage) -> None:
    forget_marks(storage, "job-a", [FIRST])

    assert list(storage.list("jobs/job-a/")) == []


def test_watch_tells_which_chunk_has_been_at_work_longest_and_for_how_long() -> None:
    clock = Clock()
    started = Looks()
    watch = StartWatch(10, started, clock)
    third = Chunk(17, 24)
    for chunk in (FIRST, SECOND, third):
        watch.went(chunk)
    assert watch.longest_at_work([FIRST, SECOND, third]) is None

    clock.now += 10
    started.started[SECOND] = 4.0
    watch.look(out=1)
    clock.now += 10
    started.started = {SECOND: 14.0, FIRST: 1.0}
    watch.look(out=1)
    clock.now += 50

    assert watch.longest_at_work([FIRST, SECOND, third]) == (SECOND, 64.0)
    assert watch.longest_at_work([FIRST, third]) == (FIRST, 51.0)
    assert watch.longest_at_work([third]) is None


def test_chunk_that_came_back_waits_for_a_worker_again_from_its_next_call() -> None:
    clock = Clock()
    started = Looks()
    watch = StartWatch(1, started, clock)
    watch.went(FIRST)
    started.started[FIRST] = 0.0
    watch.look(out=1)
    assert watch.waiting == 0
    assert watch.newly_started() == [Started(FIRST, 0, in_a_new_container=True)]

    watch.came_back(FIRST)
    del started.started[FIRST]
    clock.now += 300
    watch.went(FIRST)

    assert watch.waiting == 1
    assert watch.longest_at_work([FIRST]) is None
    clock.now += 59
    watch.look(out=1)
    clock.now += LOOK_SECONDS
    with pytest.raises(JobFailedError, match="frames 1 to 8 never started"):
        watch.look(out=1)


def test_chunk_that_came_back_is_counted_from_when_its_next_worker_started() -> None:
    clock = Clock()
    started = Looks()
    watch = StartWatch(10, started, clock)
    watch.went(FIRST)
    started.started[FIRST] = 0.0
    watch.look(out=1)
    watch.newly_started()

    watch.came_back(FIRST)
    clock.now += 500
    watch.went(FIRST)
    clock.now += 20
    started.started[FIRST] = 3.0
    watch.look(out=1)

    assert watch.newly_started() == [Started(FIRST, 3.0, in_a_new_container=True)]
    assert watch.longest_at_work([FIRST]) == (FIRST, 3.0)


def test_start_of_a_chunk_names_the_call_of_the_worker_that_wrote_it(
    storage: LocalFolderStorage,
) -> None:
    mark_started(storage, "job-a", FIRST, "a-container", "fc-1")
    mark_started(storage, "job-a", SECOND, "another-container")
    storage.put(started_key("job-a", Chunk(17, 24)), b"a-container\n")
    storage.put(started_key("job-a", Chunk(25, 32)), b"\xff\xfe")

    assert storage.get(started_key("job-a", FIRST)) == b"a-container\nfc-1"
    assert storage.get(started_key("job-a", SECOND)) == b"another-container"
    assert container_of(storage, "job-a", FIRST) == "a-container"
    assert call_named(storage, "job-a", FIRST) == "fc-1"
    assert call_named(storage, "job-a", SECOND) is None
    assert container_of(storage, "job-a", Chunk(17, 24)) == "a-container"
    assert call_named(storage, "job-a", Chunk(17, 24)) is None
    assert call_named(storage, "job-a", Chunk(25, 32)) is None
    assert call_named(storage, "job-a", Chunk(33, 40)) is None
    assert set(started_chunks(storage, "job-a")) == {
        FIRST,
        SECOND,
        Chunk(17, 24),
        Chunk(25, 32),
    }


class Marks:
    """The call each chunk's start mark names, and how often each was read."""

    def __init__(self) -> None:
        self.names: dict[Chunk, str | None] = {}
        self.read: list[Chunk] = []

    def __call__(self, chunk: Chunk) -> str | None:
        self.read.append(chunk)
        return self.names.get(chunk)


def called_again_after_its_call_was_cancelled() -> tuple[
    StartWatch, Looks, Marks, Clock
]:
    clock = Clock()
    started = Looks()
    marks = Marks()
    watch = StartWatch(1, started, clock, named=marks)
    watch.went(FIRST, "fc-1")
    clock.now += 100
    watch.came_back(FIRST)
    clock.now += 300
    watch.went(FIRST, "fc-2")
    return watch, started, marks, clock


def test_start_mark_of_an_earlier_call_starts_nothing_and_the_start_limit_holds() -> (
    None
):
    watch, started, marks, clock = called_again_after_its_call_was_cancelled()
    started.started[FIRST] = 0.0
    marks.names[FIRST] = "fc-1"

    clock.now += LOOK_SECONDS
    watch.look(out=1)

    assert watch.waiting == 1
    assert watch.newly_started() == []
    assert watch.longest_at_work([FIRST]) is None
    assert not watch.is_of_its_call(FIRST)
    clock.now += 60
    with pytest.raises(JobFailedError, match="frames 1 to 8 never started"):
        watch.look(out=1)


@pytest.mark.parametrize("named", ["fc-2", None])
def test_start_mark_of_the_call_a_chunk_is_out_with_or_of_none_starts_it(
    named: str | None,
) -> None:
    watch, started, marks, clock = called_again_after_its_call_was_cancelled()
    clock.now += 20
    started.started[FIRST] = 5.0
    marks.names[FIRST] = named

    watch.look(out=1)

    assert watch.waiting == 0
    assert watch.newly_started() == [
        Started(FIRST, 5.0, in_a_new_container=True, call="fc-2")
    ]
    assert watch.is_of_its_call(FIRST)


def test_chunk_starts_when_the_worker_of_its_call_writes_over_an_earlier_mark() -> None:
    watch, started, marks, clock = called_again_after_its_call_was_cancelled()
    started.started[FIRST] = 0.0
    marks.names[FIRST] = "fc-1"
    clock.now += LOOK_SECONDS
    watch.look(out=1)
    assert watch.waiting == 1

    clock.now += 30
    started.started[FIRST] = 4.0
    marks.names[FIRST] = "fc-2"
    watch.look(out=1)

    assert watch.newly_started() == [
        Started(FIRST, 4.0, in_a_new_container=True, call="fc-2")
    ]
    assert watch.longest_at_work([FIRST]) == (FIRST, 4.0)


def test_chunk_that_is_called_again_while_it_is_out_waits_for_the_worker_of_that_call() -> (
    None
):
    clock = Clock()
    started = Looks(FIRST)
    marks = Marks()
    marks.names[FIRST] = "fc-1"
    watch = StartWatch(1, started, clock, named=marks)
    watch.went(FIRST, "fc-1")
    watch.look(out=1)
    assert watch.waiting == 0

    clock.now += 40
    watch.went(FIRST, "fc-2")
    clock.now += LOOK_SECONDS
    watch.look(out=1)

    assert watch.waiting == 1
    assert not watch.is_of_its_call(FIRST)
    assert watch.longest_at_work([FIRST]) is None


def out_with_two_calls() -> tuple[StartWatch, Looks, Marks, Clock]:
    """A chunk that went out with one call, and with a second beside it 60 seconds later."""
    clock = Clock()
    started = Looks()
    marks = Marks()
    watch = StartWatch(1, started, clock, named=marks)
    watch.went(FIRST, "fc-1")
    clock.now += 60
    watch.went(FIRST, "fc-2", beside=True)
    return watch, started, marks, clock


def test_chunk_out_with_two_calls_tells_the_start_of_each_with_its_call() -> None:
    watch, started, marks, clock = out_with_two_calls()
    started.started[FIRST] = 1.0
    marks.names[FIRST] = "fc-2"
    clock.now += LOOK_SECONDS
    watch.look(out=1)
    of_the_second = watch.newly_started()
    one_started = (watch.has_started(FIRST, "fc-1"), watch.has_started(FIRST, "fc-2"))

    clock.now += 30
    started.started[FIRST] = 2.0
    marks.names[FIRST] = "fc-1"
    watch.look(out=1)

    assert of_the_second == [Started(FIRST, 1.0, in_a_new_container=True, call="fc-2")]
    assert one_started == (False, True)
    assert watch.newly_started() == [
        Started(FIRST, 2.0, in_a_new_container=True, call="fc-1")
    ]
    assert (watch.has_started(FIRST, "fc-1"), watch.has_started(FIRST, "fc-2")) == (
        True,
        True,
    )
    assert watch.longest_at_work([FIRST]) == (FIRST, 31.0)


def test_call_that_goes_out_beside_another_leaves_the_chunk_with_its_worker() -> None:
    clock = Clock()
    started = Looks(FIRST)
    marks = Marks()
    marks.names[FIRST] = "fc-1"
    watch = StartWatch(1, started, clock, named=marks)
    watch.went(FIRST, "fc-1")
    watch.look(out=1)
    watch.newly_started()

    clock.now += 60
    watch.went(FIRST, "fc-2", beside=True)
    clock.now += LOOK_SECONDS
    watch.look(out=1)

    assert watch.waiting == 0
    assert watch.newly_started() == []
    assert watch.has_started(FIRST, "fc-1")
    assert not watch.has_started(FIRST, "fc-2")
    assert watch.longest_at_work([FIRST]) == (FIRST, 60 + LOOK_SECONDS)
    assert watch.is_of_its_call(FIRST)


@pytest.mark.parametrize("named", ["fc-0", "fc-3", "fc-of-another-job", ""])
def test_mark_that_names_neither_call_of_a_chunk_out_with_two_starts_nothing(
    named: str,
) -> None:
    watch, started, marks, clock = out_with_two_calls()
    started.started[FIRST] = 1.0
    marks.names[FIRST] = named
    clock.now += LOOK_SECONDS

    watch.look(out=1)

    assert watch.newly_started() == []
    assert watch.waiting == 1
    assert not watch.is_of_its_call(FIRST)
    assert not watch.has_started(FIRST, "fc-1")
    assert not watch.has_started(FIRST, "fc-2")


def test_mark_that_names_no_call_counts_for_the_call_that_went_out_last_and_no_other() -> (
    None
):
    watch, started, _, clock = out_with_two_calls()
    started.started[FIRST] = 1.0
    clock.now += LOOK_SECONDS

    watch.look(out=1)
    of_the_last = watch.newly_started()
    clock.now += LOOK_SECONDS
    watch.look(out=1)

    assert of_the_last == [Started(FIRST, 1.0, in_a_new_container=True, call="fc-2")]
    assert watch.newly_started() == []
    assert not watch.has_started(FIRST, "fc-1")


def test_mark_of_a_chunk_whose_two_calls_have_started_is_not_read_again() -> None:
    watch, started, marks, clock = out_with_two_calls()
    started.started[FIRST] = 1.0
    for named in ("fc-1", "fc-2"):
        marks.names[FIRST] = named
        clock.now += LOOK_SECONDS
        watch.look(out=1)
    read, looked = len(marks.read), started.times

    clock.now += 60
    watch.look(out=1)
    watch.is_of_its_call(FIRST)

    assert (len(marks.read), started.times) == (read, looked)
    assert len(watch.newly_started()) == 2


def test_start_that_names_its_call_is_told_apart_from_one_that_names_none() -> None:
    watch, started, marks, clock = out_with_two_calls()
    started.started[FIRST] = 1.0
    clock.now += LOOK_SECONDS
    watch.look(out=1)
    after_a_mark_with_no_call = (
        watch.has_started(FIRST, "fc-2"),
        watch.named_its_start(FIRST, "fc-2"),
    )

    marks.names[FIRST] = "fc-1"
    clock.now += LOOK_SECONDS
    watch.is_of_its_call(FIRST)
    asked_and_not_looked = watch.named_its_start(FIRST, "fc-1")
    watch.look(out=1)

    assert after_a_mark_with_no_call == (True, False)
    assert asked_and_not_looked is False
    assert watch.named_its_start(FIRST, "fc-1")
    assert watch.has_started(FIRST, "fc-1")
    watch.went(FIRST, "fc-3")
    assert not watch.named_its_start(FIRST, "fc-1")
    assert not watch.has_started(FIRST, "fc-1")


def test_call_that_named_its_start_and_was_ended_has_named_none() -> None:
    watch, started, marks, clock = out_with_two_calls()
    started.started[FIRST] = 1.0
    marks.names[FIRST] = "fc-1"
    clock.now += LOOK_SECONDS
    watch.look(out=1)
    named = watch.named_its_start(FIRST, "fc-1")

    watch.is_out_no_longer(FIRST, "fc-1")

    assert named
    assert not watch.named_its_start(FIRST, "fc-1")


def test_start_written_for_a_call_that_was_ended_tells_nothing() -> None:
    watch, started, marks, clock = out_with_two_calls()
    started.started[FIRST] = 1.0
    marks.names[FIRST] = "fc-1"
    clock.now += LOOK_SECONDS
    watch.look(out=1)
    watch.newly_started()

    watch.is_out_no_longer(FIRST, "fc-2")
    marks.names[FIRST] = "fc-2"
    clock.now += LOOK_SECONDS
    watch.look(out=1)

    assert watch.calls[FIRST] == ["fc-1"]
    assert watch.newly_started() == []
    assert not watch.has_started(FIRST, "fc-2")
    assert watch.has_started(FIRST, "fc-1")
    assert watch.waiting == 0


def test_call_that_had_started_and_was_ended_has_started_no_longer() -> None:
    watch, started, marks, clock = out_with_two_calls()
    started.started[FIRST] = 1.0
    for named in ("fc-2", "fc-1"):
        marks.names[FIRST] = named
        clock.now += LOOK_SECONDS
        watch.look(out=1)

    watch.is_out_no_longer(FIRST, "fc-2")

    assert watch.calls[FIRST] == ["fc-1"]
    assert not watch.has_started(FIRST, "fc-2")
    assert watch.has_started(FIRST, "fc-1")
    assert watch.is_of_its_call(FIRST)


def whose_worker_failed() -> tuple[StartWatch, Looks, Marks, Clock]:
    """A chunk out with two calls: a worker started on the second, and that call failed 30 seconds later."""
    watch, started, marks, clock = out_with_two_calls()
    started.started[FIRST] = 1.0
    marks.names[FIRST] = "fc-2"
    clock.now += LOOK_SECONDS
    watch.look(out=1)
    watch.newly_started()
    clock.now += 30
    watch.is_out_no_longer(FIRST, "fc-2")
    watch.has_no_worker(FIRST)
    return watch, started, marks, clock


def test_chunk_whose_worker_failed_waits_for_a_worker_again() -> None:
    watch, _, _, clock = whose_worker_failed()

    clock.now += LOOK_SECONDS
    watch.look(out=1)

    assert watch.waiting == 1
    assert watch.calls[FIRST] == ["fc-1"]
    assert watch.longest_at_work([FIRST]) is None
    assert not watch.is_of_its_call(FIRST)
    assert watch.newly_started() == []


def test_chunk_whose_worker_failed_stops_the_job_when_no_worker_takes_it_within_the_limit_from_then() -> (
    None
):
    watch, _, _, clock = whose_worker_failed()

    clock.now += 59
    watch.look(out=1)
    clock.now += LOOK_SECONDS
    with pytest.raises(JobFailedError) as stopped:
        watch.look(out=1)

    assert str(stopped.value).startswith(
        "The worker for frames 1 to 8 never started: no worker took the chunk, and "
        "for 1 minutes no worker of the job rendered, so the job was stopped."
    )


def test_chunk_whose_worker_failed_is_no_worker_that_renders_while_another_chunk_waits() -> (
    None
):
    """Two chunks are out and none renders, so the limit runs for both."""
    watch, _, _, clock = whose_worker_failed()
    watch.went(SECOND, "fc-3")

    clock.now += 61
    with pytest.raises(JobFailedError, match="never started"):
        watch.look(out=2)

    assert watch.waiting == 2


def test_chunk_whose_worker_failed_starts_when_the_worker_of_its_other_call_writes_its_start() -> (
    None
):
    watch, started, marks, clock = whose_worker_failed()

    clock.now += 40
    started.started[FIRST] = 3.0
    marks.names[FIRST] = "fc-1"
    watch.look(out=1)

    assert watch.newly_started() == [
        Started(FIRST, 3.0, in_a_new_container=True, call="fc-1")
    ]
    assert watch.waiting == 0
    assert watch.longest_at_work([FIRST]) == (FIRST, 3.0)


def test_chunk_that_no_worker_had_started_on_waits_from_its_call_when_one_of_its_calls_fails() -> (
    None
):
    """A call that fails before a worker took it gives the chunk no more time."""
    watch, _, _, clock = out_with_two_calls()
    clock.now += 50

    watch.is_out_no_longer(FIRST, "fc-2")
    watch.has_no_worker(FIRST)

    clock.now += 11
    with pytest.raises(JobFailedError, match="within 1 minutes of its call"):
        watch.look(out=1)


def test_chunk_whose_failed_call_had_no_worker_keeps_the_worker_of_its_other_call() -> (
    None
):
    watch, started, marks, clock = out_with_two_calls()
    started.started[FIRST] = 1.0
    marks.names[FIRST] = "fc-1"
    clock.now += LOOK_SECONDS
    watch.look(out=1)

    watch.is_out_no_longer(FIRST, "fc-2")
    watch.has_no_worker(FIRST)

    assert watch.waiting == 0
    assert watch.has_started(FIRST, "fc-1")
    assert watch.longest_at_work([FIRST]) == (FIRST, 1.0)


def test_call_in_the_place_of_two_leaves_the_chunk_waiting_for_its_worker() -> None:
    watch, started, marks, clock = out_with_two_calls()
    started.started[FIRST] = 1.0
    marks.names[FIRST] = "fc-1"
    clock.now += LOOK_SECONDS
    watch.look(out=1)

    watch.went(FIRST, "fc-3")
    clock.now += LOOK_SECONDS
    watch.look(out=1)

    assert watch.waiting == 1
    assert watch.calls[FIRST] == ["fc-3"]
    assert not watch.has_started(FIRST, "fc-1")
    assert watch.longest_at_work([FIRST]) is None


def test_chunk_that_came_back_has_no_call_that_started() -> None:
    marks = Marks()
    marks.names[FIRST] = "fc-1"
    watch = StartWatch(1, Looks(FIRST), Clock(), named=marks)
    watch.went(FIRST, "fc-1")
    watch.look(out=1)
    had_started = watch.has_started(FIRST, "fc-1")

    watch.came_back(FIRST)

    assert had_started
    assert not watch.has_started(FIRST, "fc-1")
    assert watch.longest_at_work([FIRST]) is None


def test_chunk_that_came_back_is_out_with_no_call() -> None:
    marks = Marks()
    marks.names[FIRST] = "fc-9"
    watch = StartWatch(1, Looks(FIRST), Clock(), named=marks)
    watch.went(FIRST, "fc-1")

    watch.came_back(FIRST)

    assert watch.is_of_its_call(FIRST)
    assert marks.read == []


def test_mark_of_a_chunk_that_has_started_is_not_read_again() -> None:
    clock = Clock()
    started = Looks(FIRST)
    marks = Marks()
    marks.names[FIRST] = "fc-1"
    watch = StartWatch(1, started, clock, named=marks)
    watch.went(FIRST, "fc-1")
    watch.look(out=1)
    assert marks.read == [FIRST]

    assert watch.is_of_its_call(FIRST)
    clock.now += 100
    watch.look(out=1)

    assert marks.read == [FIRST]


def test_chunk_that_went_out_with_no_call_named_takes_any_mark_for_its_start() -> None:
    clock = Clock()
    started = Looks(FIRST)
    marks = Marks()
    marks.names[FIRST] = "fc-9"
    watch = StartWatch(1, started, clock, named=marks)
    watch.went(FIRST)

    watch.look(out=1)

    assert watch.waiting == 0
    assert marks.read == []


def test_start_that_names_its_call_is_timed_by_the_clock_of_the_watch_that_saw_it() -> (
    None
):
    clock = Clock()
    started = Looks()
    marks = Marks()
    watch = StartWatch(1, started, clock, named=marks)
    watch.went(FIRST, "fc-1")
    clock.now += 50
    started.started[FIRST] = 40.0
    marks.names[FIRST] = "fc-1"

    assert watch.seconds_since_named(FIRST, "fc-1") is None
    watch.look(out=1)
    clock.now += 7

    assert watch.seconds_since_named(FIRST, "fc-1") == 7
    assert watch.longest_at_work([FIRST]) == (FIRST, 47.0)
    assert watch.seconds_since_named(FIRST, "fc-2") is None
    assert watch.seconds_since_named(SECOND, "fc-1") is None


def test_start_that_names_no_call_is_no_start_by_its_name() -> None:
    clock = Clock()
    watch = StartWatch(1, Looks(FIRST), clock, named=Marks())
    watch.went(FIRST, "fc-1")

    watch.look(out=1)

    assert watch.has_started(FIRST, "fc-1")
    assert watch.seconds_since_named(FIRST, "fc-1") is None


def test_chunk_that_comes_back_or_is_called_again_has_no_start_by_its_name() -> None:
    clock = Clock()
    marks = Marks()
    marks.names[FIRST] = "fc-1"
    marks.names[SECOND] = "fc-2"
    watch = StartWatch(1, Looks(FIRST, SECOND), clock, named=marks)
    watch.went(FIRST, "fc-1")
    watch.went(SECOND, "fc-2")
    watch.look(out=2)
    assert watch.seconds_since_named(FIRST, "fc-1") == 0
    assert watch.seconds_since_named(SECOND, "fc-2") == 0

    watch.came_back(FIRST)
    watch.went(SECOND, "fc-3")

    assert watch.seconds_since_named(FIRST, "fc-1") is None
    assert watch.seconds_since_named(SECOND, "fc-2") is None


def test_call_that_is_out_no_longer_has_no_start_by_its_name() -> None:
    marks = Marks()
    marks.names[FIRST] = "fc-1"
    watch = StartWatch(1, Looks(FIRST), Clock(), named=marks)
    watch.went(FIRST, "fc-1")
    watch.went(FIRST, "fc-2", beside=True)
    watch.look(out=1)
    assert watch.seconds_since_named(FIRST, "fc-1") == 0

    watch.is_out_no_longer(FIRST, "fc-1")

    assert watch.seconds_since_named(FIRST, "fc-1") is None
