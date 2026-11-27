from collections.abc import Sequence

from blendercloud.backends.job_process import closed_key, content
from blendercloud.backends.modal_sweep import Register
from blendercloud.core.job import spec_key
from blendercloud.core.storage import Storage

STOP_JOBS = "--stop-jobs"


def jobs_not_ended(register: Register) -> dict[str, Storage]:
    not_ended = {}
    for job_id in sorted(register.keys()):
        storage = register.get(job_id)
        if storage is None or content(storage, spec_key(job_id)) is None:
            continue
        if content(storage, closed_key(job_id)) is None:
            not_ended[job_id] = storage
    return not_ended


def not_ended_on(app: str, job_ids: Sequence[str]) -> str:
    jobs = "1 job has" if len(job_ids) == 1 else f"{len(job_ids)} jobs have"
    return f"{jobs} not ended on the app {app} on Modal: {', '.join(job_ids)}."
