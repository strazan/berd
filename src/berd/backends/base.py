from dataclasses import replace
from datetime import UTC, datetime
from typing import Protocol

from berd.core.job import (
    FROM_A_CHUNK,
    FROM_A_FIRST_FRAME,
    Estimate,
    JobSpec,
    JobState,
    JobStatus,
    error_key,
    estimate_key,
    job_prefix,
    left_by_the_estimate_too,
    rendered_on,
    spec_key,
    status_from_keys,
    waiting_for_a_worker,
    with_times,
    workers_of,
)
from berd.core.storage import Storage


class CannotRunJobError(Exception):
    pass


class RenderBackend(Protocol):
    def check(self, job: JobSpec) -> None: ...

    def submit(self, job: JobSpec) -> str: ...

    def status(self, job_id: str) -> JobStatus: ...

    def cancel(self, job_id: str) -> None: ...


def job_status(storage: Storage, job_id: str, now: datetime | None = None) -> JobStatus:
    now = now or datetime.now(UTC)
    spec = JobSpec.from_json(storage.get(spec_key(job_id)))
    objects = storage.list(job_prefix(job_id))
    keys = [stored.key for stored in objects]
    error = None
    if error_key(job_id) in keys:
        error = storage.get(error_key(job_id)).decode(errors="replace")
    written = {stored.key: stored.modified for stored in objects if stored.modified}
    status = status_from_keys(job_id, spec, keys, error)
    status = replace(
        status,
        rendered_on=rendered_on(job_id, keys, storage.get),
        gpu=spec.gpu,
        max_cost=spec.max_cost,
    )
    status = with_times(status, job_id, spec, written, now)
    if status.state is JobState.RENDERING:
        waiting = waiting_for_a_worker(job_id, written, now)
        workers = workers_of(job_id, spec, keys)
        status = replace(status, waiting_for_a_worker=waiting, workers=workers)
    if estimate_key(job_id) not in keys:
        return status
    estimate = Estimate.from_json(storage.get(estimate_key(job_id)))
    if estimate is None:
        return status
    status = left_by_the_estimate_too(
        status, estimate, written.get(estimate_key(job_id)), now
    )
    return replace(
        status,
        estimated_seconds=estimate.seconds,
        estimated_cost=estimate.cost,
        estimated_from=FROM_A_FIRST_FRAME if estimate.first_frame else FROM_A_CHUNK,
    )
