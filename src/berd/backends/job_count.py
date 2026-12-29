"""What a job on Modal has cost so far, kept for a job process that Modal starts again.

Modal ends the container of a call when it needs the machine, and starts the
call again from its beginning. A job process that is started again goes on
with the job, and with its count: a cost limit holds across the two.

The count is kept where no render worker can write. A worker runs a scene that
may be hostile and can write in the folder of its job, so nothing of the count
is in that folder, and nothing in that folder is read for it.
"""

import json
import time
from collections.abc import Callable, MutableMapping
from contextlib import suppress
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime

from berd.backends.cost_limit import KEPT
from berd.core.job import job_prefix

KEEP_SECONDS = 5.0
COSTS = "costs/"
SPENT = "spent"
READS = 3
READ_AGAIN_SECONDS = 1.0
ID_OF_A_CALL = "fc-"
LETTERS_OF_THE_TIME = 10
LETTERS = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
A_DAY = 24 * 60 * 60.0


def made_at(call_id: str | None, now: float) -> float | None:
    """When Modal made a call, in seconds since 1970, read from the id Modal gave it.

    The id of a call begins with the time it was made, in milliseconds, as ten
    letters. None when the id does not read as a time of the last day: then
    nothing tells when the call was made.
    """
    if not call_id or not call_id.startswith(ID_OF_A_CALL):
        return None
    time_of_it = call_id.removeprefix(ID_OF_A_CALL)[:LETTERS_OF_THE_TIME]
    if len(time_of_it) < LETTERS_OF_THE_TIME:
        return None
    milliseconds = 0
    for letter in time_of_it:
        if letter not in LETTERS:
            return None
        milliseconds = milliseconds * len(LETTERS) + LETTERS.index(letter)
    made = milliseconds / 1000
    return made if now - A_DAY <= made <= now else None


class CountNotReadError(Exception):
    pass


@dataclass(frozen=True)
class Kept:
    """The count of a job as its job process kept it.

    `at` is when, by the clock of the day. `seconds` is how long the job
    process had run by then, over all its starts. `meter` is what its cost
    meter had counted. `calls` are the calls of chunks that were out, and
    `calls_a_second` what their workers cost together for a second.
    """

    at: float
    seconds: float
    meter: dict[str, float]
    calls: tuple[str, ...] = ()
    calls_a_second: float = 0.0

    def to_json(self) -> str:
        return json.dumps(asdict(self))

    @classmethod
    def from_json(cls, text: object) -> "Kept":
        try:
            fields = json.loads(text)
            kept = cls(
                at=float(fields["at"]),
                seconds=float(fields["seconds"]),
                meter={name: float(of) for name, of in fields["meter"].items()},
                calls=tuple(fields["calls"]),
                calls_a_second=float(fields["calls_a_second"]),
            )
        except (TypeError, ValueError, KeyError, AttributeError) as error:
            raise CountNotReadError(f"what is kept is no count: {error!r}") from error
        if not all(isinstance(call, str) for call in kept.calls):
            raise CountNotReadError("what is kept names calls that are no ids")
        if not set(KEPT) <= kept.meter.keys():
            raise CountNotReadError("what is kept lacks a number of the count")
        return kept


@dataclass
class CountOfAJob:
    """The entry of one job in what the app keeps of the counts of its jobs.

    `counts` is a Dict of the app on Modal. A render worker cannot open it:
    it runs with its access to Modal cut off.
    """

    counts: MutableMapping[str, str]
    job_id: str
    now: Callable[[], float] = time.time
    pause: Callable[[float], object] = time.sleep
    last: Kept | None = field(default=None, init=False)

    def read(self) -> Kept | None:
        """The count that was kept, or None when none was: then no job process ran before.

        Asked up to three times. `CountNotReadError` when the count is there
        and cannot be read, or Modal does not say whether it is.
        """
        for attempt in range(READS):
            try:
                text = self.counts.get(self.job_id)
                break
            except Exception as error:
                if attempt == READS - 1:
                    raise CountNotReadError(repr(error)) from error
                self.pause(READ_AGAIN_SECONDS)
        return None if text is None else Kept.from_json(text)

    def keep(self, kept: Kept) -> None:
        self.last = kept
        self.counts[self.job_id] = kept.to_json()

    def last_or_read(self) -> Kept | None:
        return self.last or self.read()

    def forget(self) -> None:
        with suppress(KeyError):
            self.counts.pop(self.job_id)


class CostNotReadError(Exception):
    pass


def cost_key(job_id: str) -> str:
    job_prefix(job_id)
    return f"{COSTS}{job_id}.json"


@dataclass(frozen=True)
class KeptCost:
    job_id: str
    counted_cost: float
    counted_at: str
    final: bool

    @classmethod
    def of(cls, job_id: str, kept: Kept, final: bool) -> "KeptCost":
        at = datetime.fromtimestamp(kept.at, UTC).isoformat(timespec="seconds")
        return cls(job_id, round(kept.meter[SPENT], 6), at, final)

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2) + "\n"

    @classmethod
    def from_json(cls, text: object) -> "KeptCost":
        try:
            kept = cls(**json.loads(text))
            datetime.fromisoformat(kept.counted_at)
        except (TypeError, ValueError) as error:
            raise CostNotReadError(f"what is kept is no cost: {error!r}") from error
        if (
            not isinstance(kept.job_id, str)
            or type(kept.counted_cost) not in (int, float)
            or kept.counted_cost < 0
            or type(kept.final) is not bool
        ):
            raise CostNotReadError("what is kept is no cost of a job")
        return kept
