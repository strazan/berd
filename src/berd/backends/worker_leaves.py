"""A worker container ends itself once its job has ended and no call comes."""

import os
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

LEAVES_AFTER_SECONDS = 2.0
WORKER_LEAVES = (
    "the job has ended and no call came since, so this worker container ends itself"
)


class Wait(Protocol):
    def start(self) -> object: ...

    def cancel(self) -> object: ...


def beside_the_calls(seconds: float, work: Callable[[], object]) -> Wait:
    wait = threading.Timer(seconds, work)
    wait.daemon = True
    return wait


def end_this_process() -> None:
    os._exit(0)


@dataclass
class LeavesAfterItsJob:
    """Ends the container of a worker once its job has ended and no call comes.

    Modal keeps a container for a while after its last call and bills it: 37
    seconds in a trial of 30 November 2026, where 2 were asked for. While a job
    runs, its job process stops the containers that have nothing left to do. A
    container that takes a call after the job has ended has no job process
    left: a call that was cancelled while it waited stays with Modal, and
    Modal starts a container for it.

    `call_came` is told when a call starts, `call_ended` when it ends, with how
    to look whether the job has ended. `seconds` later, if no call came since,
    the look is made, and if it says the job has ended the container is left:
    its process ends, which took it off Modal's list 4 seconds after its last
    call in that trial. A call that ended any other way leaves the container
    as it is: only the look decides.

    A call that comes while the look is made waits for it and keeps the
    container. This is for a worker of the job's own function, which no call
    of another job reaches.
    """

    leave: Callable[[], object] = end_this_process
    seconds: float = LEAVES_AFTER_SECONDS
    wait: Callable[[float, Callable[[], object]], Wait] = beside_the_calls
    waiting: list[Wait] = field(default_factory=list, init=False)
    calls: int = field(default=0, init=False)
    noting: threading.Lock = field(default_factory=threading.Lock, init=False)
    looking: threading.Lock = field(default_factory=threading.Lock, init=False)

    def call_came(self) -> None:
        with self.noting:
            self.calls += 1
            self.wait_no_more()
        with self.looking:
            pass

    def call_ended(
        self, has_ended: Callable[[], bool], tell: Callable[[str], object]
    ) -> None:
        with self.noting:
            wait = self.wait(
                self.seconds, lambda: self.leave_if_over(wait, has_ended, tell)
            )
            self.waiting.append(wait)
            wait.start()

    def wait_no_more(self) -> None:
        for wait in self.waiting:
            wait.cancel()
        self.waiting.clear()

    def leave_if_over(
        self, wait: Wait, has_ended: Callable[[], bool], tell: Callable[[str], object]
    ) -> None:
        with self.looking:
            with self.noting:
                if wait not in self.waiting:
                    return
                self.waiting.clear()
                calls = self.calls
            try:
                over = has_ended()
            except Exception:
                return
            with self.noting:
                if over and self.calls == calls:
                    tell(WORKER_LEAVES)
                    self.leave()
