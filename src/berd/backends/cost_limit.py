import time
from collections.abc import Callable
from dataclasses import dataclass, field

from berd.backends.job_process import JobFailedError

STOPPED_SECONDS = 15.0
LEFT_ALONE_SECONDS = 30.0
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


def reached(limit: float) -> JobFailedError:
    return JobFailedError(
        f"The job reached its cost limit of {dollars(limit)}, and its workers "
        f"were stopped. {RAISE_THE_LIMIT}"
    )


@dataclass
class CostMeter:
    limit: float | None
    job_second: float
    worker_second: float
    clock: Callable[[], float] = time.monotonic
    spent: float = 0.0
    seconds_outside: float = LEFT_ALONE_SECONDS
    counted_until: float | None = field(default=None, init=False)
    containers: int = field(default=0, init=False)
    worker_seconds: float = field(default=0.0, init=False)

    def add(self, worker_seconds: float) -> None:
        self.worker_seconds += worker_seconds
        self.spent += worker_seconds * self.worker_second

    def held_for(self, containers: int) -> float:
        return outside_chunks(containers, self.worker_second, self.seconds_outside)

    def add_containers(self, new: int) -> None:
        self.containers += new
        self.spent += self.held_for(new)

    def left_alone(self) -> None:
        """Counts every container, also those counted so far, as one that nobody stops."""
        more = LEFT_ALONE_SECONDS - self.seconds_outside
        if more > 0:
            self.spent += self.containers * more * self.worker_second
            self.seconds_outside = LEFT_ALONE_SECONDS

    def set_aside(self, containers: int) -> None:
        """Counts containers whose chunk was taken from them as ones that nobody stops."""
        more = LEFT_ALONE_SECONDS - self.seconds_outside
        if more > 0:
            self.spent += containers * more * self.worker_second

    def has_spent(self, share: float) -> bool:
        """Whether this share of the limit is spent. Of no limit, none ever is."""
        return self.limit is not None and self.spent >= share * self.limit

    def must_hold(self, workers: int) -> None:
        held = self.held_for(workers)
        if self.limit is not None and self.limit <= held:
            raise too_low_for(self.limit, workers, held)

    def count(self, workers: int) -> None:
        now = self.clock()
        if self.counted_until is not None:
            seconds = now - self.counted_until
            self.worker_seconds += seconds * workers
            self.spent += seconds * (self.job_second + workers * self.worker_second)
        self.counted_until = now
        if self.limit is not None and self.spent >= self.limit:
            raise reached(self.limit)
