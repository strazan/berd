import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from berd.backends.job_process import JobFailedError

STOPPED_SECONDS = 15.0
LEFT_ALONE_SECONDS = 30.0
TAKEN_LATE_SECONDS = LEFT_ALONE_SECONDS + 10.0
JOB_PROCESS_SECONDS = 20.0
RAISE_THE_LIMIT = (
    "To render the whole job, submit the snapshot again with a higher limit: "
    "`berd submit --max-cost`, or BERD_MAX_COST."
)


def dollars(amount: float) -> str:
    whole, _, cents = f"{amount:.4f}".rstrip("0").partition(".")
    return f"${whole}.{cents.ljust(2, '0')}"


def about(amount: float) -> str:
    return f"${amount:.2f}" if amount >= 0.1 else dollars(amount)


def outside_chunks(
    containers: int, worker_second: float, seconds: float = LEFT_ALONE_SECONDS
) -> float:
    """What that many worker containers are counted at for the time they hold no chunk.

    A container the job process stops after its last chunk counts `STOPPED_SECONDS`,
    one that stays as long as Modal keeps it `LEFT_ALONE_SECONDS`.
    """
    return containers * seconds * worker_second


def of_its_own_container(job_second: float) -> float:
    """What the container of the job process is counted at for the time it counts nothing.

    Modal bills that container before the job process begins to count and
    after its last count, until the container is gone: `JOB_PROCESS_SECONDS`
    at the price of the job process, counted from the start.
    """
    return JOB_PROCESS_SECONDS * job_second


def too_low_for(limit: float, workers: int, held: float) -> JobFailedError:
    return JobFailedError(
        f"The cost limit of {dollars(limit)} is not above what is held of it for "
        f"the start and the stay of the job's {workers} "
        f"{'worker' if workers == 1 else 'workers'} and of its job process, "
        f"{dollars(held)}, so no worker was started. "
        "Submit the snapshot again with a higher limit or fewer "
        "workers: `berd submit --max-cost` and `--max-workers`, or "
        "BERD_MAX_COST and BERD_MAX_WORKERS."
    )


def until_the_first_look(
    workers: int, worker_second: float, seconds_at_work: float
) -> tuple[float, float]:
    """What the workers of a job hold of its limit, and what they cost until it looks for a frame.

    Each holds `STOPPED_SECONDS` for the start and the stay of its container.
    `seconds_at_work` later the job process looks whether the job has a frame,
    and goes on with one worker when it has none. A limit below the two
    together is reached before that look.
    """
    held = outside_chunks(workers, worker_second, STOPPED_SECONDS)
    return held, workers * worker_second * seconds_at_work


KEPT = (
    "spent",
    "seconds_outside",
    "containers",
    "containers_a_second",
    "worker_seconds",
)
KEPT_OF_THE_MEASURE = {
    "for_workers": 0.0,
    "taken_off": 0.0,
    "share": 1.0,
}
KEPT_OF_THE_CALLS_THAT_WAIT = {
    "waiting": 0,
    "waiting_a_second": 0.0,
}


def count_lost(limit: float) -> JobFailedError:
    return JobFailedError(
        "Modal started the job process again, and neither what the job had cost "
        "by then nor when it was submitted could be read. So the whole cost limit "
        f"of {dollars(limit)} counts as spent, and the job was stopped. Submit "
        "the snapshot again."
    )


def reached(limit: float, the_whole_costs: str = "") -> JobFailedError:
    """The failure of a job that reached its cost limit.

    `the_whole_costs` is a sentence that says what the whole job costs at the
    rate known by then, where one is known.
    """
    at_that_rate = f"{the_whole_costs} " if the_whole_costs else ""
    return JobFailedError(
        f"The job reached its cost limit of {dollars(limit)}, and its workers "
        f"were stopped. {at_that_rate}{RAISE_THE_LIMIT}"
    )


