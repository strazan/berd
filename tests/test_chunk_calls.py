import threading
import time
from collections.abc import Callable, Iterator

import pytest

from berd.backends.chunk_calls import (
    ASKED_AT_ONCE,
    POLL_SECONDS,
    Answer,
    Together,
    answer_of,
    one_after_another,
    results_of,
    started_in_turn,
)
from berd.core.job import Chunk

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
        self.asked_on: list[threading.Thread] = []

    def get(self, timeout: float) -> object:
        assert timeout == 0
        self.asked_on.append(threading.current_thread())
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


def test_chunk_that_is_to_wait_again_is_stopped_and_handed_out_once_there_is_room() -> (
    None
):
    workers = Workers({1: 4, 3: 4, 5: 4})
    rounds: list[int] = []
    alone_for = 3

    def back(out: list[Chunk]) -> list[Chunk]:
        rounds.append(len(out))
        return [chunk for chunk in out if chunk.start != 1] if len(rounds) == 2 else []

    def may_be_out() -> int:
        return 1 if 2 <= len(rounds) < 2 + alone_for else 3

    results = results_of(
        workers.start, CHUNKS[:3], may_be_out, workers.pause, back=back
    )

    assert results == [[1, 2], [3, 4], [5, 6]]
    assert [call.chunk.start for call in workers.calls] == [1, 3, 5, 3, 5]
    assert [call.cancelled for call in workers.calls] == [
        False,
        True,
        True,
        False,
        False,
    ]
    assert rounds[:5] == [0, 3, 1, 1, 1]


def test_chunks_that_wait_again_go_out_before_those_that_never_went_out() -> None:
    workers = Workers({1: 2, 3: 2, 5: 2, 7: 2, 9: 2})
    asked: list[list[int]] = []

    def back(out: list[Chunk]) -> list[Chunk]:
        asked.append([chunk.start for chunk in out])
        return [CHUNKS[2], CHUNKS[1]] if len(asked) == 2 else []

    results = results_of(workers.start, CHUNKS, 3, workers.pause, back=back)

    assert results == [[1, 2], [3, 4], [5, 6], [7, 8], [9, 10]]
    assert [call.chunk.start for call in workers.calls] == [1, 3, 5, 3, 5, 7, 9]
    assert workers.cancelled() == [3, 5]


def test_chunk_that_is_not_out_cannot_be_sent_to_wait_again() -> None:
    workers = Workers({1: 1, 3: 1})

    results = results_of(
        workers.start, CHUNKS[:3], 2, workers.pause, back=lambda out: [CHUNKS[2]]
    )

    assert results == [[1, 2], [3, 4], [5, 6]]
    assert [call.chunk.start for call in workers.calls] == [1, 3, 5]
    assert workers.cancelled() == []


def test_number_of_chunks_that_may_be_out_is_asked_each_round() -> None:
    workers = Workers({1: 2, 3: 2, 5: 2, 7: 2, 9: 2})
    out_when_started: list[int] = []
    width = iter([1, 1, 1, 1, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3])

    def start(chunk: Chunk) -> CallStandIn:
        out_when_started.append(sum(1 for call in workers.calls if call.rounds_left))
        return workers.start(chunk)

    results = results_of(start, CHUNKS, lambda: next(width), workers.pause)

    assert results == [[1, 2], [3, 4], [5, 6], [7, 8], [9, 10]]
    assert max(out_when_started) == 2
    assert out_when_started[0] == 0


@pytest.fixture
def together() -> Iterator[Together]:
    asked = Together()
    yield asked
    asked.close()


class AnswersWhenAllAreAsked(CallStandIn):
    """A call that gives its result only while every other call is being asked too."""

    def __init__(self, chunk: Chunk, all_asked: threading.Barrier) -> None:
        super().__init__(chunk, rounds=0)
        self.all_asked = all_asked

    def get(self, timeout: float) -> object:
        self.all_asked.wait()
        return super().get(timeout)


def test_calls_asked_together_are_all_being_asked_at_the_same_time(
    together: Together,
) -> None:
    all_asked = threading.Barrier(len(CHUNKS), timeout=10)
    calls: list[AnswersWhenAllAreAsked] = []

    def start(chunk: Chunk) -> AnswersWhenAllAreAsked:
        calls.append(AnswersWhenAllAreAsked(chunk, all_asked))
        return calls[-1]

    results = results_of(start, CHUNKS, len(CHUNKS), asked=together)

    assert results == [[1, 2], [3, 4], [5, 6], [7, 8], [9, 10]]
    asked_on = {call.asked_on[0] for call in calls}
    assert len(asked_on) == len(CHUNKS)
    assert threading.current_thread() not in asked_on


def test_calls_asked_one_after_another_cannot_all_be_asked_at_the_same_time() -> None:
    all_asked = threading.Barrier(2, timeout=0.2)
    calls = [AnswersWhenAllAreAsked(chunk, all_asked) for chunk in CHUNKS[:2]]

    first, second = one_after_another(calls)

    assert isinstance(first.failure, threading.BrokenBarrierError)
    assert isinstance(second.failure, threading.BrokenBarrierError)


