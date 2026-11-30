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
    """

    seconds: float
    listed_by_modal: Callable[[], Mapping[str, Set[str]]]
    clock: Callable[[], float] = time.monotonic
    beside: Callable[[Callable[[], object]], object] = lambda work: work()
    catches_up: float = LIST_CATCHES_UP_SECONDS
    went_at: dict[str, float] = field(default_factory=dict, init=False)
    without_at: dict[str, float] = field(default_factory=dict, init=False)
    not_taken: set[str] = field(default_factory=set, init=False)
    looked: float | None = field(default=None, init=False)
    looking: bool = field(default=False, init=False)
    lock: threading.Lock = field(default_factory=threading.Lock, init=False)

    def went(self, call_id: str) -> None:
        with self.lock:
            self.went_at[call_id] = self.clock()

    def ended(self, call_id: str) -> None:
        with self.lock:
            self.went_at.pop(call_id, None)
            self.without_at.pop(call_id, None)
            self.not_taken.discard(call_id)

    def to_call_again(self) -> list[str]:
        """The calls two listings found without a container, each told once.

        In the order they were made.
        """
        with self.lock:
            found = sorted(
                self.not_taken, key=lambda call_id: (self.went_at[call_id], call_id)
            )
            self.not_taken = set()
            for call_id in found:
                del self.went_at[call_id]
                del self.without_at[call_id]
            now = self.clock()
            waited = {
                call_id
                for call_id, went in self.went_at.items()
                if now - went >= self.seconds
            }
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
            for call_id in waited & self.went_at.keys():
                if listed.get(call_id):
                    del self.went_at[call_id]
                    self.without_at.pop(call_id, None)
                elif call_id not in self.without_at:
                    self.without_at[call_id] = asked_at
                elif asked_at - self.without_at[call_id] >= self.catches_up:
                    self.not_taken.add(call_id)
