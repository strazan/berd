import json
import re
from collections.abc import Collection, Sequence

from blendercloud.backends.cost_limit import (
    LEFT_ALONE_SECONDS,
    RAISE_THE_LIMIT,
    about,
    dollars,
    outside_chunks,
)
from blendercloud.backends.job_process import JobFailedError
from blendercloud.core.job import (
    Chunk,
    Estimate,
    JobSpec,
    frame_times_key,
    frame_times_prefix,
)
from blendercloud.core.storage import ObjectNotFoundError, Storage

TEST_FRAMES = 3
OF_A_CHUNK = re.compile(r"frames_(\d+)_(\d+)\.json")
WRITTEN_AFTER = "written_after"
STORED_WITHIN = "stored_within"
VIDEO_SECONDS = 5.0
VIDEO_SECONDS_A_FRAME = 0.03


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
        and len(times) >= 2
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


def seconds_a_frame(stored_after: Sequence[float]) -> float:
    return (stored_after[-1] - stored_after[0]) / (len(stored_after) - 1)


def start_of_a_chunk(stored_after: Sequence[float]) -> float:
    """What a chunk took before its first frame beyond the time of a frame."""
    return max(0.0, stored_after[0] - seconds_a_frame(stored_after))


def start_of_a_later_chunk(
    storage: Storage, job_id: str, later: Collection[Chunk]
) -> float | None:
    """The start of one of these chunks, once one of them has written its frame times."""
    prefix = frame_times_prefix(job_id)
    for stored in storage.list(prefix):
        frames = OF_A_CHUNK.fullmatch(stored.key.removeprefix(prefix))
        if frames and Chunk(int(frames[1]), int(frames[2])) in later:
            times = frame_times_in(storage, stored.key)
            if times:
                return start_of_a_chunk(times)
    return None


def video_seconds(frames: int) -> float:
    """From the last frame of a job on Modal to its end: the video, and closing the job."""
    return VIDEO_SECONDS + frames * VIDEO_SECONDS_A_FRAME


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
) -> Estimate:
    per_frame = seconds_a_frame(stored_after)
    chunks = len(spec.chunks())
    at_once = min(workers, chunks)
    frames_left = max(0, len(spec.frames) - at_once * len(stored_after))
    rendering = (
        frames_left * per_frame + (chunks - at_once) * later_start + chunks * write
    )
    left = rendering / at_once + video_seconds(len(spec.frames))
    to_start = outside_chunks(
        max(0, at_once - containers), worker_second, seconds_outside
    )
    cost = spent + to_start + rendering * worker_second + left * job_second
    return Estimate(
        seconds=round(elapsed + left),
        cost=round(cost, 4),
        frames=len(stored_after),
        seconds_per_frame=round(per_frame, 3),
    )


def above_the_limit(
    estimate: Estimate, limit: float, gpu: str | None = None
) -> JobFailedError:
    on_a_gpu = f" on workers with the GPU {gpu}" if gpu else ""
    return JobFailedError(
        f"The first {estimate.frames} frames took {estimate.seconds_per_frame:g} "
        f"seconds each{on_a_gpu}. At that rate the whole job costs about "
        f"{about(estimate.cost)}, which is above its cost limit of "
        f"{dollars(limit)}, so the job was stopped. {RAISE_THE_LIMIT}"
    )
