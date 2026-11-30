import re
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from berd.backends import chunk_calls, chunk_start, modal_containers, second_try
from berd.backends.modal_app import render_on_workers
from berd.backends.modal_regions import SECOND_TRY_SECONDS, WORKER_REGIONS
from berd.backends.second_try import ChunkOut, SecondTry
from berd.core.job import JobSpec
from berd.core.local_storage import LocalFolderStorage

SPEC = JobSpec(
    snapshot_id="launch-20261127",
    blender_version="5.2.5",
    frame_start=1,
    frame_end=4,
    frame_rate=24,
    chunk_size=2,
    max_workers=2,
)
GPU = "RTX-PRO-6000"
ROUNDS_AT_MOST = 20_000
IN_REGIONS = "fu-in-regions"
ANYWHERE = "fu-anywhere"


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class Listing:
    def __init__(self, listed: dict[str, set[str]] | Exception) -> None:
        self.listed = listed
        self.asked = 0

    def __call__(self) -> dict[str, set[str]]:
        self.asked += 1
        if isinstance(self.listed, Exception):
            raise self.listed
        return dict(self.listed)


def tried(listing: Listing, clock: Clock) -> SecondTry:
    return SecondTry(30.0, listing, clock)


def test_call_that_no_container_has_taken_after_its_seconds_is_told_once() -> None:
    clock, listing = Clock(), Listing({"fc-taken": {"ta-1"}})
    second = tried(listing, clock)
    second.went("fc-taken")
    second.went("fc-waits")

    clock.now = 29.9
    before = second.to_call_again()
    asked_before = listing.asked
    clock.now = 30.0
    at_the_look = second.to_call_again()
    after = second.to_call_again()
    later = second.to_call_again()

    assert (before, asked_before) == ([], 0)
    assert at_the_look == []
    assert after == ["fc-waits"]
    assert later == []
    assert listing.asked == 1


def test_calls_no_container_took_are_told_in_the_order_they_were_made() -> None:
    clock, listing = Clock(), Listing({})
    second = tried(listing, clock)
    for call_id in ("fc-3", "fc-1", "fc-2"):
        clock.now += 0.1
        second.went(call_id)

    clock.now = 31.0
    second.to_call_again()

    assert second.to_call_again() == ["fc-3", "fc-1", "fc-2"]


def test_call_that_a_container_took_is_not_looked_for_again() -> None:
    clock, listing = Clock(), Listing({"fc-taken": {"ta-1"}})
    second = tried(listing, clock)
    second.went("fc-taken")

    clock.now = 40.0
    first = [second.to_call_again(), second.to_call_again()]
    clock.now = 400.0
    later = [second.to_call_again(), second.to_call_again()]

    assert first + later == [[], [], [], []]
    assert listing.asked == 1


def test_call_that_modal_lists_with_no_container_counts_as_not_taken() -> None:
    clock, listing = Clock(), Listing({"fc-waits": set()})
    second = tried(listing, clock)
    second.went("fc-waits")

    clock.now = 31.0
    second.to_call_again()

    assert second.to_call_again() == ["fc-waits"]


def test_call_that_has_ended_is_not_told_although_the_listing_found_it() -> None:
    clock, listing = Clock(), Listing({})
    second = tried(listing, clock)
    second.went("fc-ends")
    second.went("fc-waits")

    clock.now = 31.0
    second.to_call_again()
    second.ended("fc-ends")

    assert second.to_call_again() == ["fc-waits"]


def test_listing_that_fails_tells_no_call_and_is_asked_again() -> None:
    clock, listing = Clock(), Listing(ConnectionError("no answer"))
    second = tried(listing, clock)
    second.went("fc-waits")

    clock.now = 31.0
    found = [second.to_call_again(), second.to_call_again()]
    clock.now = 34.0
    listing.listed = {}
    found += [second.to_call_again(), second.to_call_again()]

    assert found == [[], [], [], ["fc-waits"]]
    assert listing.asked == 2


def test_modal_is_asked_no_more_often_than_every_two_seconds() -> None:
    clock, listing = Clock(), Listing({})
    second = tried(listing, clock)
    second.went("fc-first")
    clock.now = 1.0
    second.went("fc-second")
    assert second_try.LOOK_SECONDS == 2

    clock.now = 30.0
    second.to_call_again()
    clock.now = 31.9
    found_meanwhile = second.to_call_again()
    asked_within_two_seconds = listing.asked
    clock.now = 32.0
    second.to_call_again()

    assert found_meanwhile == ["fc-first"]
    assert asked_within_two_seconds == 1
    assert listing.asked == 2
    assert second.to_call_again() == ["fc-second"]


