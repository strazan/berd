import re
import time
import uuid
from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime

from berd.backends.job_process import JobFailedError
from berd.core.job import Chunk, called_key, started_key, started_prefix
from berd.core.storage import ObjectNotFoundError, Storage

DEFAULT_START_MINUTES = 10.0
LOOK_SECONDS = 2.0
THIS_CONTAINER = uuid.uuid4().hex
OF_A_CHUNK = re.compile(r"frames_(\d+)_(\d+)")
WAIT_LONGER = (
    "Submit the snapshot again. If other jobs filled the workers, let a chunk wait "
    "longer: `berd submit --start-minutes`, or BERD_START_MINUTES."
)


def mark_started(
    storage: Storage,
    job_id: str,
    chunk: Chunk,
    container: str = THIS_CONTAINER,
    call: str | None = None,
) -> None:
    """Writes that a worker started on a chunk: in which container, and for which call."""
    mark = f"{container}\n{call}" if call else container
    storage.put(started_key(job_id, chunk), mark.encode())


def mark_called(storage: Storage, job_id: str, chunks: Collection[Chunk]) -> None:
    """Marks chunks as handed out, so that a status can tell that they wait for a worker."""
    storage.put_all({called_key(job_id, chunk): b"" for chunk in chunks})


def forget_marks(storage: Storage, job_id: str, chunks: Collection[Chunk]) -> None:
    """Removes the marks of chunks that were taken from their workers and wait again."""
    for chunk in chunks:
        for key in (started_key(job_id, chunk), called_key(job_id, chunk)):
            with suppress(ObjectNotFoundError):
                storage.delete(key)


def lines_of_the_mark(storage: Storage, job_id: str, chunk: Chunk) -> list[str]:
    try:
        return storage.get(started_key(job_id, chunk)).decode().splitlines()
    except (ObjectNotFoundError, UnicodeDecodeError):
        return []


def container_of(storage: Storage, job_id: str, chunk: Chunk) -> str | None:
    """The container that started on a chunk, or None when its mark does not say."""
    lines = lines_of_the_mark(storage, job_id, chunk)
    return lines[0] if lines and lines[0] else None


def call_named(storage: Storage, job_id: str, chunk: Chunk) -> str | None:
    """The call the start mark of a chunk names, or None when it names none."""
    lines = lines_of_the_mark(storage, job_id, chunk)
    return lines[1] if len(lines) > 1 and lines[1] else None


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


def never_started(
    chunk: Chunk, minutes: float, rendered_meanwhile: bool = False
) -> JobFailedError:
    """The failure of a job that had a chunk waiting and no worker rendering for its limit."""
    waited = (
        f"no worker took the chunk, and for {minutes:g} minutes no worker of the job "
        "rendered"
        if rendered_meanwhile
        else f"no worker took the chunk within {minutes:g} minutes of its call"
    )
    return JobFailedError(
        f"The worker for frames {chunk.start} to {chunk.end} never started: "
        f"{waited}, so the job was stopped. {WAIT_LONGER}"
    )


NO_CALL = object()


@dataclass(frozen=True)
class Started:
    """A chunk a worker was seen to have started on.

    `seconds` is how long it had been at work by then, `in_a_new_container`
    whether its container had started on no chunk of the job before, and
    `call` the call of the chunk that worker has.
    """

    chunk: Chunk
    seconds: float
    in_a_new_container: bool
    call: str | None = None


