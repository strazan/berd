from collections.abc import Sequence
from functools import partial
from typing import Any

import modal

from berd.backends.base import job_status
from berd.backends.modal_deploy import jobs_on_the_app, stop_job
from berd.backends.modal_jobs import NotEnded, named
from berd.core.storage import Storage
from berd.core.time_limit import TookTooLongError, within
from berd.what_runs import (
    ANSWER_SECONDS,
    sandboxes_of_the_workstations,
    workstation_that_runs,
)
from berd.workstation import asked, one_line

NOTHING_WAS_STOPPED = "Nothing was stopped. Try again."
AGAIN = "Run `berd stop --all` again."


def stop_all() -> dict[str, Any]:
    not_ended = asked(
        ANSWER_SECONDS,
        "the jobs that have not ended were looked for",
        NOTHING_WAS_STOPPED,
        jobs_on_the_app,
    )
    sandboxes = asked(
        ANSWER_SECONDS,
        "the workstations were looked for",
        NOTHING_WAS_STOPPED,
        sandboxes_of_the_workstations,
    )
    jobs, jobs_left = jobs_stopped(not_ended)
    workstations, workstations_left = workstations_stopped(sandboxes)
    return {
        "jobs_stopped": jobs,
        "workstations_stopped": workstations,
        "not_stopped": [*jobs_left, *workstations_left],
    }


def no_answer(what: str) -> str:
    return (
        f"Modal did not answer within {ANSWER_SECONDS:g} seconds when {what} was "
        "to be stopped."
    )


def jobs_stopped(
    not_ended: NotEnded,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    stopped = []
    left = [
        {
            "job_id": job_id,
            "storage": named(unreadable.storage),
            "why": unreadable.reason,
        }
        for job_id, unreadable in not_ended.unreadable.items()
    ]
    for job_id, storage in not_ended.readable.items():
        try:
            stopped.append(job_stopped(storage, job_id))
        except TookTooLongError:
            why = no_answer(f"job {job_id}")
            left.append({"job_id": job_id, "storage": named(storage), "why": why})
        except Exception as error:
            why = one_line(error)
            left.append({"job_id": job_id, "storage": named(storage), "why": why})
    return stopped, left


def job_stopped(storage: Storage, job_id: str) -> dict[str, Any]:
    within(ANSWER_SECONDS, partial(stop_job, storage, job_id))
    return {
        "job_id": job_id,
        "storage": named(storage),
        "state": job_status(storage, job_id).state.value,
    }


def workstations_stopped(
    sandboxes: Sequence[modal.Sandbox],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    stopped, left = [], []
    for sandbox in sandboxes:
        found = {
            "workstation": workstation_that_runs(sandbox)["workstation"],
            "sandbox_id": sandbox.object_id,
        }
        try:
            within(ANSWER_SECONDS, partial(sandbox.terminate, wait=True))
        except TookTooLongError:
            left.append(found | {"why": no_answer("the workstation")})
        except modal.exception.Error as error:
            left.append(found | {"why": one_line(error)})
        else:
            stopped.append(found)
    return stopped, left


def said_of_what_is_left(left: Sequence[dict[str, Any]]) -> str:
    jobs = sum("job_id" in one for one in left)
    workstations = len(left) - jobs
    counted = [
        f"{count} {name}{'' if count == 1 else 's'}"
        for count, name in ((jobs, "job"), (workstations, "workstation"))
        if count
    ]
    was = "was" if len(left) == 1 else "were"
    return (
        f"{' and '.join(counted)} {was} not stopped and may still run and cost: "
        f"not_stopped says why. {AGAIN}"
    )
