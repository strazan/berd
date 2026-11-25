from typing import Protocol

from blendercloud.core.job import (
    JobSpec,
    JobStatus,
    error_key,
    job_prefix,
    spec_key,
    status_from_keys,
)
from blendercloud.core.storage import Storage


class RenderBackend(Protocol):
    def submit(self, job: JobSpec) -> str: ...

    def status(self, job_id: str) -> JobStatus: ...

    def cancel(self, job_id: str) -> None: ...


def job_status(storage: Storage, job_id: str) -> JobStatus:
    spec = JobSpec.from_json(storage.get(spec_key(job_id)))
    keys = [stored.key for stored in storage.list(job_prefix(job_id))]
    error = None
    if error_key(job_id) in keys:
        error = storage.get(error_key(job_id)).decode(errors="replace")
    return status_from_keys(job_id, spec, keys, error)
