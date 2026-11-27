import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from importlib.metadata import version
from typing import Any

import modal
from modal.exception import AuthError, NotFoundError
from packaging.version import InvalidVersion, Version

from blendercloud.backends import modal_app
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
    BLENDERS_TAG,
    JOB_PROCESS,
    PACKAGE,
    VERSION_TAG,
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


def package_version() -> str:
    return version(PACKAGE)


def pinned_for_modal() -> list[str]:
    return [blender.version for blender in pinned_blenders(WORKER_PLATFORM)]


def listed(blender_versions: list[str]) -> str:
    return ", ".join(blender_versions)


UNSTAMPED = Version("0")


@dataclass(frozen=True)
class DeployedApp:
    version: Version
    blenders: tuple[str, ...]

    @classmethod
    def stamped(cls, stamp: dict[str, str]) -> "DeployedApp":
        try:
            deployed_by = Version(stamp.get(VERSION_TAG, ""))
        except InvalidVersion:
            deployed_by = UNSTAMPED
        blenders = tuple(filter(None, stamp.get(BLENDERS_TAG, "").split("_")))
        return cls(deployed_by, blenders)


@dataclass(frozen=True)
class ModalBackend:
    storage: Storage
    app: str = APP_NAME
    gpu: str | None = None
    version: str = field(default_factory=package_version)
    find_function: Callable[[str, str], Any] = modal.Function.from_name
    find_call: Callable[[str], Any] = modal.FunctionCall.from_id
    find_app: Callable[[str], Any] = modal.App.lookup
    deploy: Callable[[str], Any] = modal_app.deploy

    def check(self, job: JobSpec) -> None:
        try:
            deployed = self._deployed()
        except modal.exception.Error as error:
            raise CannotRunJobError(modal_said(error)) from error
        if self._is_behind(deployed):
            self._check_a_deploy_harms_no_job(deployed)
            if job.blender_version not in pinned_for_modal():
                raise CannotRunJobError(
                    self._no_worker(job.blender_version, pinned_for_modal())
                )
            return
        self._look_up(
            JOB_PROCESS, f"The app {self.app} on Modal has no job process. {DEPLOY}"
        )
        self._look_up(
            chunk_task_name(job.blender_version),
            self._no_worker_in(deployed, job.blender_version),
        )

    def submit(self, job: JobSpec) -> str:
        self._deploy_if_behind()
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

    def _deployed(self) -> DeployedApp | None:
        try:
            return DeployedApp.stamped(self.find_app(self.app).get_tags())
        except NotFoundError:
            return None

    def _is_behind(self, deployed: DeployedApp | None) -> bool:
        return deployed is None or deployed.version < Version(self.version)

    def _check_a_deploy_harms_no_job(self, deployed: DeployedApp | None) -> None:
        if deployed is None:
            return
        taken_away = sorted(set(deployed.blenders) - set(pinned_for_modal()))
        if taken_away:
            raise CannotRunJobError(
                f"The app {self.app} on Modal is from bcloud {deployed.version} and "
                f"has workers with Blender {listed(taken_away)}, which bcloud "
                f"{self.version} has none for. A deploy takes those workers away, "
                "and a job that renders on them fails. Run `bcloud deploy` when no "
                "job is rendering, then submit again."
            )

    def _deploy_if_behind(self) -> None:
        try:
            deployed = self._deployed()
            if not self._is_behind(deployed):
                return
            self._check_a_deploy_harms_no_job(deployed)
            print(
                f"Deploying the app {self.app} to Modal before the job is submitted. "
                "The first deploy to a workspace takes about a minute.",
                file=sys.stderr,
            )
            self.deploy(self.app)
        except CannotRunJobError as error:
            raise ModalBackendError(str(error)) from error
        except modal.exception.Error as error:
            raise ModalBackendError(
                f"Modal did not take the app {self.app}, so nothing renders. "
                f"{modal_said(error)}"
            ) from error

    def _no_worker_in(self, deployed: DeployedApp, blender_version: str) -> str:
        if deployed.version > Version(self.version):
            return (
                f"The app {self.app} on Modal is from bcloud {deployed.version}, "
                f"which is newer than this one. "
                f"{self._no_worker(blender_version, list(deployed.blenders))}"
            )
        if blender_version in pinned_for_modal():
            return (
                f"The app {self.app} on Modal has no worker with Blender "
                f"{blender_version}. {DEPLOY}"
            )
        return self._no_worker(blender_version, pinned_for_modal())

    def _no_worker(self, blender_version: str, renders_with: list[str]) -> str:
        return (
            f"Modal has no worker with Blender {blender_version}, which saved the "
            "snapshot. A snapshot renders with the version that saved it. Save the "
            f"snapshot from a Blender that Modal renders with: {listed(renders_with)}."
        )
