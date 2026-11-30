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
lived: so many seconds times what a container asks for. Modal is some seconds
behind with both numbers, and a container's idle seconds came a minute late.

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
WIDTHS = (
    60,
    120,
    180,
    240,
    300,
    360,
    600,
    720,
    900,
    1200,
    1800,
    3600,
    7200,
    10800,
    14400,
    28800,
    43200,
    86400,
)
POINTS_AT_MOST = 400
EVERY_SECONDS = 10.0
CORES_NOT_READ = (
    "the job process could not read from Modal what cores its workers used, so "
    "they stay counted at the most they may use:"
)


@dataclass(frozen=True)
class Cores:
    """The core-seconds the containers of a job asked for and used, since the job began."""

    asked_for: float = 0.0
    used: float = 0.0

    def __add__(self, other: "Cores") -> "Cores":
        return Cores(self.asked_for + other.asked_for, self.used + other.used)

    def of_a_container(self, asks_for: float, at_most: float) -> float | None:
        """The cores one container is counted at: what it asks for and what the containers used.

        For each second a container lived, the cores it asks for plus the
        mean of what the containers used in such a second, and no more than a
        container may use. None when Modal has told of no container yet.
        """
        if self.asked_for <= 0:
            return None
        return min(at_most, asks_for * (1.0 + self.used / self.asked_for))


def width_for(seconds: float) -> int:
    """The narrowest width Modal takes that gives no more points than it gives at once."""
    for width in WIDTHS:
        if seconds / width <= POINTS_AT_MOST:
            return width
    return WIDTHS[-1]


def stamp_of(seconds: float) -> Timestamp:
    stamp = Timestamp()
    stamp.FromDatetime(datetime.fromtimestamp(seconds, UTC))
    return stamp


@synchronizer.create_blocking
async def cores_of(function_id: str, since: float, until: float) -> Cores:
    """What Modal measured for the containers of a function between two times of the day.

    Modal rounds both times down to a whole width, so the end is asked for a
    width later: the minute that is running is then in the answer.
    """
    client = await _Client.from_env()
    width = width_for(until - since)
    answer = await client._stub.FunctionGetMetrics(
        api_pb2.FunctionGetMetricsRequest(
            function_id=function_id,
            since=stamp_of(since),
            until=stamp_of(until + width),
            bucket_secs=width,
            groups=[GROUP],
        )
    )
    seconds = {
        series.name: sum(point.value for point in series.points) * answer.bucket_secs
        for series in answer.series
    }
    return Cores(seconds.get(ASKED_FOR, 0.0), seconds.get(USED, 0.0))


@dataclass
class MeasuredCores:
    """Asks Modal every few seconds what cores the workers of a job used, beside its rounds.

    `of_modal` is asked for each function of the job, from when the job began
    to now, and the answers are added. `look` gives an answer once, to the
    thread that looks. An ask that fails gives none: the log says so once,
    until one succeeds again.
    """

    of_modal: Callable[[str, float, float], Cores]
    since: float
    clock: Callable[[], float] = time.monotonic
    beside: Callable[[Callable[[], object]], object] = lambda work: work()
    tell: Callable[[str], object] = lambda line: None
    now: Callable[[], float] = time.time
    every: float = EVERY_SECONDS
    asked_at: float | None = field(default=None, init=False)
    asking: bool = field(default=False, init=False)
    answers: list[Cores] = field(default_factory=list, init=False)
    failed: bool = field(default=False, init=False)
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
            answer = Cores()
            for function in functions:
                answer += self.of_modal(function, self.since, until)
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
            self.answers[:] = [answer]
