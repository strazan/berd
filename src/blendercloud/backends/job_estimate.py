import json
from collections.abc import Sequence

from blendercloud.backends.cost_limit import (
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
VIDEO_SECONDS = 5.0
VIDEO_SECONDS_A_FRAME = 0.03


def keep_frame_times(
    storage: Storage, job_id: str, chunk: Chunk, stored_after: Sequence[float]
) -> None:
    times = json.dumps([round(seconds, 3) for seconds in stored_after])
    storage.put(frame_times_key(job_id, chunk), times.encode())


def first_frame_times(storage: Storage, job_id: str) -> list[float] | None:
    for stored in storage.list(frame_times_prefix(job_id)):
        try:
            times = json.loads(storage.get(stored.key))
        except (ValueError, ObjectNotFoundError):
            continue
        if (
            isinstance(times, list)
            and len(times) >= 2
            and all(type(seconds) in (int, float) for seconds in times)
        ):
            return times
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
) -> Estimate:
    per_frame = (stored_after[-1] - stored_after[0]) / (len(stored_after) - 1)
    start_of_a_chunk = max(0.0, stored_after[0] - per_frame)
    chunks = len(spec.chunks())
    at_once = min(workers, chunks)
    frames_left = max(0, len(spec.frames) - at_once * len(stored_after))
    rendering = frames_left * per_frame + (chunks - at_once) * start_of_a_chunk
    left = rendering / at_once + video_seconds(len(spec.frames))
    to_start = outside_chunks(max(0, at_once - containers), worker_second)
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
