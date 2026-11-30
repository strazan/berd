import math
import threading
import time
from collections.abc import Callable, Mapping, Sequence, Set
from dataclasses import dataclass, field

from berd.backends.chunk_calls import ChunkCall, stop
from berd.backends.modal_regions import LIST_CATCHES_UP_SECONDS

LOOK_SECONDS = 2.0


@dataclass(frozen=True)
class CallOut:
    """A call the job process made for a chunk.

    `id` is the id Modal gave the call, `way` which of the ways of the job it
    was asked for with, as a place in their list, and `call` what is asked for
    its result and cancelled.
    """

    id: str
    way: int
    call: ChunkCall


@dataclass
class ChunkOut:
    """The calls of a chunk that are out, which tell when the chunk has ended.

    A chunk is out with one call. `calls` can hold several: the chunk has
    ended when one of them gives its result, and `ended` is told which. A
    call is made again by putting another in its place in `calls`.

    A call that fails while the chunk is out with others is out no longer,
    and `left_to_the_others` is told of it. The chunk has failed when the
    last of its calls has: `gone` has the calls that failed with their
    failures, in that order, and `failure_of` makes the failure of the chunk
    of them. Of one call that is its own failure.
    """

    calls: list[CallOut]
    ended: Callable[[CallOut], object]
    left_to_the_others: Callable[[CallOut, Exception], object] = lambda call, failure: (
        None
    )
    failure_of: Callable[[Sequence[tuple[CallOut, Exception]]], Exception] = (
        lambda gone: gone[-1][1]
    )
    results: list[tuple[object, CallOut]] = field(default_factory=list, init=False)
    failures: list[Exception] = field(default_factory=list, init=False)
    gone: list[tuple[CallOut, Exception]] = field(default_factory=list, init=False)

    def get(self, timeout: float) -> object:
        if self.failures:
            raise self.failures.pop()
        result, of = self.results.pop() if self.results else self.first(timeout)
        self.ended(of)
        return result

    def first(self, timeout: float) -> tuple[object, CallOut]:
        """The result of the first call that has one, in the order they went out, and that call.

        A call that has failed leaves the chunk to the calls it is still out
        with. The last call that fails is the failure of the chunk, as it is
        of a chunk with one call.
        """
        for out in list(self.calls):
            try:
                return out.call.get(timeout=timeout), out
            except TimeoutError:
                continue
            except Exception as failure:
                self.gone.append((out, failure))
                others = [other for other in self.calls if other is not out]
                if others:
                    self.calls = others
                    self.left_to_the_others(out, failure)
                    continue
                of_the_chunk = self.failure_of(self.gone)
                if of_the_chunk is failure:
                    raise
                raise of_the_chunk from failure
        raise TimeoutError

    def has_ended(self) -> bool:
        """Asks the calls for a result now, and keeps what one gave for `get`."""
        if self.results or self.failures:
            return True
        try:
            self.results.append(self.first(0))
        except TimeoutError:
            return False
        except Exception as error:
            self.failures.append(error)
        return True

    def cancel(self) -> None:
        stop(out.call for out in self.calls)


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
