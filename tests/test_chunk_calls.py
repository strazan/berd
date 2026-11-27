from collections.abc import Callable

import pytest

from blendercloud.backends.chunk_calls import POLL_SECONDS, results_of
from blendercloud.core.job import Chunk

CHUNKS = [Chunk(1, 2), Chunk(3, 4), Chunk(5, 6), Chunk(7, 8), Chunk(9, 10)]


class Cancelled(BaseException):
    pass


class CallStandIn:
    def __init__(self, chunk: Chunk, rounds: int, fails: bool = False) -> None:
        self.chunk = chunk
        self.rounds_left = rounds
        self.fails = fails
        self.cancelled = False
        self.cancel_fails = False

    def get(self, timeout: float) -> object:
        assert timeout == 0
        if self.rounds_left:
            self.rounds_left -= 1
            raise TimeoutError
        if self.fails:
            raise RuntimeError(f"no scene for frame {self.chunk.start}")
        return list(self.chunk.frames)

    def cancel(self) -> None:
        self.cancelled = True
        if self.cancel_fails:
            raise ConnectionError("no network")


class Workers:
    def __init__(self, rounds: dict[int, int], failing: int | None = None) -> None:
        self.rounds = rounds
        self.failing = failing
        self.calls: list[CallStandIn] = []
        self.pauses: list[float] = []

    def start(self, chunk: Chunk) -> CallStandIn:
        call = CallStandIn(
            chunk, self.rounds.get(chunk.start, 0), chunk.start == self.failing
        )
        self.calls.append(call)
        return call

    def pause(self, seconds: float) -> None:
        self.pauses.append(seconds)

    def cancelled(self) -> list[int]:
        return [call.chunk.start for call in self.calls if call.cancelled]


def cancel_after(pauses: int) -> Callable[[float], None]:
    left = [pauses]

    def pause(seconds: float) -> None:
        left[0] -= 1
        if not left[0]:
            raise Cancelled

    return pause


def test_results_come_back_in_the_order_of_the_chunks_whichever_ends_first() -> None:
    workers = Workers({1: 3, 3: 0, 5: 1, 7: 2, 9: 0})

    results = results_of(workers.start, CHUNKS, 5, workers.pause)

    assert results == [[1, 2], [3, 4], [5, 6], [7, 8], [9, 10]]
    assert workers.pauses == [POLL_SECONDS] * 3
    assert workers.cancelled() == []


def test_no_more_chunks_run_at_once_than_asked() -> None:
    started_while_running: list[int] = []
    workers = Workers({1: 2, 3: 2, 5: 2, 7: 2, 9: 2})

    def start(chunk: Chunk) -> CallStandIn:
        started_while_running.append(
            sum(1 for call in workers.calls if call.rounds_left)
        )
        return workers.start(chunk)

    results = results_of(start, CHUNKS, 2, workers.pause)

    assert results == [[1, 2], [3, 4], [5, 6], [7, 8], [9, 10]]
    assert started_while_running == [0, 1, 0, 1, 0]


def test_chunk_that_failed_stops_the_others_and_no_further_chunk_starts() -> None:
    workers = Workers({1: 5, 3: 1, 5: 5}, failing=3)

    results = results_of(workers.start, CHUNKS, 3, workers.pause)

    assert [type(result) for result in results] == [
        type(None),
        RuntimeError,
        type(None),
        type(None),
        type(None),
    ]
    assert str(results[1]) == "no scene for frame 3"
    assert [call.chunk.start for call in workers.calls] == [1, 3, 5]
    assert workers.cancelled() == [1, 5]


def test_cancel_while_chunks_run_stops_them_and_passes_on() -> None:
    workers = Workers({1: 5, 3: 5, 5: 0})

    with pytest.raises(Cancelled):
        results_of(workers.start, CHUNKS[:3], 3, cancel_after(2))

    assert workers.cancelled() == [1, 3]


def test_chunk_that_cannot_be_stopped_does_not_keep_the_others_running() -> None:
    workers = Workers({1: 5, 3: 5})

    def start(chunk: Chunk) -> CallStandIn:
        call = workers.start(chunk)
        call.cancel_fails = chunk.start == 1
        return call

    with pytest.raises(Cancelled):
        results_of(start, CHUNKS[:2], 2, cancel_after(1))

    assert workers.cancelled() == [1, 3]


def test_job_without_chunks_has_no_results() -> None:
    workers = Workers({})

    assert results_of(workers.start, [], 3, workers.pause) == []
    assert workers.calls == []


def test_each_round_is_told_how_many_chunks_run_before_their_results_are_asked() -> (
    None
):
    workers = Workers({1: 2, 3: 0, 5: 1})
    running: list[int] = []

    results = results_of(
        workers.start, CHUNKS[:3], 2, workers.pause, each_round=running.append
    )

    assert results == [[1, 2], [3, 4], [5, 6]]
    assert running == [2, 2, 2]


def test_round_that_ends_the_work_stops_the_chunks_that_run() -> None:
    workers = Workers({1: 5, 3: 5})

    def enough(running: int) -> None:
        if workers.pauses:
            raise RuntimeError("The job has used what it may")

    with pytest.raises(RuntimeError, match="used what it may"):
        results_of(workers.start, CHUNKS, 2, workers.pause, each_round=enough)

    assert workers.cancelled() == [1, 3]
    assert len(workers.calls) == 2
