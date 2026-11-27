import math
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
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
    MAX_WORKERS,
    WORKER_PLATFORM,
    chunk_task_name,
    reason_of,
)
from blendercloud.backends.modal_prices import NoPriceError, gpu_second
from blendercloud.core.blender_lock import pinned_blenders
from blendercloud.core.job import JobError, JobSpec, JobStatus, job_prefix
from blendercloud.core.storage import Storage

DEPLOY = "Run `bcloud deploy`, then submit again."
DEFAULT_MAX_WORKERS = 4
DEFAULT_MAX_COST = 1.0
MAX_WORKERS_VARIABLE = "BLENDERCLOUD_MAX_WORKERS"
MAX_COST_VARIABLE = "BLENDERCLOUD_MAX_COST"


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
    max_workers: int = DEFAULT_MAX_WORKERS
    max_cost: float = DEFAULT_MAX_COST
    find_function: Callable[[str, str], Any] = modal.Function.from_name
    find_call: Callable[[str], Any] = modal.FunctionCall.from_id

    def check(self, job: JobSpec) -> None:
        self._with_limits(job)
        if self.max_workers > MAX_WORKERS:
            raise CannotRunJobError(
                f"A job on Modal renders on {MAX_WORKERS} workers at most, and "
                f"{self.max_workers} were asked for. Ask for {MAX_WORKERS} or fewer."
            )
        try:
            gpu_second(self.gpu)
        except NoPriceError as error:
            raise CannotRunJobError(str(error)) from error
        self._look_up(
            JOB_PROCESS,
            f"The app {self.app} is not in the Modal workspace of the token. {DEPLOY}",
        )
        self._look_up(
            chunk_task_name(job.blender_version), self._no_worker(job.blender_version)
        )

    def submit(self, job: JobSpec) -> str:
        job_id = open_job(self.storage, self._with_limits(job))
        try:
            call = self.find_function(self.app, JOB_PROCESS).spawn(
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

    def _with_limits(self, job: JobSpec) -> JobSpec:
        return replace(job, max_workers=self.max_workers, max_cost=self.max_cost)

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


def limit_setting(
    given: float | None,
    variable: str,
    kind: Callable[[str], float],
    default: float,
    environment: Mapping[str, str],
) -> Any:
    if given is not None:
        return given
    text = environment.get(variable)
    if not text:
        return default
    try:
        limit = kind(text)
    except ValueError:
        limit = 0
    if not 0 < limit < math.inf:
        raise JobError(f"{variable} is {text!r}, and must be a number above 0.")
    return limit


def modal_backend(
    storage: Storage,
    max_workers: int | None = None,
    max_cost: float | None = None,
    environment: Mapping[str, str] = os.environ,
) -> ModalBackend:
    return ModalBackend(
        storage,
        max_workers=limit_setting(
            max_workers, MAX_WORKERS_VARIABLE, int, DEFAULT_MAX_WORKERS, environment
        ),
        max_cost=limit_setting(
            max_cost, MAX_COST_VARIABLE, float, DEFAULT_MAX_COST, environment
        ),
    )
