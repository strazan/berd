from collections.abc import Callable, Sequence
from contextlib import suppress
from datetime import UTC, datetime, timedelta

from berd.core.modal_storage import remove_folder
from berd.core.storage import ObjectNotFoundError, Storage, StoredObject

JOBS = "jobs/"
JOB_FILE = "job.json"
NOT_REMOVED = (
    "The job is past the days it is kept and could not be removed. "
    "The next expiry tries again:"
)


def is_the_job_file(stored: StoredObject) -> bool:
    return stored.key.count("/") == 2 and stored.key.endswith(f"/{JOB_FILE}")


def tell_nobody(job_id: str, what: str) -> None:
    pass


def expire(
    storage: Storage,
    keep: timedelta,
    now: datetime | None = None,
    tell: Callable[[str, str], object] = tell_nobody,
) -> list[str]:
    """Removes the jobs that nothing was written for in the time they are kept.

    Each job is removed apart from the others: one that cannot be removed is
    told with its reason and left for the next expiry, and the jobs after it
    go as they would without it.
    """
    now = now or datetime.now(UTC)
    jobs: dict[str, list[StoredObject]] = {}
    for stored in storage.list(JOBS):
        jobs.setdefault(stored.key.split("/")[1], []).append(stored)
    expired = []
    for job_id, objects in jobs.items():
        written = [stored.modified for stored in objects]
        if None in written or now - max(written) < keep:
            continue
        try:
            remove(storage, job_id, objects)
        except Exception as error:
            tell(job_id, f"{NOT_REMOVED} {error!r}")
            continue
        expired.append(job_id)
    return sorted(expired)


def remove(storage: Storage, job_id: str, objects: Sequence[StoredObject]) -> None:
    """Removes a job: its `job.json`, then its folder whole, then its other objects.

    Without its `job.json` the job is unknown, so one that is half removed
    never reads as one that renders. The folder goes next and in one piece,
    with what no listing shows, while the objects after it still name the job
    to the next expiry should the removal fail. A storage without folders
    holds only the objects, which go one by one.
    """
    first, *others = sorted(objects, key=is_the_job_file, reverse=True)
    with suppress(ObjectNotFoundError):
        storage.delete(first.key)
    remove_folder(storage, f"{JOBS}{job_id}")
    for stored in others:
        with suppress(ObjectNotFoundError):
            storage.delete(stored.key)
