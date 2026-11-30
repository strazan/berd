import queue
import tempfile
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from berd.core.job import (
    RUNNING,
    JobSpec,
    JobState,
    JobStatus,
    frame_key,
    frame_name,
    job_prefix,
    rendered_frames,
    spec_key,
    status_from_keys,
    video_key,
)
from berd.core.storage import Storage
from berd.core.time_limit import Moving, TookTooLongError, within
from berd.operations import OperationError, known_job

FOLDER_OF_A_JOB = "berd-{job_id}"
FRAMES_FOLDER = "frames"
VIDEO_NAME = "render.mp4"
STAGING_PREFIX = ".fetching-"
FETCHED_AT_ONCE = 4
SILENT_SECONDS = 60.0
STOP_SECONDS = 5.0
PROGRESS_SECONDS = 5.0
UNITS = ((1000**3, "GB", 2), (1000**2, "MB", 1), (1000, "kB", 1), (1, "bytes", 0))
STATES = {
    JobState.RENDERING: "is still rendering",
    JobState.STITCHING: "is still making its video",
    JobState.DONE: "is done",
    JobState.FAILED: "failed",
    JobState.CANCELLED: "was cancelled",
}

Say = Callable[[str], object]


class Stopped(Exception):
    pass


@dataclass(frozen=True)
class JobFile:
    key: str
    size: int
    path: Path

    def is_there(self) -> bool:
        return self.path.is_file() and self.path.stat().st_size == self.size


@dataclass(frozen=True)
class StoredJob:
    """What storage holds of a job, and where each file of it goes in a folder."""

    job_id: str
    folder: Path
    status: JobStatus
    frames: tuple[JobFile, ...]
    video: JobFile | None

    @property
    def files(self) -> tuple[JobFile, ...]:
        return self.frames + ((self.video,) if self.video else ())

    @property
    def state(self) -> str:
        return STATES[self.status.state]


class Progress:
    def __init__(self, files: int, size: int, say: Say) -> None:
        self.files, self.size, self.say = files, size, say
        self.files_done = self.bytes_done = 0
        self.told = time.monotonic()
        self.lock = threading.Lock()

    def arrived(self, count: int) -> None:
        with self.lock:
            self.bytes_done += count
            self._tell()

    def one_more_file(self) -> None:
        with self.lock:
            self.files_done += 1
            self._tell()

    def _tell(self) -> None:
        if time.monotonic() - self.told >= PROGRESS_SECONDS:
            self.told = time.monotonic()
            self.say(
                f"{of_size(self.bytes_done, self.size)}, "
                f"{self.files_done} of {self.files} files"
            )


def fetch(storage: Storage, job_id: str, folder: Path | None, say: Say) -> str:
    """Fetches what storage holds of a job into a folder, and gives the line that ends it."""
    folder = (folder or Path(FOLDER_OF_A_JOB.format(job_id=job_id))).absolute()
    job = stored_job(storage, job_id, folder)
    if not job.files:
        raise OperationError(
            f"Storage holds no frame and no video of job {job_id}, which {job.state}."
        )
    missing = [file for file in job.files if not file.is_there()]
    for line in said_before(job, missing):
        say(line)
    if missing:
        fetch_files(storage, missing, folder, say)
    return said_at_the_end(job)


def stored_job(storage: Storage, job_id: str, folder: Path) -> StoredJob:
    with known_job(job_id):
        spec = JobSpec.from_json(storage.get(spec_key(job_id)))
    sizes = {stored.key: stored.size for stored in storage.list(job_prefix(job_id))}
    frames = tuple(
        JobFile(key, sizes[key], folder / FRAMES_FOLDER / frame_name(frame))
        for frame in sorted(rendered_frames(job_id, spec, sizes))
        for key in [frame_key(job_id, frame)]
    )
    video = None
    if video_key(job_id) in sizes:
        key = video_key(job_id)
        video = JobFile(key, sizes[key], folder / VIDEO_NAME)
    status = status_from_keys(job_id, spec, sizes)
    return StoredJob(job_id, folder, status, frames, video)


