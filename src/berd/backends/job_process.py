import uuid
from collections.abc import Callable, Collection
from enum import Enum
from pathlib import Path
from typing import Any

from berd.core.job import (
    Chunk,
    JobSpec,
    cancel_key,
    error_key,
    frames_prefix,
    job_prefix,
    new_job_id,
    spec_key,
    video_key,
)
from berd.core.storage import (
    LinkInTheWayError,
    ObjectExistsError,
    ObjectNotFoundError,
    Storage,
)
from berd.worker.stitch import FetchedFrames, stitch, tell_nobody

CANCEL = b"cancel"
RESULT = b"result"
LINK_FOUND = (
    "The job was stopped: its folder in the storage holds a link that berd did not "
    "make. berd writes nothing through a link, and nothing outside the folder of "
    "the job was changed. A scene that only renders makes no link there, so look "
    "at what this scene runs before you submit it again."
)


class JobCancelledError(Exception):
    pass


class Cancel(Enum):
    LEFT_ALONE = "the job is not cancelled"
    CANCELLED = "the job is cancelled and not closed"
    CLOSED = "the job is cancelled and closed"


class JobFailedError(Exception):
    pass


def chunk_failed(chunk: Chunk, attempts: int, reason: str) -> JobFailedError:
    return failed(f"Rendering frames {chunk.start} to {chunk.end}", attempts, reason)


def stitch_failed(attempts: int, reason: str) -> JobFailedError:
    return failed("Stitching the video", attempts, reason)


def failed(action: str, attempts: int, reason: str) -> JobFailedError:
    return JobFailedError(
        f"{action} failed, attempt {attempts} of {attempts}: {reason}"
    )


def found_a_link() -> JobFailedError:
    """The failure of a job whose storage refused a write, a move or a removal below a link."""
    return JobFailedError(LINK_FOUND)


def told_of(error: Exception) -> str:
    """What the user is told of the error a job ended with."""
    if isinstance(error, LinkInTheWayError):
        return LINK_FOUND
    return str(error) if isinstance(error, JobFailedError) else repr(error)


def open_key(job_id: str) -> str:
    return job_prefix(job_id) + "open"


def claim_key(job_id: str) -> str:
    return job_prefix(job_id) + "claim"


def closed_key(job_id: str) -> str:
    return job_prefix(job_id) + "closed"


def new_staged_video_key(job_id: str) -> str:
    return f"{job_prefix(job_id)}incoming/{uuid.uuid4().hex}/render.mp4"


def content(storage: Storage, key: str) -> bytes | None:
    try:
        return storage.get(key)
    except ObjectNotFoundError:
        return None


def claim(storage: Storage, job_id: str, ending: bytes) -> bool:
    try:
        storage.create(claim_key(job_id), ending)
    except ObjectExistsError:
        return False
    return True


def is_cancelled(storage: Storage, job_id: str) -> bool:
    return content(storage, claim_key(job_id)) == CANCEL


def mark_if_cancelled(storage: Storage, job_id: str) -> None:
    if is_cancelled(storage, job_id) and content(storage, cancel_key(job_id)) is None:
        storage.put(cancel_key(job_id), b"")


class StagingStorage:
    def __init__(
        self,
        storage: Storage,
        job_id: str,
        staged_video_key: str,
        frames_from: Storage | None = None,
    ) -> None:
        self._storage = storage
        self._video_key = video_key(job_id)
        self._error_key = error_key(job_id)
        self._staged_video_key = staged_video_key
        self._frames = frames_prefix(job_id)
        self._frames_from = frames_from or storage

    def get(self, key: str) -> bytes:
        if key.startswith(self._frames):
            return self._frames_from.get(key)
        return self._storage.get(key)

    def put(self, key: str, data: bytes) -> None:
        if key != self._error_key:
            self._storage.put(key, data)

    def put_file(self, key: str, source: Path) -> None:
        if key == self._video_key:
            key = self._staged_video_key
        self._storage.put_file(key, source)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._storage, name)


def stitch_staged(
    storage: Storage,
    job_id: str,
    ffmpeg: Path | str,
    staged_video_key: str,
    tell: Callable[[str], object] = tell_nobody,
    frames_from: Storage | None = None,
    fetched: FetchedFrames | None = None,
    blender: Path | str | None = None,
) -> None:
    stitch(
        StagingStorage(storage, job_id, staged_video_key, frames_from),
        job_id,
        ffmpeg=ffmpeg,
        tell=tell,
        fetched=fetched,
        blender=blender,
    )


def open_job(storage: Storage, job: JobSpec) -> str:
    job_id = new_job_id()
    storage.put(spec_key(job_id), job.to_json().encode())
    storage.put(open_key(job_id), b"")
    return job_id


def claimed_by_a_cancel(storage: Storage, job_id: str, keys: Collection[str]) -> bool:
    if claim_key(job_id) in keys:
        return is_cancelled(storage, job_id)
    return claim(storage, job_id, CANCEL) or is_cancelled(storage, job_id)


def cancel_job(storage: Storage, job_id: str) -> Cancel:
    """Cancels a job, unless it has its result.

    The claim alone decides: a job is cancelled when the cancel gets its
    claim or has it already, and left alone when the claim is another's.
    Nothing else of the job is asked. Whoever finishes a job claims it before
    its video is there, so a video without a claim finishes nothing, and a
    job that was written and never started is cancelled too and cannot start
    later.
    """
    keys = {stored.key for stored in storage.list(job_prefix(job_id))}
    if spec_key(job_id) not in keys:
        raise ObjectNotFoundError(f"No object at {spec_key(job_id)!r}")
    if not claimed_by_a_cancel(storage, job_id, keys):
        return Cancel.LEFT_ALONE
    if cancel_key(job_id) not in keys:
        storage.put(cancel_key(job_id), b"")
    return Cancel.CLOSED if closed_key(job_id) in keys else Cancel.CANCELLED


def run_job(
    storage: Storage, job_id: str, render_and_stitch: Callable[[], str]
) -> None:
    try:
        staged_video_key = render_and_stitch()
    except JobCancelledError:
        pass
    except Exception as error:
        if claim(storage, job_id, RESULT):
            storage.put(error_key(job_id), told_of(error).encode())
    else:
        if claim(storage, job_id, RESULT):
            try:
                storage.rename(staged_video_key, video_key(job_id))
            except LinkInTheWayError:
                storage.put(error_key(job_id), LINK_FOUND.encode())
    mark_if_cancelled(storage, job_id)
    storage.put(closed_key(job_id), b"")
