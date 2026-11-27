from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import modal
from modal.exception import AuthError, NotFoundError

from blendercloud.backends.base import CannotRunJobError, job_status
from blendercloud.backends.job_process import (
    cancel_job,
    closed_key,
    content,
    is_cancelled,
    open_job,
)
from blendercloud.backends.modal_app import (
    APP_NAME,
    JOB_PROCESS,
    WORKER_PLATFORM,
    chunk_task_name,
    reason_of,
    with_its_volume,
)
from blendercloud.core.blender_lock import pinned_blenders
from blendercloud.core.job import JobSpec, JobStatus, job_prefix
from blendercloud.core.storage import Storage

DEPLOY = "Run `bcloud deploy`, then submit again."


class ModalBackendError(OSError):
    pass


def call_key(job_id: str) -> str:
    return job_prefix(job_id) + "modal-call"


def modal_said(error: Exception) -> str:
    said = f"Modal said: {reason_of(error)}"
    if isinstance(error, AuthError):
        return (
            "Modal took no token from this machine. Set MODAL_TOKEN_ID and "
            f"MODAL_TOKEN_SECRET to a token of the workspace that renders. {said}"
        )
    return said


@dataclass(frozen=True)
class ModalBackend:
    storage: Storage
    app: str = APP_NAME
    gpu: str | None = None
    find_function: Callable[[str, str], Any] = modal.Function.from_name
    find_call: Callable[[str], Any] = modal.FunctionCall.from_id

    def check(self, job: JobSpec) -> None:
        self._look_up(
            JOB_PROCESS,
            f"The app {self.app} is not in the Modal workspace of the token. {DEPLOY}",
        )
        self._look_up(
            chunk_task_name(job.blender_version), self._no_worker(job.blender_version)
        )

    def submit(self, job: JobSpec) -> str:
        job_id = open_job(self.storage, job)
        try:
            job_process = self.find_function(self.app, JOB_PROCESS)
            call = with_its_volume(job_process, self.storage).spawn(
                self.storage, job_id, self.gpu
            )
        except modal.exception.Error as error:
            cancel_job(self.storage, job_id)
            self.storage.put(closed_key(job_id), b"")
            raise ModalBackendError(
                f"Modal did not start the job, so nothing renders. {modal_said(error)}"
            ) from error
        try:
            self.storage.put(call_key(job_id), call.object_id.encode())
        except BaseException:
            call.cancel()
            raise
        return job_id

    def status(self, job_id: str) -> JobStatus:
        return job_status(self.storage, job_id)

    def cancel(self, job_id: str) -> None:
        cancel_job(self.storage, job_id)
        if not is_cancelled(self.storage, job_id):
            return
        if content(self.storage, closed_key(job_id)) is not None:
            return
        call_id = content(self.storage, call_key(job_id))
        if call_id is None:
            return
        try:
            self.find_call(call_id.decode()).cancel()
        except modal.exception.Error as error:
            raise ModalBackendError(
                f"Job {job_id} is cancelled, and its call {call_id.decode()} on Modal "
                f"was not stopped, so it may still render. Cancel the job again. "
                f"{modal_said(error)}"
            ) from error
        self.storage.put(closed_key(job_id), b"")

    def _look_up(self, function: str, missing: str) -> None:
        try:
            self.find_function(self.app, function).hydrate()
        except NotFoundError as error:
            raise CannotRunJobError(missing) from error
        except modal.exception.Error as error:
            raise CannotRunJobError(modal_said(error)) from error

    def _no_worker(self, blender_version: str) -> str:
        pinned = [blender.version for blender in pinned_blenders(WORKER_PLATFORM)]
        no_worker = f"The app {self.app} on Modal has no worker with Blender"
        if blender_version in pinned:
            return f"{no_worker} {blender_version}. {DEPLOY}"
        return (
            f"{no_worker} {blender_version}, which saved the snapshot. A snapshot "
            "renders with the version that saved it. Save the snapshot from a "
            f"Blender that Modal renders with: {', '.join(pinned)}."
        )
