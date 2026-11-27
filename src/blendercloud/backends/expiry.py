from contextlib import suppress
from datetime import UTC, datetime, timedelta

from blendercloud.core.modal_storage import remove_staged
from blendercloud.core.storage import ObjectNotFoundError, Storage, StoredObject

JOBS = "jobs/"
JOB_FILE = "job.json"


def is_the_job_file(stored: StoredObject) -> bool:
    return stored.key.count("/") == 2 and stored.key.endswith(f"/{JOB_FILE}")


def expire(storage: Storage, keep: timedelta, now: datetime | None = None) -> list[str]:
    now = now or datetime.now(UTC)
    jobs: dict[str, list[StoredObject]] = {}
    for stored in storage.list(JOBS):
        jobs.setdefault(stored.key.split("/")[1], []).append(stored)
    expired = []
    for job_id, objects in jobs.items():
        written = [stored.modified for stored in objects]
        if None in written or now - max(written) < keep:
            continue
        remove_staged(storage, f"{JOBS}{job_id}")
        for stored in sorted(objects, key=is_the_job_file, reverse=True):
            with suppress(ObjectNotFoundError):
                storage.delete(stored.key)
        expired.append(job_id)
    return sorted(expired)
