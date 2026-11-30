import math
import threading
import time
from collections.abc import Callable, Mapping, Set
from dataclasses import dataclass, field

from berd.backends.chunk_calls import ChunkCall
from berd.backends.modal_regions import LIST_CATCHES_UP_SECONDS

LOOK_SECONDS = 2.0


@dataclass
class ChunkOut:
    """The call of a chunk, which can be made again and tells when it has ended."""

    call: ChunkCall
    ended: Callable[[], object]
    results: list[object] = field(default_factory=list, init=False)
    failures: list[Exception] = field(default_factory=list, init=False)

    def get(self, timeout: float) -> object:
        if self.failures:
            raise self.failures.pop()
        result = self.results.pop() if self.results else self.call.get(timeout=timeout)
        self.ended()
        return result

    def has_ended(self) -> bool:
        """Asks the call for its result now, and keeps what it gave for `get`."""
        if self.results or self.failures:
            return True
        try:
            self.results.append(self.call.get(timeout=0))
        except TimeoutError:
            return False
        except Exception as error:
            self.failures.append(error)
        return True

    def cancel(self) -> object:
        return self.call.cancel()


@dataclass
class Waiting:
    """A call that is out: since when, and when a listing first named no container."""

    since: float
    without_at: float | None = None


@dataclass
class SecondTry:
    """Finds the calls of chunks that no worker has taken after some seconds.

    A call that was made in regions waits for a machine there. Whether a
    container has taken it is what Modal lists for the call, and nothing a
    worker wrote. A listing that fails finds nothing, so nothing is called
    again on a guess.

    Modal's list names the container of a call some seconds after the
    container took it. So one listing without a container is not enough: a
    call is found only when a second listing, read at least `catches_up`
    seconds after the first, names none either. A call a worker took within
    the seconds is then never found.

    The seconds count from the call, and from when a new worker last came to
    the job, which `came` tells: while workers still come, the regions do not
    hold the job up, and a call that waits is about to be taken by one of
    them. A listing from before a worker came counts for nothing.
    """

    seconds: float
    listed_by_modal: Callable[[], Mapping[str, Set[str]]]
    clock: Callable[[], float] = time.monotonic
    beside: Callable[[Callable[[], object]], object] = lambda work: work()
    catches_up: float = LIST_CATCHES_UP_SECONDS
    came: Callable[[], float | None] = lambda: None
    waiting: dict[str, Waiting] = field(default_factory=dict, init=False)
    not_taken: set[str] = field(default_factory=set, init=False)
    looked: float | None = field(default=None, init=False)
    looking: bool = field(default=False, init=False)
    lock: threading.Lock = field(default_factory=threading.Lock, init=False)

    def went(self, call_id: str) -> None:
        with self.lock:
            self.waiting[call_id] = Waiting(self.clock())

    def ended(self, call_id: str) -> None:
        with self.lock:
            self.waiting.pop(call_id, None)
            self.not_taken.discard(call_id)

    def waits_again(self, call_id: str) -> None:
        """A call that was found and was not called again waits its seconds once more."""
        self.went(call_id)

    def to_call_again(self) -> list[str]:
        """The calls two listings found without a container, each told once.

        In the order they were made. A call is told only while it has waited
        its seconds since the last worker came.
        """
        came = self.came()
        with self.lock:
            now = self.clock()
            nobody_came_since = -math.inf if came is None else came
            due = {
                call_id
                for call_id, waits in self.waiting.items()
                if now - max(waits.since, nobody_came_since) >= self.seconds
            }
            for call_id, waits in self.waiting.items():
                if call_id not in due:
                    waits.without_at = None
            found = sorted(
                self.not_taken & due,
                key=lambda call_id: (self.waiting[call_id].since, call_id),
            )
            self.not_taken = set()
            for call_id in found:
                del self.waiting[call_id]
            waited = due - set(found)
            due = self.looked is None or now - self.looked >= LOOK_SECONDS
            look = bool(waited) and due and not self.looking
            if look:
                self.looked = now
                self.looking = True
        if look:
            self.beside(lambda: self.look(waited, now))
        return found

    def look(self, waited: Set[str], asked_at: float) -> None:
        try:
            listed = self.listed_by_modal()
        except Exception:
            listed = None
        with self.lock:
            self.looking = False
            if listed is None:
                return
            for call_id in waited & self.waiting.keys():
                waits = self.waiting[call_id]
                if listed.get(call_id):
                    del self.waiting[call_id]
                elif waits.without_at is None:
                    waits.without_at = asked_at
                elif asked_at - waits.without_at >= self.catches_up:
                    self.not_taken.add(call_id)