def test_listing_runs_beside_and_what_it_found_is_told_at_the_next_round() -> None:
    clock, listing = Clock(), Listing({})
    put_off: list[Callable[[], object]] = []
    second = SecondTry(30.0, listing, clock, put_off.append)
    second.went("fc-waits")

    clock.now = 30.0
    while_it_runs = [second.to_call_again(), second.to_call_again()]
    asked_while_it_runs = listing.asked
    (work,) = put_off
    work()

    assert (while_it_runs, asked_while_it_runs) == ([[], []], 0)
    assert second.to_call_again() == ["fc-waits"]


class Call:
    def __init__(self, result: object) -> None:
        self.result = result
        self.cancelled = 0

    def get(self, timeout: float) -> object:
        if isinstance(self.result, Exception):
            raise self.result
        return self.result

    def cancel(self) -> None:
        self.cancelled += 1


def test_chunk_that_is_out_passes_on_its_result_and_tells_its_end_once_it_has_one() -> (
    None
):
    ended: list[str] = []
    waits, done = Call(TimeoutError()), Call([1, 2])
    out = ChunkOut(waits, lambda: ended.append("ended"))

    with pytest.raises(TimeoutError):
        out.get(timeout=0)
    still_out = list(ended)
    out.call = done

    assert out.get(timeout=0) == [1, 2]
    assert (still_out, ended) == ([], ["ended"])
    out.cancel()
    assert (waits.cancelled, done.cancelled) == (0, 1)


class CallOfAChunk:
    def __init__(self, worker: "WorkersInRegionsAndOut", start: int, on: str) -> None:
        self.worker = worker
        self.start = start
        self.on = on
        self.object_id = f"fc-{len(worker.calls) + 1}"
        self.went = worker.clock.now
        self.rounds_left = worker.rounds
        self.cancelled = False

    @property
    def taken(self) -> bool:
        waited = self.worker.clock.now - self.went
        if self.on == ANYWHERE:
            return waited >= self.worker.taken_anywhere_after
        return waited >= self.worker.taken_in_regions_after(self.start)

    def get(self, timeout: float) -> object:
        self.worker.asked += 1
        assert self.worker.asked < ROUNDS_AT_MOST, "The job does not end"
        if self is self.worker.running()[0]:
            self.worker.clock.now += self.worker.seconds_a_round
        if not self.taken or self.rounds_left:
            self.rounds_left -= 1 if self.taken else 0
            raise TimeoutError
        self.worker.done.append(self)
        return [self.start, self.start + 1]

    def cancel(self) -> None:
        self.cancelled = True


class Variant:
    def __init__(self, worker: "WorkersInRegionsAndOut", options: dict) -> None:
        self.worker = worker
        self.options = options
        self.object_id = IN_REGIONS if options.get("region") else ANYWHERE

    def spawn(self, *arguments: Any, **more: Any) -> CallOfAChunk:
        call = CallOfAChunk(self.worker, arguments[2], self.object_id)
        self.worker.calls.append(call)
        return call


class WorkersInRegionsAndOut:
    """A worker function of which a call in regions is taken after some seconds, or never."""

    object_id = ANYWHERE

    def __init__(
        self,
        clock: Clock,
        taken_in_regions_after: Callable[[int], float],
        rounds: int = 2,
        seconds_a_round: float = 1.0,
        listing: Exception | None = None,
        taken_anywhere_after: float = 0.0,
    ) -> None:
        self.clock = clock
        self.taken_anywhere_after = taken_anywhere_after
        self.taken_in_regions_after = taken_in_regions_after
        self.rounds = rounds
        self.seconds_a_round = seconds_a_round
        self.listing = listing
        self.calls: list[CallOfAChunk] = []
        self.done: list[CallOfAChunk] = []
        self.asked = 0
        self.asked_for: list[dict] = []
        self.asked_of_modal: list[str] = []

    def with_options(self, **options: Any) -> Variant:
        self.asked_for.append(options)
        return Variant(self, options)

    def spawn(self, *arguments: Any, **more: Any) -> CallOfAChunk:
        return Variant(self, {}).spawn(*arguments, **more)

    def running(self) -> list[CallOfAChunk]:
        return [
            call for call in self.calls if call not in self.done and not call.cancelled
        ]

    def listed(self, function_id: str, calls: int) -> dict[str, set[str]]:
        self.asked_of_modal.append(function_id)
        if self.listing:
            raise self.listing
        return {
            call.object_id: {f"ta-of-{call.object_id}"}
            for call in self.calls
            if call.on == function_id and call.taken
        }

    def went(self, on: str) -> list[int]:
        return [call.start for call in self.calls if call.on == on]


