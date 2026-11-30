"""What cores the worker containers of a job used, by Modal's own measure.

Modal bills a container, second by second, for the cores it asked for or the
cores it used, whichever is more. A worker asks for a few and may use many
more, so what it costs is known only from what it used. Modal tells that for
a function: the cores its containers asked for and the cores they used, each
as the mean of a minute, summed over the containers. The minute that is
running is told while it runs, and one that has ended a few seconds later.

Both sums are over every container of the function. They cannot be put
together as "the more of the two": one container that is idle and one that is
busy are billed more than the larger sum. Added, the two are never less than
what is billed. In a probe of 30 November 2026, two containers that asked for
4 cores each were billed 2,268 core-seconds; they had asked for 1,400 and used
1,343, the larger sum of each minute came to 1,840, and both added to 2,743.

The cores asked for are also Modal's own count of the seconds its containers
lived: so many seconds times what a container asks for.

A minute's numbers are not final while it runs, nor at once when it has
ended. Modal tells the cores asked for before the cores used; one answer can
be lower than the one before it, or have nothing; and a minute still rose
after its end: 10 seconds after in a probe read every second or two, and
between 8 and 18 seconds after in one read every 10 seconds. A fall from one
answer to the next was seen only inside a minute that ran.

So a minute is taken only once it is settled: it ended 60 seconds ago or more,
and an answer asked since then is no lower than the highest that was ever told
of it. From then on it stands at the highest answer, each of its two numbers:
a later answer can raise it and none can lower it.

Nothing a worker wrote is read for it. A worker can keep cores busy, which
raises the count of its own job and no other.
"""

import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

from google.protobuf.timestamp_pb2 import Timestamp
from modal._utils.async_utils import synchronizer
from modal.client import _Client
from modal_proto import api_pb2

GROUP = "cpu"
ASKED_FOR = "cpu_requested_avg"
USED = "cpu_usage_avg"
MINUTE = 60
MINUTES_AT_ONCE = 400
LOOKS_BACK_SECONDS = (MINUTES_AT_ONCE - 1) * MINUTE
SETTLED_SECONDS = 60.0
EVERY_SECONDS = 10.0
CORES_NOT_READ = (
    "the job process could not read from Modal what cores its workers used, so "
    "they stay counted at the most they may use:"
)


@dataclass(frozen=True)
class Minute:
    """A minute of Modal's measure: the times of the day it began and ended at."""

    began: float
    ended: float


@dataclass(frozen=True)
class Cores:
    """The core-seconds the containers of a job asked for and used, in a minute or in many."""

    asked_for: float = 0.0
    used: float = 0.0

    def __add__(self, other: "Cores") -> "Cores":
        return Cores(self.asked_for + other.asked_for, self.used + other.used)

    def or_higher(self, other: "Cores") -> "Cores":
        """Each of the two numbers at the higher of what the two answers tell."""
        return Cores(max(self.asked_for, other.asked_for), max(self.used, other.used))

    def of_a_container(self, asks_for: float, at_most: float) -> float | None:
        """The cores one container is counted at: what it asks for and what the containers used.

        For each second a container lived, the cores it asks for plus the
        mean of what the containers used in such a second, and no more than a
        container may use. None when Modal has told of no container yet.
        """
        if self.asked_for <= 0:
            return None
        return min(at_most, asks_for * (1.0 + self.used / self.asked_for))


def stamp_of(seconds: float) -> Timestamp:
    stamp = Timestamp()
    stamp.FromDatetime(datetime.fromtimestamp(seconds, UTC))
    return stamp


def minutes_of(answer: api_pb2.FunctionGetMetricsResponse) -> dict[Minute, Cores]:
    """The minutes of one answer of Modal, each with the core-seconds asked for and used in it."""
    told: dict[Minute, dict[str, float]] = {}
    for series in answer.series:
        for point in series.points:
            began = float(point.timestamp.ToSeconds())
            minute = Minute(began, began + answer.bucket_secs)
            told.setdefault(minute, {})[series.name] = point.value * answer.bucket_secs
    return {
        minute: Cores(seconds.get(ASKED_FOR, 0.0), seconds.get(USED, 0.0))
        for minute, seconds in told.items()
    }