class TakesAWhile(CallStandIn):
    def get(self, timeout: float) -> object:
        time.sleep(0.05)
        return super().get(timeout)


def test_look_at_fifty_calls_together_takes_far_less_than_fifty_answers(
    together: Together,
) -> None:
    calls = [TakesAWhile(Chunk(frame, frame), rounds=1) for frame in range(1, 51)]
    assert len(calls) <= ASKED_AT_ONCE

    began = time.monotonic()
    answers = list(together(calls))
    took = time.monotonic() - began

    assert answers == [Answer()] * 50
    assert took < 50 * 0.05 / 3


def test_more_calls_than_are_asked_at_once_are_still_all_answered_in_their_order() -> (
    None
):
    two_at_once = Together(at_once=2)
    calls = [CallStandIn(chunk, rounds=0) for chunk in CHUNKS]

    answers = list(two_at_once(calls))
    two_at_once.close()

    assert [answer.result for answer in answers] == [
        [1, 2],
        [3, 4],
        [5, 6],
        [7, 8],
        [9, 10],
    ]
    assert len({call.asked_on[0] for call in calls}) <= 2


def test_one_call_is_asked_on_the_thread_that_hands_out(together: Together) -> None:
    workers = Workers({1: 2})

    results = results_of(workers.start, CHUNKS[:1], 3, workers.pause, asked=together)

    assert results == [[1, 2]]
    assert set(workers.calls[0].asked_on) == {threading.current_thread()}


def test_answer_of_a_call_is_nothing_yet_its_result_or_its_failure() -> None:
    renders = CallStandIn(CHUNKS[0], rounds=1)
    fails = CallStandIn(CHUNKS[1], rounds=0, fails=True)

    assert answer_of(renders) == Answer(ended=False)
    assert answer_of(renders) == Answer(ended=True, result=[1, 2])
    failed = answer_of(fails)
    assert (failed.ended, failed.result) == (True, None)
    assert str(failed.failure) == "no scene for frame 3"


def test_call_after_one_that_failed_is_not_asked_when_they_are_asked_in_turn() -> None:
    workers = Workers({1: 5, 3: 0, 5: 5}, failing=3)

    results_of(workers.start, CHUNKS, 3, workers.pause)

    first, failed, after = workers.calls
    assert (len(first.asked_on), len(failed.asked_on), len(after.asked_on)) == (1, 1, 0)


def test_failure_found_together_with_results_ends_the_work_as_one_found_in_turn(
    together: Together,
) -> None:
    in_turn, at_once = Workers({}, failing=3), Workers({}, failing=3)

    one_by_one = results_of(in_turn.start, CHUNKS, 3, in_turn.pause)
    all_at_once = results_of(at_once.start, CHUNKS, 3, at_once.pause, asked=together)

    for results in (one_by_one, all_at_once):
        assert results[0] == [1, 2]
        assert str(results[1]) == "no scene for frame 3"
        assert results[2:] == [None, None, None]
    assert [len(call.asked_on) for call in at_once.calls] == [1, 1, 1]
    assert at_once.cancelled() == [5]


def test_of_two_failures_found_together_the_first_chunk_s_is_the_one_told(
    together: Together,
) -> None:
    calls: list[CallStandIn] = []

    def start(chunk: Chunk) -> CallStandIn:
        calls.append(CallStandIn(chunk, rounds=0, fails=chunk.start in (3, 5)))
        return calls[-1]

    results = results_of(start, CHUNKS, 5, asked=together)

    assert [str(result) for result in results[:3]] == [
        "[1, 2]",
        "no scene for frame 3",
        "None",
    ]


def test_threads_that_ask_are_gone_once_they_are_closed() -> None:
    asked = Together()
    list(asked([CallStandIn(chunk, rounds=0) for chunk in CHUNKS]))
    threads = set(asked.threads._threads)
    assert threads

    asked.close()

    for thread in threads:
        thread.join(timeout=5)
    assert not any(thread.is_alive() for thread in threads)


class StartsWhenAllStart:
    """Starts a call only while the call of every other chunk is being started too."""

    def __init__(self, chunks: int) -> None:
        self.all_start = threading.Barrier(chunks, timeout=10)
        self.started_on: dict[int, threading.Thread] = {}

    def __call__(self, chunk: Chunk) -> CallStandIn:
        self.all_start.wait()
        self.started_on[chunk.start] = threading.current_thread()
        return CallStandIn(chunk, rounds=0)


def test_calls_started_together_are_all_being_started_at_the_same_time(
    together: Together,
) -> None:
    start = StartsWhenAllStart(len(CHUNKS))

    calls = together.started(start, CHUNKS)

    assert [call.chunk for call in calls] == CHUNKS
    assert len(set(start.started_on.values())) == len(CHUNKS)
    assert threading.current_thread() not in start.started_on.values()


