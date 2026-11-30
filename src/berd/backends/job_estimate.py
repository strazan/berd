import json
import re
from collections.abc import Collection, Sequence

from berd.backends.cost_limit import (
    LEFT_ALONE_SECONDS,
    RAISE_THE_LIMIT,
    about,
    dollars,
    outside_chunks,
)
from berd.backends.job_gpus import in_words
from berd.backends.job_process import JobFailedError
from berd.core.job import (
    Chunk,
    Estimate,
    JobSpec,
    frame_key,
    frame_times_key,
    frame_times_prefix,
    frames_prefix,
    video_seconds,
)
from berd.core.storage import ObjectNotFoundError, Storage

TEST_FRAMES = 3
SHARE_WITH_ALL_WORKERS = 0.25
LEFT_FOR_ONE_WORKER = 12
SECONDS_WITH_ALL_WORKERS = 60.0
OF_A_CHUNK = re.compile(r"frames_(\d+)_(\d+)\.json")
WRITTEN_AFTER = "written_after"
STORED_WITHIN = "stored_within"


def keep_frame_times(
    storage: Storage,
    job_id: str,
    chunk: Chunk,
    written_after: Sequence[float],
    stored_within: float = 0.0,
) -> None:
    """Keeps when a chunk's first frames were written, and the longest one waited to be stored."""
    storage.put_all(frame_times_to_keep(job_id, chunk, written_after, stored_within))


def frame_times_to_keep(
    job_id: str,
    chunk: Chunk,
    written_after: Sequence[float],
    stored_within: float = 0.0,
) -> dict[str, bytes]:
    """What `keep_frame_times` stores, as the object it is, for a write that takes it along."""
    told = {
        WRITTEN_AFTER: [round(seconds, 3) for seconds in written_after],
        STORED_WITHIN: round(stored_within, 3),
    }
    return {frame_times_key(job_id, chunk): json.dumps(told).encode()}


def told_in(storage: Storage, key: str) -> tuple[list[float], float] | None:
    """The frame times a chunk kept and its wait for storage, which is 0 where it kept none."""
    try:
        told = json.loads(storage.get(key))
    except (ValueError, ObjectNotFoundError):
        return None
    times, within = told, 0.0
    if isinstance(told, dict):
        times, within = told.get(WRITTEN_AFTER), told.get(STORED_WITHIN, 0.0)
    if (
        isinstance(times, list)
        and times
        and all(type(seconds) in (int, float) for seconds in [*times, within])
    ):
        return times, max(0.0, within)
    return None


def frame_times_in(storage: Storage, key: str) -> list[float] | None:
    told = told_in(storage, key)
    return told[0] if told else None


def longest_write(storage: Storage, job_id: str) -> float:
    """The longest any chunk of a job has told that a frame waited from written to stored."""
    told = (
        told_in(storage, stored.key)
        for stored in storage.list(frame_times_prefix(job_id))
    )
    return max((found[1] for found in told if found), default=0.0)


def first_frame_times(storage: Storage, job_id: str) -> list[float] | None:
    for stored in storage.list(frame_times_prefix(job_id)):
        times = frame_times_in(storage, stored.key)
        if times:
            return times
    return None


def has_a_frame(storage: Storage, job_id: str, chunks: Collection[Chunk]) -> bool:
    """Whether storage holds a frame of one of these chunks."""
    stored = {held.key for held in storage.list(frames_prefix(job_id))}
    return any(
        frame_key(job_id, frame) in stored for chunk in chunks for frame in chunk.frames
    )


def share_with_all_workers(at_work: int) -> float:
    """The share of its limit a job may spend on all its workers with no frame stored.

    A quarter, for up to four workers. For more it is the share at which what
    is left of the limit is twelve times what each worker has had, as it is for
    four: one worker then has as long to its three frames as it has there, and
    many workers are not stopped before a first frame can come.
    """
    return max(SHARE_WITH_ALL_WORKERS, at_work / (at_work + LEFT_FOR_ONE_WORKER))


def frames_to_tell(chunk: Chunk) -> int:
    """After how many frames a chunk tells its frame times: three, or all it has."""
    return min(TEST_FRAMES, len(chunk.frames))


def seconds_a_frame(stored_after: Sequence[float]) -> float:
    """The time between the frames a chunk told.

    A chunk of one frame cannot tell its start from its frame, so its one time
    is taken for the frame, start and all.
    """
    if len(stored_after) == 1:
        return stored_after[0]
    return (stored_after[-1] - stored_after[0]) / (len(stored_after) - 1)


