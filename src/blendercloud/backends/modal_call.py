import time
from collections.abc import Callable
from dataclasses import dataclass, field

from blendercloud.backends.job_process import JobCancelledError, claim_key, content
from blendercloud.core.job import job_prefix
from blendercloud.core.storage import Storage

WATCH_SECONDS = 5.0


def call_key(job_id: str) -> str:
    return job_prefix(job_id) + "modal-call"


def has_ended(storage: Storage, job_id: str) -> bool:
    return content(storage, claim_key(job_id)) is not None


@dataclass
class EndWatch:
    storage: Storage
    job_id: str
    clock: Callable[[], float] = time.monotonic
    looked: float | None = field(default=None, init=False)

    def sees_the_end(self) -> bool:
        now = self.clock()
        if self.looked is not None and now - self.looked < WATCH_SECONDS:
            return False
        self.looked = now
        return has_ended(self.storage, self.job_id)

    def look(self) -> None:
        if self.sees_the_end():
            raise JobCancelledError