NEVER = float("inf")


@pytest.fixture
def storage(tmp_path: Path) -> LocalFolderStorage:
    return LocalFolderStorage(tmp_path / "storage")


@pytest.fixture(autouse=True)
def rounds_without_a_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chunk_calls, "POLL_SECONDS", 0)
    monkeypatch.setattr(modal_containers, "LOOK_SECONDS", 0)
    monkeypatch.setattr(chunk_start, "LOOK_SECONDS", 0)


def rendered(
    storage: LocalFolderStorage,
    worker: WorkersInRegionsAndOut,
    spec: JobSpec = SPEC,
    gpu: str | None = None,
    **settings: Any,
) -> tuple[list[object], list[str]]:
    stopped: list[str] = []
    results = render_on_workers(
        storage,
        "job-a",
        gpu,
        spec,
        spec.chunks(),
        tasks={"5.2.5": worker},
        clock=worker.clock,
        containers_listed=worker.listed,
        stop_worker=stopped.append,
        **settings,
    )
    return results, stopped


def lines_of(written: str) -> list[str]:
    start = re.compile(r"\S+ berd job job-a: ")
    return [start.sub("", line) for line in written.splitlines() if start.match(line)]


def test_workers_of_a_job_without_a_gpu_are_asked_for_in_the_us_and_europe(
    storage: LocalFolderStorage,
) -> None:
    worker = WorkersInRegionsAndOut(Clock(), lambda start: 3.0)

    results, _ = rendered(storage, worker)

    assert WORKER_REGIONS == ("us", "eu")
    assert results == [[1, 2], [3, 4]]
    assert worker.asked_for == [{"gpu": None, "volumes": {}, "region": ["us", "eu"]}]
    assert worker.went(IN_REGIONS) == [1, 3]
    assert worker.went(ANYWHERE) == []


def test_workers_of_a_job_with_a_gpu_are_asked_for_in_no_region_and_called_once(
    storage: LocalFolderStorage,
) -> None:
    worker = WorkersInRegionsAndOut(
        Clock(), lambda start: NEVER, taken_anywhere_after=90.0
    )

    results, _ = rendered(storage, worker, gpu=GPU)

    assert results == [[1, 2], [3, 4]]
    assert worker.clock.now >= 90
    assert worker.asked_for == [{"gpu": GPU, "volumes": {}}]
    assert worker.went(ANYWHERE) == [1, 3]
    assert [call for call in worker.calls if call.cancelled] == []


def test_chunk_no_worker_took_in_its_regions_is_called_again_with_no_region(
    storage: LocalFolderStorage, capsys: pytest.CaptureFixture[str]
) -> None:
    worker = WorkersInRegionsAndOut(
        Clock(), lambda start: NEVER if start == 3 else 2.0, rounds=60
    )

    results, stopped = rendered(storage, worker)

    first, waited, again = worker.calls
    assert SECOND_TRY_SECONDS == 30
    assert results == [[1, 2], [3, 4]]
    assert [(call.start, call.on) for call in worker.calls] == [
        (1, IN_REGIONS),
        (3, IN_REGIONS),
        (3, ANYWHERE),
    ]
    assert (first.cancelled, waited.cancelled, again.cancelled) == (False, True, False)
    assert 30 <= again.went - waited.went < 30 + 2 * second_try.LOOK_SECONDS
    assert worker.asked_for == [{"gpu": None, "volumes": {}, "region": ["us", "eu"]}]
    assert sorted(stopped) == ["ta-of-fc-1", "ta-of-fc-3"]
    told = lines_of(capsys.readouterr().out)
    said = (
        "frames 3 to 4: no worker took the chunk within 30 seconds in us or eu, "
        "so it is called again with no region"
    )
    assert told.count(said) == 1
    assert told[told.index(said) + 1 :][:2] == [
        "frames 3 to 4: the job process starts the call of the chunk",
        "frames 3 to 4: the call of the chunk is started, fc-3",
    ]


def test_chunk_that_is_called_again_with_no_region_asks_for_the_memory_of_its_frames(
    storage: LocalFolderStorage,
) -> None:
    worker = WorkersInRegionsAndOut(
        Clock(), lambda start: NEVER if start == 3 else 2.0, rounds=60
    )

    rendered(storage, worker, frame_size=lambda: (4096, 3072))

    assert worker.asked_for == [
        {"gpu": None, "volumes": {}, "region": ["us", "eu"], "memory": 12396},
        {"gpu": None, "volumes": {}, "memory": 12396},
    ]
    assert [(call.start, call.on) for call in worker.calls] == [
        (1, IN_REGIONS),
        (3, IN_REGIONS),
        (3, ANYWHERE),
    ]


