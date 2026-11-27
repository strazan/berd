import time
from collections import deque
from collections.abc import Callable, Iterable, Sequence
from typing import Protocol

from blendercloud.core.job import Chunk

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
    at_once: int,
    pause: Callable[[float], object] = time.sleep,
    each_round: Callable[[int], object] = lambda running: None,
) -> list[object]:
    waiting = deque(enumerate(chunks))
    running: dict[int, ChunkCall] = {}
    results: list[object] = [None] * len(chunks)
    try:
        while waiting or running:
            while waiting and len(running) < at_once:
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
            if running:
                pause(POLL_SECONDS)
        return results
    finally:
        stop(running.values())