@dataclass
class CostMeter:
    """Counts what a job costs while it runs, and stops it at its limit.

    A worker counts at `worker_second`. Where the workers of a job do not all
    cost the same, a call names the price of the worker it is about.

    That price can be the most a worker may cost, where what it costs depends
    on what it uses. `measured` is then told what a measure that is not the
    worker's own found. `for_workers` is what was counted for workers at the
    price they are counted at, `taken_off` what the measure took off it, which
    is below nothing where the measure found more than was counted, and
    `share` the share of the price it last told.

    A call that is out and that no container has yet is not counted. It holds
    of the limit what a container is counted at for its start and its stay:
    `waiting` is how many such calls there are, `waiting_a_second` what their
    workers cost together for a second, and `held` what they hold. The job
    stops when what is spent and what is held reach the limit together.
    """

    limit: float | None
    job_second: float
    worker_second: float
    clock: Callable[[], float] = time.monotonic
    spent: float = 0.0
    seconds_outside: float = LEFT_ALONE_SECONDS
    counted_until: float | None = field(default=None, init=False)
    containers: int = field(default=0, init=False)
    containers_a_second: float = field(default=0.0, init=False)
    worker_seconds: float = field(default=0.0, init=False)
    for_workers: float = field(default=0.0, init=False)
    taken_off: float = field(default=0.0, init=False)
    share: float = field(default=1.0, init=False)
    waiting: int = field(default=0, init=False)
    waiting_a_second: float = field(default=0.0, init=False)
    the_whole_costs: Callable[[], str] = field(
        default=lambda: "", init=False, repr=False, compare=False
    )

    def price(self, worker_second: float | None) -> float:
        return self.worker_second if worker_second is None else worker_second

    @property
    def held(self) -> float:
        """What the calls that wait hold of the limit."""
        return self.waiting_a_second * self.seconds_outside

    def holds_for(self, calls: int, a_second: float | None = None) -> None:
        """Takes the calls that are out and have no container, in place of those held for before.

        `a_second` is what their workers cost together for a second, where
        they do not all cost `worker_second`.
        """
        self.waiting = calls
        self.waiting_a_second = (
            calls * self.worker_second if a_second is None else a_second
        )

    def counts_those_that_wait(self) -> None:
        """Counts a container for each call that waits, and holds for none.

        For calls that are ended while they wait: Modal can still start a
        container for such a call, and nobody is left to see it.
        """
        self.containers += self.waiting
        self.containers_a_second += self.waiting_a_second
        self.counts_for_workers(self.held)
        self.holds_for(0)

    def kept(self) -> dict[str, float]:
        """What is counted and held so far, as numbers that can be kept outside this process."""
        names = (*KEPT, *KEPT_OF_THE_MEASURE, *KEPT_OF_THE_CALLS_THAT_WAIT)
        return {name: getattr(self, name) for name in names}

    def go_on_from(
        self,
        kept: Mapping[str, float],
        more: float = 0.0,
        of_it_for_workers: float = 0.0,
    ) -> None:
        """Goes on from what an earlier process of the job had counted, and `more` dollars.

        That process is gone, and so is its clock: the time between its last
        count and now is not counted here. Whoever knows it gives it as `more`,
        and how much of that is for workers.

        A count that was kept without what a measure took off has had nothing
        taken off, and a later measure takes nothing off what it holds.

        The calls that waited then are ended by whoever goes on, so each is
        counted as a container.
        """
        for name in KEPT:
            setattr(self, name, type(getattr(self, name))(kept[name]))
        for name, without in KEPT_OF_THE_MEASURE.items():
            setattr(self, name, float(kept.get(name, without)))
        for name, without in KEPT_OF_THE_CALLS_THAT_WAIT.items():
            setattr(self, name, type(without)(kept.get(name, without)))
        self.counts_those_that_wait()
        self.spent += more
        self.for_workers += of_it_for_workers
        self.stop_at_the_limit()

    def at_the_most(self, seconds: float, workers: int) -> None:
        """Counts a job of which no count is left as dearly as it can have been.

        Its process and all its workers at work for these seconds, each worker
        in a container of its own, and the container of its process.
        """
        self.worker_seconds = seconds * workers
        self.containers = workers
        self.containers_a_second = workers * self.worker_second
        self.for_workers = seconds * workers * self.worker_second + self.held_for(
            workers
        )
        self.spent = (
            seconds * self.job_second
            + of_its_own_container(self.job_second)
            + self.for_workers
        )
        self.taken_off = 0.0
        self.stop_at_the_limit()

    def counts_for_workers(self, amount: float) -> None:
        self.spent += amount
        self.for_workers += amount

    def measured(self, share: float, told: float) -> None:
        """Counts the workers at what was measured, for as much as the measure tells of.

        `told` is how much the measure tells of: the seconds of worker
        containers it has seen, at the price a worker is counted at. `share`
        is the share of that price it found for them, over the whole job.

        So much counts at the share. What was counted for workers beyond it
        stays as it was counted: the measure is behind, and has not told of
        those seconds yet. Where the measure tells of more than was counted,
        the more counts, at the share: the measure has seen seconds of a
        container that the count did not.

        The whole is worked out anew each time, from everything the measure
        has told since the job began, so what was taken off can be put back.
        """
        share = min(1.0, share)
        off = self.for_workers - (share * told + max(0.0, self.for_workers - told))
        self.spent += self.taken_off - off
        self.taken_off = off
        self.share = share

    def add(self, worker_seconds: float, worker_second: float | None = None) -> None:
        self.worker_seconds += worker_seconds
        self.counts_for_workers(worker_seconds * self.price(worker_second))

    def held_for(self, containers: int, worker_second: float | None = None) -> float:
        return outside_chunks(
            containers, self.price(worker_second), self.seconds_outside
        )

    def add_containers(self, new: int, worker_second: float | None = None) -> None:
        self.containers += new
        self.containers_a_second += new * self.price(worker_second)
        self.counts_for_workers(self.held_for(new, worker_second))

    def left_alone(self) -> None:
        """Counts every container, also those counted so far, as one that nobody stops."""
        more = LEFT_ALONE_SECONDS - self.seconds_outside
        if more > 0:
            self.counts_for_workers(self.containers_a_second * more)
            self.seconds_outside = LEFT_ALONE_SECONDS

    def set_aside(self, containers: int, worker_second: float | None = None) -> None:
        """Counts containers whose chunk was taken from them as ones that nobody stops."""
        more = LEFT_ALONE_SECONDS - self.seconds_outside
        if more > 0:
            self.counts_for_workers(containers * more * self.price(worker_second))

    def took_a_cancelled_call(self, containers: int) -> None:
        """Counts containers that took a call after it was cancelled.

        Such a container renders nothing of the job, so it is no worker in the
        count and no work of the job. It is counted as a container that nobody
        stops, and 10 seconds at work before Modal ends its call, at
        `worker_second`.
        """
        self.counts_for_workers(containers * TAKEN_LATE_SECONDS * self.worker_second)

    def has_spent(self, share: float) -> bool:
        """Whether this share of the limit is spent. Of no limit, none ever is."""
        return self.limit is not None and self.spent >= share * self.limit

    def must_hold(self, workers: int, worker_second: float | None = None) -> None:
        """Refuses a limit that the job holds whole before it has rendered anything.

        That is the start and the stay of a container for each of its workers
        and of the container of its job process: what its first count finds
        held and counted, when every worker's call is out and waits.
        """
        held = self.held_for(workers, worker_second) + of_its_own_container(
            self.job_second
        )
        if self.limit is not None and self.limit <= held:
            raise too_low_for(self.limit, workers, held)

    def count(self, workers: int, workers_a_second: float | None = None) -> None:
        """Counts the time since the last count, for the workers that are at work.

        `workers_a_second` is what they cost together for a second, where they
        do not all cost `worker_second`.
        """
        now = self.clock()
        if self.counted_until is not None:
            seconds = now - self.counted_until
            self.worker_seconds += seconds * workers
            if workers_a_second is None:
                workers_a_second = workers * self.worker_second
            self.spent += seconds * self.job_second
            self.counts_for_workers(seconds * workers_a_second)
        self.counted_until = now
        self.stop_at_the_limit()

    def stop_at_the_limit(self) -> None:
        """Fails the job at its limit, with what the whole job costs where `the_whole_costs` can say it.

        The limit is reached by what is spent and what the calls that wait hold.
        """
        if self.limit is None or self.spent + self.held < self.limit:
            return
        try:
            the_whole_costs = self.the_whole_costs()
        except Exception:
            the_whole_costs = ""
        raise reached(self.limit, the_whole_costs)