def test_free_container_is_stopped_while_a_chunk_of_the_second_try_still_renders(
    storage: LocalFolderStorage,
) -> None:
    worker = WorkersInRegionsAndOut(
        Clock(), lambda start: NEVER if start == 3 else 2.0, rounds=60
    )
    still_rendering: dict[str, int] = {}

    def stop(container: str) -> None:
        still_rendering[container] = len(worker.running())

    render_on_workers(
        storage,
        "job-a",
        None,
        SPEC,
        SPEC.chunks(),
        tasks={"5.2.5": worker},
        clock=worker.clock,
        containers_listed=worker.listed,
        stop_worker=stop,
    )

    assert still_rendering == {"ta-of-fc-1": 1, "ta-of-fc-3": 0}


def test_chunk_a_worker_took_is_not_called_again_however_long_it_renders(
    storage: LocalFolderStorage,
) -> None:
    worker = WorkersInRegionsAndOut(Clock(), lambda start: 29.0, rounds=500)

    results, _ = rendered(storage, worker)

    assert results == [[1, 2], [3, 4]]
    assert worker.clock.now > 500
    assert worker.went(IN_REGIONS) == [1, 3]
    assert worker.went(ANYWHERE) == []
    assert [call for call in worker.calls if call.cancelled] == []


def test_later_chunk_is_called_where_the_chunk_before_it_ended(
    storage: LocalFolderStorage,
) -> None:
    six_chunks = replace(SPEC, frame_end=12)
    worker = WorkersInRegionsAndOut(Clock(), lambda start: NEVER, rounds=3)

    results, _ = rendered(storage, worker, six_chunks)

    assert results == [[start, start + 1] for start in (1, 3, 5, 7, 9, 11)]
    assert worker.went(IN_REGIONS) == [1, 3]
    assert worker.went(ANYWHERE) == [1, 3, 5, 7, 9, 11]
    assert worker.clock.now < 2 * 30


def test_later_chunk_stays_in_the_regions_while_only_another_worker_came_from_outside(
    storage: LocalFolderStorage,
) -> None:
    six_chunks = replace(SPEC, frame_end=12)
    worker = WorkersInRegionsAndOut(
        Clock(), lambda start: NEVER if start == 3 else 1.0, rounds=20
    )

    rendered(storage, worker, six_chunks)

    assert worker.went(IN_REGIONS)[:2] == [1, 3]
    assert worker.went(ANYWHERE)[0] == 3
    assert sorted(worker.went(IN_REGIONS)[2:] + worker.went(ANYWHERE)[1:]) == [
        5,
        7,
        9,
        11,
    ]
    assert len(worker.went(IN_REGIONS)) > 2
    assert len(worker.went(ANYWHERE)) > 1


def test_chunk_is_not_called_again_while_modal_does_not_list_the_calls(
    storage: LocalFolderStorage,
) -> None:
    worker = WorkersInRegionsAndOut(
        Clock(), lambda start: 90.0, listing=ConnectionError("no answer")
    )

    results, _ = rendered(storage, worker)

    assert results == [[1, 2], [3, 4]]
    assert worker.clock.now >= 90
    assert IN_REGIONS in worker.asked_of_modal
    assert worker.went(ANYWHERE) == []


def test_seconds_a_chunk_waits_for_a_worker_in_its_regions_can_be_set(
    storage: LocalFolderStorage,
) -> None:
    worker = WorkersInRegionsAndOut(Clock(), lambda start: NEVER, rounds=3)

    rendered(storage, worker, second_try_seconds=5.0)

    waited, again = worker.calls[0], worker.calls[2]
    assert 5 <= again.went - waited.went < 5 + 2 * second_try.LOOK_SECONDS


def test_chunks_are_called_once_where_modal_lists_no_calls(
    storage: LocalFolderStorage,
) -> None:
    worker = WorkersInRegionsAndOut(Clock(), lambda start: 60.0)

    results = render_on_workers(
        storage,
        "job-a",
        None,
        SPEC,
        SPEC.chunks(),
        tasks={"5.2.5": worker},
        clock=worker.clock,
    )

    assert results == [[1, 2], [3, 4]]
    assert worker.went(IN_REGIONS) == [1, 3]
    assert worker.went(ANYWHERE) == []