@dataclass
class StartWatch:
    minutes: float | None
    started: Callable[[], Mapping[Chunk, float]]
    clock: Callable[[], float] = time.monotonic
    container: Callable[[Chunk], str | None] = lambda chunk: None
    named: Callable[[Chunk], str | None] = lambda chunk: None
    went_out: dict[Chunk, float] = field(default_factory=dict, init=False)
    calls: dict[Chunk, list[str | None]] = field(default_factory=dict, init=False)
    seen: set[Chunk] = field(default_factory=set, init=False)
    started_calls: dict[Chunk, set[str | None]] = field(
        default_factory=dict, init=False
    )
    named_starts: dict[Chunk, set[str]] = field(default_factory=dict, init=False)
    looked: float | None = field(default=None, init=False)
    not_told: list[Started] = field(default_factory=list, init=False)
    containers: set[str] = field(default_factory=set, init=False)
    later: set[Chunk] = field(default_factory=set, init=False)
    started_at: dict[Chunk, float] = field(default_factory=dict, init=False)
    named_at: dict[Chunk, dict[str, float]] = field(default_factory=dict, init=False)
    rendered_at: float | None = field(default=None, init=False)
    came_at: float | None = field(default=None, init=False)

    def went(self, chunk: Chunk, call: str | None = None, beside: bool = False) -> None:
        """A chunk went out now, with this call. It waits for the worker of that call.

        The call takes the place of the calls the chunk was out with. With
        `beside` it is one more call of the chunk, and the chunk keeps the
        worker it has.
        """
        self.went_out[chunk] = self.clock()
        if beside:
            self.calls.setdefault(chunk, []).append(call)
            return
        self.calls[chunk] = [call]
        self.seen.discard(chunk)
        self.started_calls.pop(chunk, None)
        self.named_starts.pop(chunk, None)
        self.started_at.pop(chunk, None)
        self.named_at.pop(chunk, None)

    def came_back(self, chunk: Chunk) -> None:
        """A chunk that was taken from its worker waits again from its next call."""
        self.went_out.pop(chunk, None)
        self.calls.pop(chunk, None)
        self.seen.discard(chunk)
        self.started_calls.pop(chunk, None)
        self.named_starts.pop(chunk, None)
        self.started_at.pop(chunk, None)
        self.named_at.pop(chunk, None)

    def seconds_since_named(self, chunk: Chunk, call: str) -> float | None:
        """How long ago this watch saw a start that names this call of the chunk, or None.

        The seconds are by this watch's own clock, from the look that first
        found the mark. Nothing of the mark is taken but the call it names: a
        mark that names no call, or another call, is no start here.
        """
        seen = self.named_at.get(chunk, {}).get(call)
        return None if seen is None else self.clock() - seen

    def is_out_no_longer(self, chunk: Chunk, call: str | None) -> None:
        """A call of a chunk was ended, and the chunk stays out with its other calls.

        A start the worker of that call writes from now on tells nothing.
        """
        if call in self.calls.get(chunk, ()):
            self.calls[chunk].remove(call)
        self.started_calls.get(chunk, set()).discard(call)
        self.named_starts.get(chunk, set()).discard(call)
        self.named_at.get(chunk, {}).pop(call, None)

    def has_no_worker(self, chunk: Chunk) -> None:
        """The worker of a chunk is gone: its call failed, and the chunk stays out.

        Unless a worker has started on another call of the chunk, the chunk
        waits for a worker again. Its worker rendered until now, so the limit
        on a job that stands still runs from now.
        """
        if chunk not in self.seen or any(
            self.has_started(chunk, call) for call in self.calls.get(chunk, ())
        ):
            return
        self.seen.discard(chunk)
        self.started_at.pop(chunk, None)
        self.rendered_at = self.clock()

    def named_its_start(self, chunk: Chunk, call: str | None) -> bool:
        """Whether a start was seen that names this call of the chunk.

        A start that names no call counts for the call that went out last, for
        the cost and for the limit on the start. It says nothing of which call
        a worker has where a chunk is out with several.
        """
        return call in self.named_starts.get(chunk, ())

    def has_started(self, chunk: Chunk, call: str | None) -> bool:
        """Whether a worker was seen to have started on this call of the chunk."""
        return call in self.started_calls.get(chunk, ())

    def call_the_mark_is_of(self, chunk: Chunk) -> object:
        """The call of a chunk that its start mark newly tells the start of, or `NO_CALL`."""
        return self.what_the_mark_tells(chunk)[0]

    def what_the_mark_tells(self, chunk: Chunk) -> tuple[object, bool]:
        """The call a start mark newly tells the start of, and whether the mark names it.

        A worker names its call in the mark. The mark tells a start when it
        names a call the chunk is out with that was not seen to start yet. A
        container can take a call seconds after that call was cancelled, and
        writes its mark then: that mark is of an earlier call, and tells no
        start. A mark that names no call counts for the call that went out
        last, and for no other. Where every call of the chunk has started, or
        none has an id, the mark is not read.
        """
        out = self.calls.get(chunk) or [None]
        waits = [call for call in out if not self.has_started(chunk, call)]
        if not waits:
            return NO_CALL, False
        if out == [None]:
            return None, False
        named = self.named(chunk)
        if named is None:
            return (out[-1] if out[-1] in waits else NO_CALL), False
        return (named if named in waits else NO_CALL), True

    def is_of_its_call(self, chunk: Chunk) -> bool:
        """Whether a worker has started on the chunk for a call the chunk is out with."""
        return chunk in self.seen or self.call_the_mark_is_of(chunk) is not NO_CALL

    def longest_at_work(self, chunks: Sequence[Chunk]) -> tuple[Chunk, float] | None:
        """The one of these chunks whose worker started first, and its seconds since."""
        started = [chunk for chunk in chunks if chunk in self.started_at]
        if not started:
            return None
        first = min(started, key=self.started_at.__getitem__)
        return first, self.clock() - self.started_at[first]

    @property
    def waiting(self) -> int:
        return len(self.went_out.keys() - self.seen)

    @property
    def calls_wait(self) -> bool:
        """Whether a call of a chunk that is out was not seen to start."""
        return any(
            not self.has_started(chunk, call)
            for chunk in self.went_out
            for call in self.calls.get(chunk) or [None]
        )

    def newly_started(self) -> list[Started]:
        """The chunks seen to have started since this was last asked, each told once."""
        started, self.not_told = self.not_told, []
        return started

    def came(self, at: float) -> None:
        """A new container started on a chunk then. `came_at` is when one last did."""
        self.came_at = at if self.came_at is None else max(self.came_at, at)

    def started_in(self, chunk: Chunk, container: str | None) -> bool:
        """Takes note of the container of a chunk, and says whether it is a new one."""
        new = container is None or container not in self.containers
        if not new:
            self.later.add(chunk)
        if container:
            self.containers.add(container)
        return new

    def look(self, out: int) -> None:
        """Looks for the starts of the chunks that wait, and fails a job that stands still.

        `out` is how many chunks are handed out. While one of them renders, a
        chunk may wait for a worker as long as it takes: Modal may have fewer
        containers than the job asked for, and a worker that ends its chunk
        takes one that waits. The limit runs while nothing of the job renders.
        """
        if not self.calls_wait:
            return
        now = self.clock()
        if self.looked is not None and now - self.looked < LOOK_SECONDS:
            return
        self.looked = now
        for chunk, seconds_ago in self.started().items():
            if chunk not in self.went_out:
                continue
            call, by_its_name = self.what_the_mark_tells(chunk)
            if call is NO_CALL:
                continue
            new = self.started_in(chunk, self.container(chunk))
            self.seen.add(chunk)
            self.started_calls.setdefault(chunk, set()).add(call)
            if by_its_name:
                self.named_starts.setdefault(chunk, set()).add(call)
                self.named_at.setdefault(chunk, {}).setdefault(call, now)
            at_work = min(seconds_ago, now - self.went_out[chunk])
            if new:
                self.came(now - at_work)
            self.not_told.append(Started(chunk, at_work, new, call))
            self.started_at.setdefault(chunk, now - at_work)
        if self.minutes is None:
            return
        if out > self.waiting:
            self.rendered_at = now
            return
        for chunk, since in self.went_out.items():
            rendered_meanwhile = (
                self.rendered_at is not None and self.rendered_at > since
            )
            stands_still_since = self.rendered_at if rendered_meanwhile else since
            if chunk not in self.seen and now - stands_still_since >= self.minutes * 60:
                raise never_started(chunk, self.minutes, rendered_meanwhile)
