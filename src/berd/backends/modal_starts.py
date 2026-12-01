import threading
import time
from collections.abc import Callable, Collection, Mapping, Sequence, Set
from dataclasses import dataclass, field

from modal._utils.async_utils import synchronizer
from modal.client import _Client
from modal_proto import api_pb2

from berd.backends.modal_containers import at_once

LOOK_SECONDS = 4.0
LATER_LOOK_SECONDS = 15.0
NOTHING_NEW_SECONDS = 60.0
ASKED_AFTER_ITS_END_SECONDS = 30.0
CALLS_LISTED_AT_MOST = 1000
NOT_LISTED = "Modal did not list the starts of the calls, so the count takes them from the workers' marks:"


@dataclass(frozen=True)
class ListedStart:
    """What Modal lists of a call that a container has.

    `after_the_call` is how many seconds after the call was made the container
    started on it, by Modal's own two times, and None where Modal gives none.
    """

    containers: Set[str]
    after_the_call: float | None = None


def seconds_of(stamp: object) -> float | None:
    """A time Modal gives, in seconds, or None where it gives none."""
    whole, parts = getattr(stamp, "seconds", 0), getattr(stamp, "nanos", 0)
    return whole + parts / 1e9 if whole else None


def listed_starts(inputs: object) -> dict[str, ListedStart]:
    """The calls of Modal's list that a container has, each with its containers and its soonest start."""
    starts: dict[str, ListedStart] = {}
    for listed in inputs:
        if not listed.container_id:
            continue
        called, started = seconds_of(listed.enqueued_at), seconds_of(listed.started_at)
        after = None if called is None or started is None else started - called
        before = starts.get(listed.function_call_id, ListedStart(frozenset()))
        both = [one for one in (before.after_the_call, after) if one is not None]
        starts[listed.function_call_id] = ListedStart(
            before.containers | {listed.container_id}, min(both, default=None)
        )
    return starts


@synchronizer.create_blocking
async def starts_of_calls(function_id: str, calls: int) -> dict[str, ListedStart]:
    """What Modal lists for the last calls of a function: when a container started on each.

    It is the request `containers_of_calls` makes, read for Modal's own times.
    """
    client = await _Client.from_env()
    answer = await client._stub.FunctionCallFetch(
        api_pb2.FunctionCallFetchRequest(
            function_id=function_id,
            tail=api_pb2.FunctionCallFetchRequest.Tail(count=calls),
        )
    )
    return listed_starts(answer.function_call_inputs)


def calls_to_ask_for(
    made: Sequence[str], asked_about: Collection[str], at_least: int
) -> int:
    """How many of a function's last calls to ask Modal for, so that the oldest one asked about is among them.

    `made` is the calls of the function in the order they were made. Modal
    lists the last calls of a function, and a call can wait while many are
    made after it: the list is asked for back to that call, and for no more
    than `CALLS_LISTED_AT_MOST`.
    """
    waiting = [place for place, call in enumerate(made) if call in asked_about]
    back_to_the_oldest = len(made) - waiting[0] if waiting else 0
    return min(CALLS_LISTED_AT_MOST, max(at_least, back_to_the_oldest))


@dataclass(frozen=True)
class ByModal:
    """A call Modal lists a container for: when it started, on the asker's clock, and in which containers.

    `left` is when the call was first seen to be out no longer, and None for
    a call that is out.
    """

    call: str
    started: float
    containers: Set[str]
    left: float | None = None


@dataclass
class StartsByModal:
    """Asks Modal which calls of a job a container has, for the count of what the job costs.

    A worker writes a mark when it starts on a chunk, and the count of a job
    began with that mark. A worker runs a scene that may be hostile: one that
    keeps its mark away was never counted, and one that writes it late, or
    again, was counted from then. Modal's list of the calls of the job's
    worker function says which call a container has, and when the container
    started on it. Nothing a worker wrote is in that.

    Each call the job process makes is asked about until Modal names a
    container for it, and for half a minute after the call is out no longer,
    since a short call can end before the list names it. Modal is asked every
    `LOOK_SECONDS` while something is new, a call made or named within the
    last minute, and every `LATER_LOOK_SECONDS` while calls only wait. A call
    that waits with no container is named by no answer, and counts nothing.

    The start is told on the clock of the job process: when it made the call,
    plus the seconds Modal's two times put between the call and its start. So
    no clock but Modal's measures those seconds, and the time of day of the
    job process is not read. A start is never before its call, nor after the
    answer that names it. Where Modal gives no times, the start is that answer.

    An answer that fails is said once and changes nothing: the count then has
    what the marks tell, as before.
    """

    listed: Callable[[Set[str]], Mapping[str, ListedStart]]
    clock: Callable[[], float] = time.monotonic
    beside: Callable[[Callable[[], object]], object] = at_once
    tell: Callable[[str], object] = lambda line: None
    asked_about: dict[str, float] = field(default_factory=dict, init=False)
    out_no_longer: dict[str, float] = field(default_factory=dict, init=False)
    found: list[ByModal] = field(default_factory=list, init=False)
    looked: float | None = field(default=None, init=False)
    looking: bool = field(default=False, init=False)
    new_at: float | None = field(default=None, init=False)
    not_listed: str | None = field(default=None, init=False)
    lock: threading.Lock = field(default_factory=threading.Lock, init=False)

    def called(self, call: str, at: float) -> None:
        """A call was made then, by the clock of the job process."""
        with self.lock:
            self.asked_about[call] = at
            self.new_at = self.clock()

    def look(self, out: Set[str]) -> None:
        """Asks Modal, when it is time, about the calls no answer has named. `out` is the calls that are out."""
        with self.lock:
            now = self.clock()
            for call in self.asked_about.keys() - out:
                left = self.out_no_longer.setdefault(call, now)
                if now - left >= ASKED_AFTER_ITS_END_SECONDS:
                    del self.asked_about[call]
                    del self.out_no_longer[call]
            if not self.asked_about or self.looking:
                return
            something_new = (
                self.new_at is not None and now - self.new_at < NOTHING_NEW_SECONDS
            )
            every = LOOK_SECONDS if something_new else LATER_LOOK_SECONDS
            if self.looked is not None and now - self.looked < every:
                return
            self.looked = now
            self.looking = True
            asked = dict(self.asked_about)
        self.beside(lambda: self.ask(asked))

    def ask(self, asked: Mapping[str, float]) -> None:
        try:
            listed = self.listed(asked.keys())
        except Exception as error:
            if self.not_listed != str(error):
                self.not_listed = str(error)
                self.tell(f"{NOT_LISTED} {error}")
            return
        finally:
            with self.lock:
                self.looking = False
        with self.lock:
            now = self.clock()
            for call in asked.keys() & listed.keys() & self.asked_about.keys():
                made, after = asked[call], listed[call].after_the_call
                started = now if after is None else made + max(0.0, after)
                left = self.out_no_longer.pop(call, None)
                self.found.append(
                    ByModal(call, min(started, now), listed[call].containers, left)
                )
                del self.asked_about[call]
                self.new_at = now

    def newly_told(self) -> list[ByModal]:
        """The calls Modal named a container for since this was last asked, each told once."""
        with self.lock:
            found, self.found = self.found, []
        return found
