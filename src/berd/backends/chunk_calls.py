import time
from collections import deque
from collections.abc import Callable, Collection, Iterable, Sequence
from typing import Protocol

from berd.core.job import Chunk

POLL_SECONDS = 0.5


class ChunkCall(Protocol):
    def get(self, timeout: float) -> object: ...

    def cancel(self) -> object: ...


def stop(calls: Iterable[ChunkCall]) -> None:
    for call in calls:
        try:
            call.cancel()
        except Exception:
            continue


def results_of(
    start: Callable[[Chunk], ChunkCall],
    chunks: Sequence[Chunk],
    at_once: int | Callable[[], int],
    pause: Callable[[float], object] = time.sleep,
    each_round: Callable[[int], object] = lambda running: None,
    back: Callable[[Sequence[Chunk]], Collection[Chunk]] = lambda out: (),
) -> list[object]:
    """Hands out the chunks, as many at once as may be out, and gives their results.

    `at_once` may be asked each round. `back` is given the chunks that are out
    and names those that are to wait again: their calls are stopped, and they go
    to the front of the line in their order, until there is room for them.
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
            for index, call in list(running.items()):
                try:
                    results[index] = call.get(timeout=0)
                except TimeoutError:
                    continue
                except Exception as error:
                    del running[index]
                    results[index] = error
                    return results
                del running[index]
            if running or waiting:
                pause(POLL_SECONDS)
        return results
    finally:
        stop(running.values())