def fetch_files(
    storage: Storage, files: Sequence[JobFile], folder: Path, say: Say
) -> None:
    """Fetches the files, a few at once. A file appears in the folder whole or not at all.

    A file is written aside first, in a folder that is gone when this returns
    or raises. One of which no byte comes for a while ends the fetch. When the
    fetch ends early, it says at once how many files came, and no file is
    moved to its name after that. The files that were coming are stopped the
    next time bytes of them arrive, and are waited for a few seconds.
    """
    progress = Progress(len(files), sum(file.size for file in files), say)
    stop = threading.Event()
    moves_a_file_in = threading.Lock()
    todo: queue.SimpleQueue[JobFile] = queue.SimpleQueue()
    ended: queue.SimpleQueue[BaseException | None] = queue.SimpleQueue()

    def fetch_one(file: JobFile, staging: Path) -> None:
        moving = Moving()

        def arrived(count: int) -> None:
            if stop.is_set():
                raise Stopped
            moving()
            progress.arrived(count)

        staged = staging / file.path.name
        try:
            get = partial(storage.get_file, file.key, staged, arrived)
            within(SILENT_SECONDS, get, moving=moving)
        except TookTooLongError as error:
            raise OperationError(
                f"No byte of {file.path.name} came for {SILENT_SECONDS:g} seconds, "
                "so the fetch was ended."
            ) from error
        with moves_a_file_in:
            if stop.is_set():
                raise Stopped
            staged.replace(file.path)
            progress.one_more_file()

    def fetch_until_none_is_left(staging: Path) -> None:
        while not stop.is_set():
            try:
                file = todo.get_nowait()
            except queue.Empty:
                return
            try:
                fetch_one(file, staging)
            except BaseException as error:
                ended.put(error)
                return
            ended.put(None)

    for file in files:
        file.path.parent.mkdir(parents=True, exist_ok=True)
        todo.put(file)
    with tempfile.TemporaryDirectory(
        dir=folder, prefix=STAGING_PREFIX, ignore_cleanup_errors=True
    ) as staging:
        fetching = [
            threading.Thread(
                target=fetch_until_none_is_left, args=(Path(staging),), daemon=True
            )
            for _ in range(min(FETCHED_AT_ONCE, len(files)))
        ]
        try:
            for thread in fetching:
                thread.start()
            for _ in files:
                error = ended.get()
                if error is not None:
                    raise error
        except BaseException:
            with moves_a_file_in:
                stop.set()
            say(
                f"Ended after {progress.files_done} of {len(files)} files. What "
                f"came is in {folder}, and the same command fetches the rest."
            )
            raise
        finally:
            stop.set()
            wait_until = time.monotonic() + STOP_SECONDS
            for thread in fetching:
                if thread.is_alive():
                    thread.join(max(0, wait_until - time.monotonic()))


def said_before(job: StoredJob, missing: Sequence[JobFile]) -> list[str]:
    stored = (
        f"Job {job.job_id} {job.state}. "
        f"Storage holds {named(job)} of it, {size_of(job.files)}."
    )
    if not missing:
        return [stored, f"All of that is in {job.folder} already."]
    fetching = (
        f"Fetching {counted(missing, job)}, {size_of(missing)}, into {job.folder}."
    )
    there = [file for file in job.files if file not in missing]
    if there:
        fetching += f" Left out, because already there: {counted(there, job)}."
    return [stored, fetching]


def said_at_the_end(job: StoredJob) -> str:
    has = f"{job.folder} has {named(job)} of job {job.job_id}"
    if job.status.state is JobState.DONE:
        return f"{has}."
    if job.status.state in RUNNING:
        return f"{has}, which {job.state}. The same command fetches the rest later."
    return f"{has}, which {job.state}."


def named(job: StoredJob) -> str:
    frames, total = len(job.frames), job.status.frames_total
    if frames == total:
        told = "the 1 frame" if total == 1 else f"all {total} frames"
    else:
        told = f"{frames} of {total} frames"
    return with_the_video(told if frames else "", job.video is not None)


def counted(files: Sequence[JobFile], job: StoredJob) -> str:
    frames = sum(1 for file in files if file != job.video)
    told = "1 frame" if frames == 1 else f"{frames} frames"
    return with_the_video(told if frames else "", job.video in files)


def with_the_video(frames: str, video: bool) -> str:
    return " and ".join(part for part in (frames, "the video" if video else "") if part)


def size_of(files: Sequence[JobFile]) -> str:
    return of_size(None, sum(file.size for file in files))


def of_size(done: int | None, size: int) -> str:
    unit, name, digits = next(unit for unit in UNITS if size >= unit[0] or unit[0] == 1)
    whole = f"{size / unit:.{digits}f} {name}"
    return whole if done is None else f"{done / unit:.{digits}f} of {whole}"
