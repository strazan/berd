from collections.abc import Sequence

from blendercloud.backends.cost_limit import RAISE_THE_LIMIT, about, dollars
from blendercloud.backends.job_process import JobFailedError
from blendercloud.core.job import Chunk, Estimate, JobSpec

TEST_FRAMES = 3


def first_frames(spec: JobSpec) -> Chunk | None:
    if len(spec.frames) <= TEST_FRAMES:
        return None
    return Chunk(spec.frame_start, spec.frame_start + TEST_FRAMES - 1)


def estimate_from(
    spec: JobSpec,
    stored_after: Sequence[float],
    call_seconds: float,
    workers: int,
    worker_second: float,
    job_second: float,
    spent: float = 0.0,
) -> Estimate | None:
    if len(stored_after) < 2:
        return None
    per_frame = (stored_after[-1] - stored_after[0]) / (len(stored_after) - 1)
    start_of_a_chunk = max(0.0, stored_after[0] - per_frame)
    start_of_a_worker = max(0.0, call_seconds - stored_after[-1])
    chunks = len(spec.chunks())
    at_once = min(workers, chunks)
    rendering = (
        len(spec.frames) - len(stored_after)
    ) * per_frame + chunks * start_of_a_chunk
    left = start_of_a_worker + rendering / at_once
    cost = (
        spent
        + (rendering + at_once * start_of_a_worker) * worker_second
        + left * job_second
    )
    return Estimate(
        seconds=round(call_seconds + left),
        cost=round(cost, 4),
        frames=len(stored_after),
        seconds_per_frame=round(per_frame, 3),
    )


def above_the_limit(estimate: Estimate, limit: float) -> JobFailedError:
    return JobFailedError(
        f"The first {estimate.frames} frames took {estimate.seconds_per_frame:g} "
        f"seconds each. At that rate the whole job costs about "
        f"{about(estimate.cost)}, which is above its cost limit of "
        f"{dollars(limit)}, so no more frames were rendered. {RAISE_THE_LIMIT}"
    )
