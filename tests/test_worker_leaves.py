import threading
from collections.abc import Callable
from dataclasses import dataclass, field

import pytest

from berd.backends import worker_leaves
from berd.backends.worker_leaves import (
    LEAVES_AFTER_SECONDS,
    WORKER_LEAVES,
    LeavesAfterItsJob,
    beside_the_calls,
    end_this_process,
)


class WaitsUntilFired:
    """Stands in for a timer: the test fires it, and sees whether it was cancelled."""

    def __init__(self, seconds: float, work: Callable[[], object]) -> None:
        self.seconds = seconds
        self.work = work
        self.started = False
        self.cancelled = False

    def start(self) -> None:
        self.started = True

    def cancel(self) -> None:
        self.cancelled = True

    def fire(self) -> None:
        self.work()


@dataclass
class AWorker:
    ended: bool = False
    waits: list[WaitsUntilFired] = field(default_factory=list)
    left: list[str] = field(default_factory=list)
    told: list[str] = field(default_factory=list)
    looks: int = 0

    def wait(self, seconds: float, work: Callable[[], object]) -> WaitsUntilFired:
        self.waits.append(WaitsUntilFired(seconds, work))
        return self.waits[-1]

    def has_ended(self) -> bool:
        self.looks += 1
        return self.ended

    def leaves(self) -> LeavesAfterItsJob:
        return LeavesAfterItsJob(
            leave=lambda: self.left.append("left"), seconds=2.0, wait=self.wait
        )


def test_worker_whose_job_has_ended_leaves_two_seconds_after_its_call() -> None:
    worker = AWorker(ended=True)
    leaves = worker.leaves()

    leaves.call_came()
    leaves.call_ended(worker.has_ended, worker.told.append)

    [wait] = worker.waits
    assert (wait.seconds, wait.started) == (2.0, True)
    assert (worker.left, worker.looks) == ([], 0)
    wait.fire()
    assert worker.left == ["left"]
    assert worker.told == [WORKER_LEAVES]


def test_worker_whose_job_has_not_ended_stays() -> None:
    worker = AWorker(ended=False)
    leaves = worker.leaves()

    leaves.call_ended(worker.has_ended, worker.told.append)
    worker.waits[0].fire()

    assert (worker.left, worker.told, worker.looks) == ([], [], 1)


def test_worker_that_a_call_came_to_since_stays_and_does_not_look() -> None:
    worker = AWorker(ended=True)
    leaves = worker.leaves()
    leaves.call_ended(worker.has_ended, worker.told.append)

    leaves.call_came()

    [wait] = worker.waits
    assert wait.cancelled
    wait.fire()
    assert (worker.left, worker.looks) == ([], 0)


def test_worker_counts_its_two_seconds_from_its_last_call() -> None:
    worker = AWorker(ended=True)
    leaves = worker.leaves()
    leaves.call_ended(worker.has_ended, worker.told.append)
    leaves.call_came()

    leaves.call_ended(worker.has_ended, worker.told.append)

    first, last = worker.waits
    assert (first.cancelled, last.cancelled) == (True, False)
    first.fire()
    assert worker.left == []
    last.fire()
    assert worker.left == ["left"]


def test_worker_looks_once_for_a_call_that_ended() -> None:
    worker = AWorker(ended=False)
    leaves = worker.leaves()
    leaves.call_ended(worker.has_ended, worker.told.append)
    [wait] = worker.waits
    wait.fire()
    worker.ended = True

    wait.fire()

    assert (worker.left, worker.looks) == ([], 1)


def test_worker_that_cannot_look_for_the_end_of_its_job_stays() -> None:
    worker = AWorker()
    leaves = worker.leaves()

    def storage_is_away() -> bool:
        raise OSError("the mount does not answer")

    leaves.call_ended(storage_is_away, worker.told.append)
    worker.waits[0].fire()

    assert (worker.left, worker.told) == ([], [])


@pytest.mark.parametrize("ended", [False, True])
def test_call_that_comes_while_the_worker_looks_waits_for_the_look_and_keeps_the_worker(
    ended: bool,
) -> None:
    worker = AWorker()
    leaves = worker.leaves()
    looking, looked = threading.Event(), threading.Event()
    order: list[str] = []

    def a_slow_look() -> bool:
        looking.set()
        looked.wait(5)
        order.append("looked")
        return ended

    def a_call_comes() -> None:
        leaves.call_came()
        order.append("the call came")

    leaves.call_ended(a_slow_look, worker.told.append)
    look = threading.Thread(target=worker.waits[0].fire)
    look.start()
    assert looking.wait(5)
    call = threading.Thread(target=a_call_comes)
    call.start()
    call.join(0.2)
    assert order == []

    looked.set()
    look.join(5)
    call.join(5)

    assert order == ["looked", "the call came"]
    assert (worker.left, worker.told) == ([], [])


def test_worker_waits_beside_its_calls_on_a_thread_that_keeps_no_process() -> None:
    done = threading.Event()

    wait = beside_the_calls(0.01, done.set)

    assert isinstance(wait, threading.Timer)
    assert wait.daemon
    assert wait.interval == 0.01
    wait.start()
    assert done.wait(5)


def test_worker_leaves_by_ending_its_process_with_no_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ended_with: list[int] = []
    monkeypatch.setattr(worker_leaves.os, "_exit", ended_with.append)

    end_this_process()

    assert ended_with == [0]


def test_worker_waits_two_seconds_and_ends_its_process_unless_told_otherwise() -> None:
    leaves = LeavesAfterItsJob()

    assert LEAVES_AFTER_SECONDS == 2.0
    assert (leaves.seconds, leaves.leave, leaves.wait) == (
        2.0,
        end_this_process,
        beside_the_calls,
    )
