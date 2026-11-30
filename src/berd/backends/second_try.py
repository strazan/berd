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
    """A call that is out: since when, and the first and the last listing that named no container."""

    since: float
    without_at: float | None = None
    still_without_at: float = 0.0

    def listed_without(self, at: float) -> None:
        if self.without_at is None:
            self.without_at = at
        self.still_without_at = at

    def forget_the_listings(self) -> None:
        self.without_at = None

    def without_for(self) -> float:
        """How far apart the first and the last listing without a container are."""
        if self.without_at is None:
            return 0.0
        return self.still_without_at - self.without_at


@dataclass(frozen=True)
class MoreWait:
    """Of one way: more of its calls wait for a container than containers have come."""

    waiting: int
    came: int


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

    With `sooner`, a call waits only that long where the way it was asked for
    is not coming: where a listing shows more calls of that way without a
    container than containers that came for its calls. Both numbers are of the
    calls `went` was told, by what Modal lists for them. For such a call the
    listings begin before the `sooner` seconds are over, so that the second
    one is read by then and the call is found when it has waited them. Where
    as many containers came as calls wait, or more, those workers take the
    waiting chunks when their own are done, and a call waits its `seconds`
    and its two listings after them, as without `sooner`.
    """

    seconds: float
    listed_by_modal: Callable[[], Mapping[str, Set[str]]]
    clock: Callable[[], float] = time.monotonic
    beside: Callable[[Callable[[], object]], object] = lambda work: work()
    catches_up: float = LIST_CATCHES_UP_SECONDS
    came: Callable[[], float | None] = lambda: None
    sooner: float | None = None
    waiting: dict[str, Waiting] = field(default_factory=dict, init=False)
    ways: dict[str, int] = field(default_factory=dict, init=False)
    more_wait: dict[int, MoreWait] = field(default_factory=dict, init=False)
    found_sooner: dict[str, MoreWait] = field(default_factory=dict, init=False)
    looked: float | None = field(default=None, init=False)
    looking: bool = field(default=False, init=False)
    lock: threading.Lock = field(default_factory=threading.Lock, init=False)

    def went(self, call_id: str, way: int = 0) -> None:
        with self.lock:
            self.waiting[call_id] = Waiting(self.clock())
            self.ways[call_id] = way

    def ended(self, call_id: str) -> None:
        with self.lock:
            self.waiting.pop(call_id, None)

    def waits_again(self, call_id: str) -> None:
        """A call that was found and was not called again waits its seconds once more."""
        with self.lock:
            self.waiting[call_id] = Waiting(self.clock())

    def waited_sooner(self, call_id: str) -> MoreWait | None:
        """Why a call that was found had waited only the `sooner` seconds, if it had."""
        with self.lock:
            return self.found_sooner.pop(call_id, None)

    def waits_sooner(self, call_id: str) -> bool:
        return self.sooner is not None and self.ways[call_id] in self.more_wait

    @property
    def ahead(self) -> float:
        return self.catches_up + LOOK_SECONDS

    def to_call_again(self) -> list[str]:
        """The calls two listings found without a container, each told once.

        In the order they were made. A call is told only while it has waited
        its seconds since the last worker came.
        """
        came = self.came()
        with self.lock:
            now = self.clock()
            nobody_came_since = -math.inf if came is None else came
            least = self.seconds if self.sooner is None else self.sooner
            looked_at_after = least if self.sooner is None else least - self.ahead
            waited_for = {
                call_id: now - max(waits.since, nobody_came_since)
                for call_id, waits in self.waiting.items()
            }
            looked_at = {
                call_id
                for call_id, seconds in waited_for.items()
                if seconds >= looked_at_after
            }
            for call_id, waits in self.waiting.items():
                if call_id not in looked_at:
                    waits.forget_the_listings()
            found = sorted(
                (
                    call_id
                    for call_id in looked_at
                    if waited_for[call_id] >= least
                    and self.waiting[call_id].without_for() >= self.catches_up
                ),
                key=lambda call_id: (self.waiting[call_id].since, call_id),
            )
            for call_id in found:
                if self.waits_sooner(call_id):
                    self.found_sooner[call_id] = self.more_wait[self.ways[call_id]]
                del self.waiting[call_id]
            waited = looked_at - set(found)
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
            self.more_wait = self.where_more_wait(listed)
            for call_id in waited & self.waiting.keys():
                waits = self.waiting[call_id]
                before_its_seconds = asked_at - waits.since < self.seconds
                if listed.get(call_id):
                    del self.waiting[call_id]
                elif before_its_seconds and not self.waits_sooner(call_id):
                    waits.forget_the_listings()
                else:
                    waits.listed_without(asked_at)

    def where_more_wait(self, listed: Mapping[str, Set[str]]) -> dict[int, MoreWait]:
        """The ways of which more calls wait than containers came, by this listing."""
        came: dict[int, set[str]] = {}
        waiting: dict[int, int] = {}
        for call_id, way in self.ways.items():
            containers = listed.get(call_id)
            if containers:
                came.setdefault(way, set()).update(containers)
            elif call_id in self.waiting:
                waiting[way] = waiting.get(way, 0) + 1
        return {
            way: MoreWait(waits, len(came.get(way, ())))
            for way, waits in waiting.items()
            if waits > len(came.get(way, ()))
        }
