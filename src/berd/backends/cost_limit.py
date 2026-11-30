import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from berd.backends.job_process import JobFailedError

STOPPED_SECONDS = 15.0
LEFT_ALONE_SECONDS = 30.0
TAKEN_LATE_SECONDS = LEFT_ALONE_SECONDS + 10.0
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


def too_low_for(limit: float, workers: int, held: float) -> JobFailedError:
    return JobFailedError(
        f"The cost limit of {dollars(limit)} is not above what is held of it for "
        f"the start and the stay of the job's {workers} "
        f"{'worker' if workers == 1 else 'workers'}, {dollars(held)}, so no worker "
        "was started. Submit the snapshot again with a higher limit or fewer "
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


def count_lost(limit: float) -> JobFailedError:
    return JobFailedError(
        "Modal started the job process again, and neither what the job had cost "
        "by then nor when it was submitted could be read. So the whole cost limit "
        f"of {dollars(limit)} counts as spent, and the job was stopped. Submit "
        "the snapshot again."
    )


def reached(limit: float) -> JobFailedError:
    return JobFailedError(
        f"The job reached its cost limit of {dollars(limit)}, and its workers "
        f"were stopped. {RAISE_THE_LIMIT}"
    )


@dataclass
class CostMeter:
    """Counts what a job costs while it runs, and stops it at its limit.

    A worker counts at `worker_second`. Where the workers of a job do not all
    cost the same, a call names the price of the worker it is about.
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

    def price(self, worker_second: float | None) -> float:
        return self.worker_second if worker_second is None else worker_second

    def kept(self) -> dict[str, float]:
        """What is counted so far, as numbers that can be kept outside this process."""
        return {name: getattr(self, name) for name in KEPT}

    def go_on_from(self, kept: Mapping[str, float], more: float = 0.0) -> None:
        """Goes on from what an earlier process of the job had counted, and `more` dollars.

        That process is gone, and so is its clock: the time between its last
        count and now is not counted here. Whoever knows it gives it as `more`.
        """
        for name in KEPT:
            setattr(self, name, type(getattr(self, name))(kept[name]))
        self.spent += more
        self.stop_at_the_limit()

    def at_the_most(self, seconds: float, workers: int) -> None:
        """Counts a job of which no count is left as dearly as it can have been.

        Its process and all its workers at work for these seconds, each worker
        in a container of its own.
        """
        self.worker_seconds = seconds * workers
        self.containers = workers
        self.containers_a_second = workers * self.worker_second
        self.spent = seconds * (
            self.job_second + workers * self.worker_second
        ) + self.held_for(workers)
        self.stop_at_the_limit()

    def add(self, worker_seconds: float, worker_second: float | None = None) -> None:
        self.worker_seconds += worker_seconds
        self.spent += worker_seconds * self.price(worker_second)

    def held_for(self, containers: int, worker_second: float | None = None) -> float:
        return outside_chunks(
            containers, self.price(worker_second), self.seconds_outside
        )

    def add_containers(self, new: int, worker_second: float | None = None) -> None:
        self.containers += new
        self.containers_a_second += new * self.price(worker_second)
        self.spent += self.held_for(new, worker_second)

    def left_alone(self) -> None:
        """Counts every container, also those counted so far, as one that nobody stops."""
        more = LEFT_ALONE_SECONDS - self.seconds_outside
        if more > 0:
            self.spent += self.containers_a_second * more
            self.seconds_outside = LEFT_ALONE_SECONDS

    def set_aside(self, containers: int, worker_second: float | None = None) -> None:
        """Counts containers whose chunk was taken from them as ones that nobody stops."""
        more = LEFT_ALONE_SECONDS - self.seconds_outside
        if more > 0:
            self.spent += containers * more * self.price(worker_second)

    def took_a_cancelled_call(self, containers: int) -> None:
        """Counts containers that took a call after it was cancelled.

        Such a container renders nothing of the job, so it is no worker in the
        count and no work of the job. It is counted as a container that nobody
        stops, and 10 seconds at work before Modal ends its call, at
        `worker_second`.
        """
        self.spent += containers * TAKEN_LATE_SECONDS * self.worker_second

    def has_spent(self, share: float) -> bool:
        """Whether this share of the limit is spent. Of no limit, none ever is."""
        return self.limit is not None and self.spent >= share * self.limit

    def must_hold(self, workers: int, worker_second: float | None = None) -> None:
        held = self.held_for(workers, worker_second)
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
            self.spent += seconds * (self.job_second + workers_a_second)
        self.counted_until = now
        self.stop_at_the_limit()

    def stop_at_the_limit(self) -> None:
        if self.limit is not None and self.spent >= self.limit:
            raise reached(self.limit)
