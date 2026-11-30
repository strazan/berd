import time
from collections import deque
from collections.abc import Callable, Collection, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Protocol

from berd.core.job import Chunk

POLL_SECONDS = 0.5
ASKED_AT_ONCE = 64


class ChunkCall(Protocol):
    def get(self, timeout: float) -> object: ...

    def cancel(self) -> object: ...


def stop(calls: Iterable[ChunkCall]) -> None:
    for call in calls:
        try:
            call.cancel()
        except Exception:
            continue


@dataclass(frozen=True)
class Answer:
    """What a call gave when it was asked for its result: nothing yet, the result, or its failure."""

    ended: bool = False
    result: object = None
    failure: Exception | None = None


def answer_of(call: ChunkCall) -> Answer:
    try:
        return Answer(ended=True, result=call.get(timeout=0))
    except TimeoutError:
        return Answer()
    except Exception as error:
        return Answer(ended=True, failure=error)


def one_after_another(calls: Sequence[ChunkCall]) -> Iterable[Answer]:
    """Asks each call when its answer is taken, so none is asked after one that failed."""
    return map(answer_of, calls)


class Together:
    """Asks the calls at the same time, so a look takes as long as one answer and not as all.

    Modal answers for one call in a few tenths of a second. Asked one after the
    other, fifty calls take as many times that, and a worker that has ended
    its chunk waits that long for its next one.

    Each call is asked on a thread of its own, up to `at_once` of them. What a
    call does when it gives its result runs on that thread.
    """

    def __init__(self, at_once: int = ASKED_AT_ONCE) -> None:
        self.threads = ThreadPoolExecutor(
            max_workers=at_once, thread_name_prefix="asks"
        )

    def __call__(self, calls: Sequence[ChunkCall]) -> Iterable[Answer]:
        if len(calls) < 2:
            return one_after_another(calls)
        return list(self.threads.map(answer_of, calls))

    def close(self) -> None:
        self.threads.shutdown(wait=False, cancel_futures=True)


def results_of(
    start: Callable[[Chunk], ChunkCall],
    chunks: Sequence[Chunk],
    at_once: int | Callable[[], int],
    pause: Callable[[float], object] = time.sleep,
    each_round: Callable[[int], object] = lambda running: None,
    back: Callable[[Sequence[Chunk]], Collection[Chunk]] = lambda out: (),
    asked: Callable[[Sequence[ChunkCall]], Iterable[Answer]] = one_after_another,
) -> list[object]:
    """Hands out the chunks, as many at once as may be out, and gives their results.

    `at_once` may be asked each round. `back` is given the chunks that are out
    and names those that are to wait again: their calls are stopped, and they go
    to the front of the line in their order, until there is room for them.
    `asked` gives what the calls that are out say now, in their order.
    """
    may_be_out = at_once if callable(at_once) else lambda: at_once
    waiting = deque(enumerate(chunks))
    running: dict[int, ChunkCall] = {}
    results: list[object] = [None] * len(chunks)
    try:
        while waiting or running:
            to_wait_again = set(back([chunks[index] for index in running]))
            for index in sorted(running, reverse=True):
                if chunks[index] in to_wait_again:
                    stop([running.pop(index)])
                    waiting.appendleft((index, chunks[index]))
            while waiting and len(running) < may_be_out():
                index, chunk = waiting.popleft()
                running[index] = start(chunk)
            each_round(len(running))
            out = list(running)
            answers = asked([running[index] for index in out])
            for index, answer in zip(out, answers, strict=True):
                if not answer.ended:
                    continue
                del running[index]
                if answer.failure is not None:
                    results[index] = answer.failure
                    return results
                results[index] = answer.result
            if running or waiting:
                pause(POLL_SECONDS)
        return results
    finally:
        stop(running.values())
