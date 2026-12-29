import json
from dataclasses import asdict
from datetime import UTC, datetime
from functools import partial
from typing import Any

import modal
from modal.exception import NotFoundError

from berd import job_cost, workstation
from berd.backends.base import job_status
from berd.backends.job_gpus import cards_of
from berd.backends.modal_app import job_second, worker_second
from berd.backends.modal_deploy import jobs_on_the_app
from berd.backends.modal_jobs import NotEnded, named
from berd.backends.modal_memory import Resolution, chunk_memory_mib, job_memory_mib
from berd.backends.modal_prices import NoPriceError
from berd.core.job import RUNNING, JobError, JobSpec, JobStatus, spec_key
from berd.core.snapshot import SnapshotError, read_manifest
from berd.core.storage import InvalidKeyError, ObjectNotFoundError, Storage
from berd.core.time_limit import TookTooLongError, within
from berd.workstation import (
    SANDBOX,
    WorkstationError,
    asked,
    dollars_per_hour,
    dollars_per_hour_every_core_busy,
    one_line,
    output_of,
)

ANSWER_SECONDS = 60.0
SESSION_SECONDS = 20.0
SECONDS_IN_A_MINUTE = 60
MINUTES_IN_AN_HOUR = 60
RUNNING_WORKSTATION = "running"
STARTING_WORKSTATION = "starting"


def what_runs() -> dict[str, Any]:
    not_ended = asked(
        ANSWER_SECONDS,
        "the jobs that have not ended were looked for",
        "Try again.",
        jobs_on_the_app,
    )
    jobs, not_read = jobs_that_have_not_ended(not_ended)
    sandboxes = asked(
        ANSWER_SECONDS,
        "the workstations were looked for",
        "Try again.",
        sandboxes_of_the_workstations,
    )
    workstations = [workstation_that_runs(sandbox) for sandbox in sandboxes]
    return {
        "jobs": jobs,
        "jobs_not_read": not_read,
        "workstations": workstations,
        "dollars_per_minute_at_most": a_minute_of_all(jobs, workstations),
        "nothing_runs": not (jobs or not_read or workstations),
    }


def a_minute_of_all(
    jobs: list[dict[str, Any]], workstations: list[dict[str, Any]]
) -> float:
    of_the_jobs = [job["dollars_per_minute_at_most"] or 0.0 for job in jobs]
    of_the_workstations = [
        (running["dollars_per_hour_every_core_busy"] or 0.0) / MINUTES_IN_AN_HOUR
        for running in workstations
    ]
    return round(sum(of_the_jobs) + sum(of_the_workstations), 4)


def jobs_that_have_not_ended(
    not_ended: NotEnded,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    jobs = []
    not_read = [
        {
            "job_id": job_id,
            "storage": named(unreadable.storage),
            "why": unreadable.reason,
        }
        for job_id, unreadable in not_ended.unreadable.items()
    ]
    for job_id, storage in not_ended.readable.items():
        try:
            jobs.append(job_that_has_not_ended(storage, job_id))
        except Exception as error:
            not_read.append(
                {"job_id": job_id, "storage": named(storage), "why": one_line(error)}
            )
    return jobs, not_read


def job_that_has_not_ended(storage: Storage, job_id: str) -> dict[str, Any]:
    status = job_cost.with_its_count(storage, job_id, job_status(storage, job_id))
    spec = JobSpec.from_json(storage.get(spec_key(job_id)))
    return {
        "job_id": job_id,
        "storage": named(storage),
        "state": status.state.value,
        "frames_done": status.frames_done,
        "frames_total": status.frames_total,
        "seconds_left": status.seconds_left,
        "workers": status.workers and asdict(status.workers),
        "gpu": status.gpu,
        "max_cost": status.max_cost,
        "estimated_cost": status.estimated_cost,
        "counted_cost": status.counted_cost,
        "dollars_per_minute_at_most": a_minute_at_most(
            spec, status, frame_size(storage, spec)
        ),
    }


def frame_size(storage: Storage, spec: JobSpec) -> Resolution | None:
    if spec.resolution:
        return spec.resolution
    try:
        return read_manifest(storage, spec.snapshot_id).resolution
    except (ObjectNotFoundError, InvalidKeyError, SnapshotError, JobError):
        return None


def a_minute_at_most(
    spec: JobSpec, status: JobStatus, size: Resolution | None
) -> float | None:
    if status.state not in RUNNING:
        return None
    rendering = status.workers.rendering if status.workers else 0
    try:
        of_a_worker = max(
            worker_second(card, chunk_memory_mib(size))
            for card in cards_of(spec.gpu) or (None,)
        )
    except NoPriceError:
        return None
    a_second = job_second(job_memory_mib(size)) + rendering * of_a_worker
    return round(a_second * SECONDS_IN_A_MINUTE, 4)


def sandboxes_of_the_workstations() -> list[modal.Sandbox]:
    try:
        app = modal.App.lookup(workstation.APP_NAME)
    except NotFoundError:
        return []
    return list(modal.Sandbox.list(app_id=app.app_id))


def workstation_that_runs(sandbox: modal.Sandbox) -> dict[str, Any]:
    try:
        written = within(
            SESSION_SECONDS, partial(output_of, sandbox, "cat", SANDBOX.session_file)
        )
        session = json.loads(written)
        ends_at = datetime.fromtimestamp(session["ends_at"], UTC)
    except (
        TookTooLongError,
        WorkstationError,
        modal.exception.Error,
        ValueError,
        KeyError,
        TypeError,
    ):
        return {
            "workstation": None,
            "sandbox_id": sandbox.object_id,
            "state": STARTING_WORKSTATION,
            "gpu": None,
            "ends_at": None,
            "dollars_per_hour": None,
            "dollars_per_hour_every_core_busy": None,
            "stop": None,
        }
    name = session.get("name")
    return {
        "workstation": name,
        "sandbox_id": sandbox.object_id,
        "state": RUNNING_WORKSTATION,
        "gpu": session.get("gpu"),
        "ends_at": ends_at.isoformat(timespec="seconds"),
        "dollars_per_hour": dollars_per_hour(session),
        "dollars_per_hour_every_core_busy": dollars_per_hour_every_core_busy(session),
        "stop": f"berd down --name {name}" if name else None,
    }