def test_calls_started_in_turn_cannot_all_be_started_at_the_same_time() -> None:
    start = StartsWhenAllStart(2)
    start.all_start = threading.Barrier(2, timeout=0.2)

    with pytest.raises(threading.BrokenBarrierError):
        started_in_turn(start, CHUNKS[:2])


def test_calls_started_together_come_in_the_order_of_the_chunks_whichever_starts_first(
    together: Together,
) -> None:
    def start(chunk: Chunk) -> CallStandIn:
        time.sleep(0.05 if chunk.start < 5 else 0)
        return CallStandIn(chunk, rounds=0)

    calls = together.started(start, CHUNKS)

    assert [call.chunk for call in calls] == CHUNKS


def test_one_call_is_started_on_the_thread_that_hands_out(together: Together) -> None:
    started_on: list[threading.Thread] = []

    def start(chunk: Chunk) -> CallStandIn:
        started_on.append(threading.current_thread())
        return CallStandIn(chunk, rounds=0)

    (call,) = together.started(start, CHUNKS[:1])

    assert call.chunk == CHUNKS[0]
    assert started_on == [threading.current_thread()]
    assert together.started(start, []) == []


class CannotStart:
    """Starts calls, but for the chunks that begin at these frames."""

    def __init__(self, *frames: int, error: type[BaseException] = OSError) -> None:
        self.frames = frames
        self.error = error
        self.calls: list[CallStandIn] = []

    def __call__(self, chunk: Chunk) -> CallStandIn:
        if chunk.start in self.frames:
            raise self.error(f"Modal took no call for frame {chunk.start}")
        call = CallStandIn(chunk, rounds=5)
        self.calls.append(call)
        return call

    def cancelled(self) -> list[int]:
        return sorted(call.chunk.start for call in self.calls if call.cancelled)


def test_call_that_cannot_be_started_in_turn_stops_the_ones_before_it() -> None:
    start = CannotStart(5)

    with pytest.raises(OSError, match="no call for frame 5"):
        started_in_turn(start, CHUNKS)

    assert [call.chunk.start for call in start.calls] == [1, 3]
    assert start.cancelled() == [1, 3]


def test_call_that_cannot_be_started_together_with_others_stops_all_that_started(
    together: Together,
) -> None:
    start = CannotStart(5, 9)

    with pytest.raises(OSError, match="no call for frame 5"):
        together.started(start, CHUNKS)

    assert sorted(call.chunk.start for call in start.calls) == [1, 3, 7]
    assert start.cancelled() == [1, 3, 7]


@pytest.mark.parametrize("at_once", [False, True], ids=["in turn", "together"])
def test_cancel_while_calls_start_stops_the_ones_that_started(
    together: Together, at_once: bool
) -> None:
    start = CannotStart(7, error=Cancelled)
    started = together.started if at_once else started_in_turn

    with pytest.raises(Cancelled):
        started(start, CHUNKS)

    assert start.cancelled() == sorted(call.chunk.start for call in start.calls)
    assert start.cancelled()[:2] == [1, 3]


def test_round_starts_the_chunks_there_is_room_for_in_one_go() -> None:
    workers = Workers({1: 1, 3: 1, 5: 1, 7: 1, 9: 1})
    goes: list[list[int]] = []

    def started(start: Callable[[Chunk], CallStandIn], chunks: list[Chunk]) -> list:
        goes.append([chunk.start for chunk in chunks])
        return started_in_turn(start, chunks)

    results = results_of(workers.start, CHUNKS, 3, workers.pause, started=started)

    assert results == [[1, 2], [3, 4], [5, 6], [7, 8], [9, 10]]
    assert [go for go in goes if go] == [[1, 3, 5], [7, 9]]


def test_calls_started_together_are_handed_out_as_calls_started_in_turn(
    together: Together,
) -> None:
    in_turn = Workers({1: 2, 3: 0, 5: 1, 7: 2, 9: 0})
    at_once = Workers({1: 2, 3: 0, 5: 1, 7: 2, 9: 0})

    one_by_one = results_of(in_turn.start, CHUNKS, 2, in_turn.pause)
    side_by_side = results_of(
        at_once.start, CHUNKS, 2, at_once.pause, started=together.started
    )

    assert side_by_side == one_by_one == [[1, 2], [3, 4], [5, 6], [7, 8], [9, 10]]
    assert sorted(call.chunk.start for call in at_once.calls) == [1, 3, 5, 7, 9]
    assert at_once.pauses == in_turn.pauses


def test_chunk_that_cannot_be_started_stops_the_chunks_that_are_out() -> None:
    start = CannotStart(7)

    with pytest.raises(OSError, match="no call for frame 7"):
        results_of(start, CHUNKS, lambda: 2 if not start.calls else 4, lambda s: None)

    assert [call.chunk.start for call in start.calls] == [1, 3, 5]
    assert start.cancelled() == [1, 3, 5]