def start_of_a_chunk(stored_after: Sequence[float]) -> float:
    """What a chunk took before its first frame beyond the time of a frame."""
    return max(0.0, stored_after[0] - seconds_a_frame(stored_after))


def start_of_a_later_chunk(
    storage: Storage,
    job_id: str,
    later: Collection[Chunk],
    first: Sequence[float] = (),
) -> float | None:
    """The start of one of these chunks, once one of them has written its frame times.

    `first` is what the first chunk told. A later chunk of one frame is held
    against its time of a frame: where that one time was a frame with the start
    of a new container, a later chunk takes less, and its start is below zero.
    """
    prefix = frame_times_prefix(job_id)
    for stored in storage.list(prefix):
        frames = OF_A_CHUNK.fullmatch(stored.key.removeprefix(prefix))
        if frames and Chunk(int(frames[1]), int(frames[2])) in later:
            times = frame_times_in(storage, stored.key)
            if times and len(times) == 1 and first:
                return times[0] - seconds_a_frame(first)
            if times:
                return start_of_a_chunk(times)
    return None


def estimate_from(
    spec: JobSpec,
    stored_after: Sequence[float],
    elapsed: float,
    workers: int,
    worker_second: float,
    job_second: float,
    spent: float = 0.0,
    containers: int = 0,
    later_start: float = 0.0,
    write: float = 0.0,
    seconds_outside: float = LEFT_ALONE_SECONDS,
    at_work: float | None = None,
    to_start_again: int = 0,
    frames_left: int | None = None,
) -> Estimate:
    """The whole job, from the first frames of a chunk.

    What is left to render is the whole job less what its workers have done.
    `at_work` is that: the seconds the count has seen workers at work on
    chunks. A worker that waits for a container has done nothing, and one that
    started late has done less than the one whose frames these are. Where it
    is not told, every first chunk is taken to be as far as that one.

    `to_start_again` is how many chunks were taken from their workers until
    the job had its estimate: each starts again as that chunk started, in a
    container of its own, and what its worker had done is not in `at_work`.

    The seconds are for the job on all the workers it asked for, whether or
    not each has a container yet.

    `frames_left` says how many frames are still to render where that is
    known: none, for a job whose chunks have all ended.
    """
    per_frame = seconds_a_frame(stored_after)
    start = start_of_a_chunk(stored_after)
    chunks = len(spec.chunks())
    at_once = min(workers, chunks)
    there = max(0, at_once - to_start_again)
    if at_work is None:
        at_work = there * (start + len(stored_after) * per_frame)
    if frames_left is None:
        whole = len(spec.frames) * per_frame + at_once * start
        of_the_first_chunks = max(0.0, whole - at_work, (at_once - there) * start)
    else:
        of_the_first_chunks = frames_left * per_frame
    rendering = max(
        0.0, of_the_first_chunks + (chunks - at_once) * later_start + chunks * write
    )
    left = rendering / at_once + video_seconds(len(spec.frames))
    to_start = outside_chunks(
        max(0, at_once - min(containers, there)), worker_second, seconds_outside
    )
    cost = spent + to_start + rendering * worker_second + left * job_second
    return Estimate(
        seconds=round(elapsed + left),
        cost=round(cost, 4),
        frames=len(stored_after),
        seconds_per_frame=round(per_frame, 3),
    )


def told(seconds: float) -> str:
    """The seconds of a frame as a sentence says them: to three figures, two places at the most."""
    places = 0 if seconds >= 100 else 1 if seconds >= 10 else 2
    rounded = f"{round(seconds, places):.{places}f}"
    if "." in rounded:
        rounded = rounded.rstrip("0").rstrip(".")
    return "under 0.01" if rounded == "0" and seconds > 0 else rounded


def above_the_limit(
    estimate: Estimate, limit: float, gpus: Sequence[str] = ()
) -> JobFailedError:
    on_a_gpu = f" on workers with {in_words(gpus)}" if gpus else ""
    took = (
        f"The first frame took {told(estimate.seconds_per_frame)} seconds"
        if estimate.frames == 1
        else f"The first {estimate.frames} frames took "
        f"{told(estimate.seconds_per_frame)} seconds each"
    )
    return JobFailedError(
        f"{took}{on_a_gpu}. At that rate the whole job costs about "
        f"{about(estimate.cost)}, which is above its cost limit of "
        f"{dollars(limit)}, so the job was stopped. {RAISE_THE_LIMIT}"
    )
