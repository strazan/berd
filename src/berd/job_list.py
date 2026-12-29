from collections.abc import Collection, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any

from berd import job_cost
from berd.backends.expiry import JOB_FILE, JOBS
from berd.backends.modal_jobs import named
from berd.core.job import (
    JOB_ID_PATTERN,
    Estimate,
    JobError,
    JobSpec,
    ended_by_its_keys,
    estimate_key,
    spec_key,
    status_from_keys,
    with_times,
)
from berd.core.storage import ObjectNotFoundError, Storage, StoredObject

DEFAULT_LIMIT = 20
READ_AT_ONCE = 8
NO_TIME = datetime.min.replace(tzinfo=UTC)


def jobs(
    storage: Storage,
    limit: int = DEFAULT_LIMIT,
    running: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    listed = objects_by_job(storage.list(JOBS))
    if running:
        listed = {
            job_id: objects
            for job_id, objects in listed.items()
            if not ended_by_its_keys(job_id, (stored.key for stored in objects))
        }
    newest_first = sorted(
        listed,
        key=lambda job_id: (submitted_at(job_id, listed[job_id]) or NO_TIME, job_id),
        reverse=True,
    )
    shown = newest_first[:limit]
    with_a_kept_cost = job_cost.jobs_with_a_kept_cost(storage)
    with ThreadPoolExecutor(READ_AT_ONCE) as readers:
        read = list(
            readers.map(
                lambda job_id: described(
                    storage, job_id, listed[job_id], now, with_a_kept_cost
                ),
                shown,
            )
        )
    still_there = [job for job in read if job is not None]
    return {
        "storage": named(storage),
        "jobs": [job for job in still_there if "why" not in job],
        "more": len(newest_first) > len(shown),
        "unreadable": [job for job in still_there if "why" in job],
    }


def objects_by_job(objects: Sequence[StoredObject]) -> dict[str, list[StoredObject]]:
    by_folder: dict[str, list[StoredObject]] = {}
    for stored in objects:
        by_folder.setdefault(stored.key.split("/")[1], []).append(stored)
    return {
        folder: of_the_folder
        for folder, of_the_folder in by_folder.items()
        if JOB_ID_PATTERN.fullmatch(folder)
        and any(stored.key == f"{JOBS}{folder}/{JOB_FILE}" for stored in of_the_folder)
    }


def submitted_at(job_id: str, objects: Sequence[StoredObject]) -> datetime | None:
    key = spec_key(job_id)
    return next((stored.modified for stored in objects if stored.key == key), None)


def described(
    storage: Storage,
    job_id: str,
    objects: Sequence[StoredObject],
    now: datetime,
    with_a_kept_cost: Collection[str],
) -> dict[str, Any] | None:
    try:
        spec = JobSpec.from_json(storage.get(spec_key(job_id)))
    except ObjectNotFoundError:
        return None
    except JobError as error:
        return {"job_id": job_id, "why": str(error)}
    keys = [stored.key for stored in objects]
    written = {stored.key: stored.modified for stored in objects if stored.modified}
    status = with_times(
        status_from_keys(job_id, spec, keys), job_id, spec, written, now
    )
    submitted = submitted_at(job_id, objects)
    counted = job_cost.counted_of_a_listed_job(
        storage, job_id, status.state, with_a_kept_cost
    )
    return {
        "job_id": job_id,
        "state": status.state.value,
        "submitted_at": submitted and submitted.isoformat(timespec="seconds"),
        "seconds_running": status.seconds_running,
        "frames_done": status.frames_done,
        "frames_total": status.frames_total,
        "gpu": spec.gpu,
        "max_cost": spec.max_cost,
        "estimated_cost": estimated_cost(storage, job_id, keys),
        "counted_cost": counted and counted.cost,
        "counted_final": counted and counted.final,
    }


def estimated_cost(
    storage: Storage, job_id: str, keys: Collection[str]
) -> float | None:
    if estimate_key(job_id) not in keys:
        return None
    try:
        estimate = Estimate.from_json(storage.get(estimate_key(job_id)))
    except ObjectNotFoundError:
        return None
    return estimate and estimate.cost
