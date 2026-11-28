import re
import time
import uuid
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime

from blendercloud.backends.job_process import JobFailedError
from blendercloud.core.job import Chunk, called_key, started_key, started_prefix
from blendercloud.core.storage import ObjectNotFoundError, Storage

DEFAULT_START_MINUTES = 10.0
LOOK_SECONDS = 2.0
THIS_CONTAINER = uuid.uuid4().hex
OF_A_CHUNK = re.compile(r"frames_(\d+)_(\d+)")
WAIT_LONGER = (
    "Submit the snapshot again. If other jobs filled the workers, let a chunk wait "
    "longer: `bcloud submit --start-minutes`, or BLENDERCLOUD_START_MINUTES."
)


def mark_started(
    storage: Storage, job_id: str, chunk: Chunk, container: str = THIS_CONTAINER
) -> None:
    storage.put(started_key(job_id, chunk), container.encode())


def mark_called(storage: Storage, job_id: str, chunks: Collection[Chunk]) -> None:
    """Marks chunks as handed out, so that a status can tell that they wait for a worker."""
    storage.put_all({called_key(job_id, chunk): b"" for chunk in chunks})


def container_of(storage: Storage, job_id: str, chunk: Chunk) -> str | None:
    """The container that started on a chunk, or None when its mark does not say."""
    try:
        return storage.get(started_key(job_id, chunk)).decode() or None
    except (ObjectNotFoundError, UnicodeDecodeError):
        return None


def started_chunks(
    storage: Storage, job_id: str, now: datetime | None = None
) -> dict[Chunk, float]:
    """The chunks of a job that a worker started on, and how many seconds ago."""
    now = now or datetime.now(UTC)
    prefix = started_prefix(job_id)
    started = {}
    for stored in storage.list(prefix):
        frames = OF_A_CHUNK.fullmatch(stored.key.removeprefix(prefix))
        if frames:
            ago = (now - stored.modified).total_seconds() if stored.modified else 0
            started[Chunk(int(frames[1]), int(frames[2]))] = max(0.0, ago)
    return started


def never_started(chunk: Chunk, minutes: float) -> JobFailedError:
    return JobFailedError(
        f"The worker for frames {chunk.start} to {chunk.end} never started: no "
        f"worker took the chunk within {minutes:g} minutes of its call, so the job "
        f"was stopped. {WAIT_LONGER}"
    )


@dataclass
class StartWatch:
    minutes: float | None
    started: Callable[[], Mapping[Chunk, float]]
    clock: Callable[[], float] = time.monotonic
    container: Callable[[Chunk], str | None] = lambda chunk: None
    went_out: dict[Chunk, float] = field(default_factory=dict, init=False)
    seen: set[Chunk] = field(default_factory=set, init=False)
    looked: float | None = field(default=None, init=False)
    not_counted: float = field(default=0.0, init=False)
    containers: set[str] = field(default_factory=set, init=False)
    new_containers: int = field(default=0, init=False)
    later: set[Chunk] = field(default_factory=set, init=False)

    def went(self, chunk: Chunk) -> None:
        self.went_out[chunk] = self.clock()

    @property
    def waiting(self) -> int:
        return len(self.went_out.keys() - self.seen)

    def seconds_not_counted(self) -> float:
        seconds, self.not_counted = self.not_counted, 0.0
        return seconds

    def containers_not_counted(self) -> int:
        new, self.new_containers = self.new_containers, 0
        return new

    def started_in(self, chunk: Chunk, container: str | None) -> None:
        if container is None or container not in self.containers:
            self.new_containers += 1
        else:
            self.later.add(chunk)
        if container:
            self.containers.add(container)

    def look(self) -> None:
        if not self.waiting:
            return
        now = self.clock()
        if self.looked is not None and now - self.looked < LOOK_SECONDS:
            return
        self.looked = now
        for chunk, seconds_ago in self.started().items():
            if chunk in self.went_out and chunk not in self.seen:
                self.started_in(chunk, self.container(chunk))
                self.seen.add(chunk)
                self.not_counted += min(seconds_ago, now - self.went_out[chunk])
        if self.minutes is None:
            return
        for chunk, since in self.went_out.items():
            if chunk not in self.seen and now - since >= self.minutes * 60:
                raise never_started(chunk, self.minutes)
