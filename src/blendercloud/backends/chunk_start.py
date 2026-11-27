import re
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass, field

from blendercloud.backends.job_process import JobFailedError
from blendercloud.core.job import Chunk, started_key, started_prefix
from blendercloud.core.storage import Storage

DEFAULT_START_MINUTES = 10.0
LOOK_SECONDS = 2.0
OF_A_CHUNK = re.compile(r"frames_(\d+)_(\d+)")
WAIT_LONGER = (
    "Submit the snapshot again. If other jobs filled the workers, let a chunk wait "
    "longer: `bcloud submit --start-minutes`, or BLENDERCLOUD_START_MINUTES."
)


def mark_started(storage: Storage, job_id: str, chunk: Chunk) -> None:
    storage.put(started_key(job_id, chunk), b"")


def started_chunks(storage: Storage, job_id: str) -> set[Chunk]:
    prefix = started_prefix(job_id)
    names = (stored.key.removeprefix(prefix) for stored in storage.list(prefix))
    return {
        Chunk(int(frames[1]), int(frames[2]))
        for name in names
        if (frames := OF_A_CHUNK.fullmatch(name))
    }


def never_started(chunk: Chunk, minutes: float) -> JobFailedError:
    return JobFailedError(
        f"The worker for frames {chunk.start} to {chunk.end} never started: no "
        f"worker took the chunk within {minutes:g} minutes of its call, so the job "
        f"was stopped. {WAIT_LONGER}"
    )


@dataclass
class StartWatch:
    minutes: float | None
    started: Callable[[], Collection[Chunk]]
    clock: Callable[[], float] = time.monotonic
    went_out: dict[Chunk, float] = field(default_factory=dict, init=False)
    seen: set[Chunk] = field(default_factory=set, init=False)
    looked: float | None = field(default=None, init=False)

    def went(self, chunk: Chunk) -> None:
        self.went_out[chunk] = self.clock()

    @property
    def waiting(self) -> int:
        return len(self.went_out.keys() - self.seen)

    def look(self) -> None:
        if not self.waiting:
            return
        now = self.clock()
        if self.looked is not None and now - self.looked < LOOK_SECONDS:
            return
        self.looked = now
        self.seen.update(self.started())
        if self.minutes is None:
            return
        for chunk, since in self.went_out.items():
            if chunk not in self.seen and now - since >= self.minutes * 60:
                raise never_started(chunk, self.minutes)