@synchronizer.create_blocking
async def cores_of(function_id: str, since: float, until: float) -> dict[Minute, Cores]:
    """What Modal measured for the containers of a function between two times of the day, minute by minute.

    Modal rounds both times down to a whole minute, so the end is asked for a
    minute later: the minute that is running is then in the answer. It gives
    no more than 500 minutes at once, so a longer time is asked for in parts.
    """
    client = await _Client.from_env()
    told: dict[Minute, Cores] = {}
    start, end = since, until + MINUTE
    while start < end:
        upto = min(end, start + MINUTES_AT_ONCE * MINUTE)
        answer = await client._stub.FunctionGetMetrics(
            api_pb2.FunctionGetMetricsRequest(
                function_id=function_id,
                since=stamp_of(start),
                until=stamp_of(upto),
                bucket_secs=MINUTE,
                groups=[GROUP],
            )
        )
        told.update(minutes_of(answer))
        start = upto
    return told


@dataclass
class MeasuredCores:
    """Asks Modal every few seconds what cores the workers of a job used, beside its rounds.

    `of_modal` is asked for each function of the job, from when the job began
    to now and, once a function was read, for the minutes it gives at once.
    Of every minute the highest answer is kept. `look` gives, once, to the
    thread that looks, the minutes that are settled, added up over the
    functions: so what it gives never tells of a minute that still runs or has
    just ended, and never falls. An ask that fails gives none: the log says so
    once, until one succeeds again.
    """

    of_modal: Callable[[str, float, float], dict[Minute, Cores]]
    since: float
    clock: Callable[[], float] = time.monotonic
    beside: Callable[[Callable[[], object]], object] = lambda work: work()
    tell: Callable[[str], object] = lambda line: None
    now: Callable[[], float] = time.time
    every: float = EVERY_SECONDS
    settled_after: float = SETTLED_SECONDS
    asked_at: float | None = field(default=None, init=False)
    asking: bool = field(default=False, init=False)
    answers: list[Cores] = field(default_factory=list, init=False)
    failed: bool = field(default=False, init=False)
    read: set[str] = field(default_factory=set, init=False)
    highest: dict[tuple[str, Minute], Cores] = field(default_factory=dict, init=False)
    settled: set[tuple[str, Minute]] = field(default_factory=set, init=False)
    lock: threading.Lock = field(default_factory=threading.Lock, init=False)

    def look(self, functions: Sequence[str]) -> Cores | None:
        with self.lock:
            answer = self.answers.pop() if self.answers else None
            at = self.clock()
            due = self.asked_at is None or at - self.asked_at >= self.every
            ask = bool(functions) and due and not self.asking
            if ask:
                self.asked_at = at
                self.asking = True
        if ask:
            self.beside(lambda: self.ask(list(functions)))
        return answer

    def ask(self, functions: Sequence[str]) -> None:
        try:
            until = self.now()
            told = {
                function: self.of_modal(
                    function, self.since_for(function, until), until
                )
                for function in functions
            }
        except Exception as error:
            with self.lock:
                self.asking = False
                say_it, self.failed = not self.failed, True
            if say_it:
                self.tell(f"{CORES_NOT_READ} {error!r}")
            return
        with self.lock:
            self.asking = False
            self.failed = False
            for function, minutes in told.items():
                self.read.add(function)
                for minute, cores in minutes.items():
                    self.take(function, minute, cores, until)
            self.answers[:] = [
                sum(
                    (cores for of, cores in self.highest.items() if of in self.settled),
                    Cores(),
                )
            ]

    def since_for(self, function: str, until: float) -> float:
        if function not in self.read:
            return self.since
        return max(self.since, until - LOOKS_BACK_SECONDS)

    def take(
        self, function: str, minute: Minute, cores: Cores, asked_at: float
    ) -> None:
        """Keeps a minute at the highest answer, and as settled once an answer that late is no lower."""
        of = (function, minute)
        highest = self.highest[of] = self.highest.get(of, Cores()).or_higher(cores)
        if cores == highest and minute.ended + self.settled_after <= asked_at:
            self.settled.add(of)
