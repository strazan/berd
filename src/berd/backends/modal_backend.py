import math
import os
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from functools import partial
from importlib.metadata import version
from typing import Any

import modal
from modal.exception import AuthError, NotFoundError
from packaging.version import InvalidVersion, Version

from berd.backends import modal_app
from berd.backends.base import CannotRunJobError, job_status
from berd.backends.chunk_start import DEFAULT_START_MINUTES
from berd.backends.cost_limit import about, dollars, until_the_first_look
from berd.backends.job_estimate import SECONDS_WITH_ALL_WORKERS
from berd.backends.job_gpus import DEFAULT_GPU, cards_of, job_gpu
from berd.backends.job_process import (
    Cancel,
    cancel_job,
    closed_key,
    content,
    open_job,
)
from berd.backends.modal_app import (
    APP_NAME,
    BLENDERS_TAG,
    JOB_PROCESS,
    MAX_WORKERS,
    PACKAGE,
    SOURCE_TAG,
    VERSION_TAG,
    WORKER_PLATFORM,
    ScheduleLimitError,
    chunk_task_name,
    reason_of,
    source_fingerprint,
    with_its_volume,
    worker_second,
)
from berd.backends.modal_build import keep_build
from berd.backends.modal_call import call_key
from berd.backends.modal_expiry import (
    DEFAULT_KEEP_DAYS,
    Storages,
    storages_named,
)
from berd.backends.modal_jobs import (
    STOP_JOBS,
    jobs_not_ended,
    not_ended_on,
    stops_them,
)
from berd.backends.modal_memory import (
    JOB_MEMORY_MIB,
    Resolution,
    chunk_memory_mib,
    job_memory_mib,
)
from berd.backends.modal_prices import NoPriceError, gpu_second
from berd.backends.modal_regions import JOB_REGION
from berd.backends.modal_registers import registers_of
from berd.backends.modal_sweep import Register, register_named
from berd.blender_executable import ENGINES_THAT_DRAW
from berd.core.blender_lock import pinned_blenders
from berd.core.job import JobError, JobSpec, JobStatus
from berd.core.modal_sign_in import not_signed_in
from berd.core.snapshot import SnapshotError, read_manifest
from berd.core.storage import InvalidKeyError, ObjectNotFoundError, Storage
from berd.core.time_limit import TookTooLongError, within

DEPLOY = "Run `berd deploy`, then submit again."
SUBMIT_AGAIN = "Submit the snapshot again."
ANSWER_SECONDS = 60.0
DEPLOY_SECONDS = 900.0
DEFAULT_MAX_WORKERS = 4
WORKERS_AT_ANY_LIMIT = 10
DEFAULT_MAX_COST = 1.0
JOB_GPU = DEFAULT_GPU
GPU_ENGINES = frozenset({"CYCLES", "BLENDER_EEVEE"})
KEEP_DAYS_VARIABLE = "BERD_KEEP_DAYS"
MAX_WORKERS_VARIABLE = "BERD_MAX_WORKERS"
MAX_COST_VARIABLE = "BERD_MAX_COST"
START_MINUTES_VARIABLE = "BERD_START_MINUTES"


class ModalBackendError(OSError):
    pass


def modal_said(error: Exception) -> str:
    if isinstance(error, ScheduleLimitError):
        return str(error)
    if isinstance(error, AuthError):
        return not_signed_in(error)
    return f"Modal said: {reason_of(error)}"


def stop(call: Any) -> None:
    call.cancel()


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
    source: str

    @classmethod
    def stamped(cls, stamp: dict[str, str]) -> "DeployedApp":
        try:
            deployed_by = Version(stamp.get(VERSION_TAG, ""))
        except InvalidVersion:
            deployed_by = UNSTAMPED
        blenders = tuple(filter(None, stamp.get(BLENDERS_TAG, "").split("_")))
        return cls(deployed_by, blenders, stamp.get(SOURCE_TAG, ""))


@dataclass(frozen=True)
class ModalBackend:
    storage: Storage
    app: str = APP_NAME
    gpu: str | None = None
    max_workers: int = DEFAULT_MAX_WORKERS
    max_cost: float = DEFAULT_MAX_COST
    version: str = field(default_factory=package_version)
    source: str = field(default_factory=source_fingerprint)
    find_function: Callable[[str, str], Any] = modal.Function.from_name
    find_call: Callable[[str], Any] = modal.FunctionCall.from_id
    find_app: Callable[[str], Any] = modal.App.lookup
    deploy: Callable[[str], Any] = modal_app.deploy
    answer_seconds: float = ANSWER_SECONDS
    deploy_seconds: float = DEPLOY_SECONDS
    keep_days: float = DEFAULT_KEEP_DAYS
    open_register: Callable[[], Register] | None = None
    open_storages: Callable[[], Storages] | None = None
    start_minutes: float = DEFAULT_START_MINUTES

    def check(self, job: JobSpec) -> None:
        self._with_limits(job)
        if self.max_workers > MAX_WORKERS:
            raise CannotRunJobError(
                f"A job on Modal renders on {MAX_WORKERS} workers at most, and "
                f"{self.max_workers} were asked for. Ask for {MAX_WORKERS} or fewer."
            )
        try:
            for card in cards_of(self.gpu) or [None]:
                gpu_second(card)
        except NoPriceError as error:
            raise CannotRunJobError(str(error)) from error
        try:
            self._check(job)
        except TookTooLongError as error:
            raise CannotRunJobError(
                f"{self._no_answer()} when it was asked whether it can render the "
                "job. Nothing was written or started. Try again."
            ) from error

    def _check(self, job: JobSpec) -> None:
        if self.gpu:
            self._check_a_gpu_renders_it(job)
        self._check_the_limit_pays_for_many_workers(job)
        try:
            deployed = self._deployed()
        except modal.exception.Error as error:
            raise CannotRunJobError(modal_said(error)) from error
        self._check_it_is_not_ahead(deployed)
        if self._is_behind(deployed):
            self._check_a_deploy_harms_no_job(deployed)
            self._check_no_job_is_in_flight(deployed)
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
        job = self._with_limits(job)
        self._deploy_if_behind()
        try:
            job_id = self._ask(partial(open_job, self.storage, job), self._call_off)
        except TookTooLongError as error:
            raise ModalBackendError(
                f"{self._no_answer()} when the job was to be written, so nothing "
                f"was started. {SUBMIT_AGAIN}"
            ) from error
        try:
            call = self._ask(partial(self._start, job_id, job), stop)
        except TookTooLongError as error:
            raise ModalBackendError(
                f"{self._no_answer()} when job {job_id} was to be started. "
                f"{self._called_off(job_id)} {SUBMIT_AGAIN}"
            ) from error
        except modal.exception.Error as error:
            self._called_off(job_id)
            raise ModalBackendError(
                f"Modal did not start the job, so nothing renders. {modal_said(error)}"
                f"{self._memory_asked_for(job)}"
            ) from error
        try:
            self._ask(
                partial(self.storage.put, call_key(job_id), call.object_id.encode())
            )
        except TookTooLongError as error:
            raise ModalBackendError(
                f"{self._no_answer()} when the id of the call of job {job_id} was to "
                f"be written. {self._called_off(job_id, call)} {SUBMIT_AGAIN}"
            ) from error
        except BaseException:
            call.cancel()
            raise
        return job_id

    def status(self, job_id: str) -> JobStatus:
        return job_status(self.storage, job_id)

    def cancel(self, job_id: str) -> None:
        if cancel_job(self.storage, job_id) is not Cancel.CANCELLED:
            return
        call_id = content(self.storage, call_key(job_id))
        if call_id is None:
            return
        call = call_id.decode()
        not_stopped = (
            f"Job {job_id} is cancelled, and its call {call} on Modal was not "
            "stopped, so it may still render. Cancel the job again."
        )
        try:
            self._ask(lambda: self.find_call(call).cancel())
        except TookTooLongError as error:
            raise ModalBackendError(f"{not_stopped} {self._no_answer()}.") from error
        except modal.exception.Error as error:
            raise ModalBackendError(f"{not_stopped} {modal_said(error)}") from error
        self.storage.put(closed_key(job_id), b"")

    def _ask[Answer](
        self,
        work: Callable[[], Answer],
        late: Callable[[Answer], object] | None = None,
    ) -> Answer:
        return within(self.answer_seconds, work, late)

    def _no_answer(self) -> str:
        return f"Modal did not answer within {self.answer_seconds:g} seconds"

    def _start(self, job_id: str, job: JobSpec) -> Any:
        self._register()[job_id] = self.storage
        self._storages()[self.storage] = self.keep_days
        keep_build(self.storage, job_id, self.source)
        job_process = self.find_function(self.app, JOB_PROCESS)
        memory = job_memory_mib(self._frame_size(job))
        with_its_memory = with_its_volume(
            job_process,
            self.storage,
            region=JOB_REGION,
            memory_mib=memory,
            job_id=job_id,
        )
        return with_its_memory.spawn(self.storage, job_id, self.gpu, self.start_minutes)

    def _memory_asked_for(self, job: JobSpec) -> str:
        """What the job process was asked for with, when it is more than every job has."""
        size = self._frame_size(job)
        memory = job_memory_mib(size)
        if size is None or memory <= JOB_MEMORY_MIB:
            return ""
        return (
            f" The job process was asked for with {memory:,} MiB of memory, for "
            f"the video of frames of {size[0]} by {size[1]}."
        )

    def _frame_size(self, job: JobSpec) -> Resolution | None:
        if job.resolution:
            return job.resolution
        try:
            return read_manifest(self.storage, job.snapshot_id).resolution
        except (ObjectNotFoundError, InvalidKeyError, SnapshotError):
            return None

    def _call_off(self, job_id: str) -> None:
        cancel_job(self.storage, job_id)
        self.storage.put(closed_key(job_id), b"")

    def _called_off(self, job_id: str, call: Any = None) -> str:
        try:
            if call is not None:
                self._ask(partial(stop, call))
            self._ask(partial(self._call_off, job_id))
        except (TookTooLongError, modal.exception.Error, OSError):
            return (
                f"The job could not be cancelled either, so it may render: run "
                f"`berd cancel {job_id}`."
            )
        return "The job is cancelled, so nothing renders."

    def _register(self) -> Register:
        if self.open_register is not None:
            return self.open_register()
        return register_named(registers_of(self.app)[0])

    def _storages(self) -> Storages:
        if self.open_storages is not None:
            return self.open_storages()
        return storages_named(registers_of(self.app)[1])

    def _check_a_gpu_renders_it(self, job: JobSpec) -> None:
        try:
            engine = self._ask(
                partial(read_manifest, self.storage, job.snapshot_id)
            ).engine
        except (ObjectNotFoundError, InvalidKeyError):
            return
        if engine not in GPU_ENGINES:
            raise CannotRunJobError(
                f"The snapshot renders with {ENGINES_THAT_DRAW.get(engine, engine)}, "
                "and a job is given a GPU on Modal for Cycles and EEVEE only: "
                "those two were measured there on a GPU, and no other engine was "
                "run on one yet. "
                "Submit the snapshot without a GPU, and it renders on CPU workers."
            )

    def _check_the_limit_pays_for_many_workers(self, job: JobSpec) -> None:
        """Refuses more than ten workers whose first minute the cost limit does not pay.

        Such a job would reach its limit before it has a frame, and before
        the job process looks whether to go on with one worker. Up to ten
        workers at the default limit pay for that minute with every card, so
        for them the limit is left to the job process. Of a job that names
        several cards, each worker is taken at the dearest.
        """
        workers = min(self.max_workers, len(self._with_limits(job).chunks()))
        if workers <= WORKERS_AT_ANY_LIMIT:
            return
        size = self._ask(partial(self._frame_size, job))
        memory = chunk_memory_mib(size)
        cards = cards_of(self.gpu) or [None]
        of_a_worker = max(worker_second(card, memory) for card in cards)
        held, a_minute = until_the_first_look(
            workers, of_a_worker, SECONDS_WITH_ALL_WORKERS
        )
        if self.max_cost >= held + a_minute:
            return
        enough = math.ceil((held + a_minute) * 100) / 100
        raise CannotRunJobError(
            f"The cost limit of {dollars(self.max_cost)} does not pay for the first "
            f"minute of the job's {workers} workers. They hold {about(held)} of it "
            f"for their start and stay, and a minute of them costs {about(a_minute)}, "
            "so the job would reach its limit before it has a frame. Give it a "
            f"limit of {dollars(enough)} or more, or {WORKERS_AT_ANY_LIMIT} workers "
            "or fewer: `berd submit --max-cost` and `--max-workers`, or "
            "BERD_MAX_COST and BERD_MAX_WORKERS. That limit is the least for so "
            "many workers, not what the job costs: its estimate says that once it "
            "has three frames."
        )

    def _with_limits(self, job: JobSpec) -> JobSpec:
        return replace(
            job, max_workers=self.max_workers, max_cost=self.max_cost, gpu=self.gpu
        )

    def _look_up(self, function: str, missing: str) -> None:
        try:
            self._ask(self.find_function(self.app, function).hydrate)
        except NotFoundError as error:
            raise CannotRunJobError(missing) from error
        except modal.exception.Error as error:
            raise CannotRunJobError(modal_said(error)) from error

    def _deployed(self) -> DeployedApp | None:
        try:
            return self._ask(self._stamp)
        except NotFoundError:
            return None

    def _stamp(self) -> DeployedApp:
        return DeployedApp.stamped(self.find_app(self.app).get_tags())

    def _is_behind(self, deployed: DeployedApp | None) -> bool:
        return deployed is None or (
            deployed.source != self.source and deployed.version <= Version(self.version)
        )

    def _check_it_is_not_ahead(self, deployed: DeployedApp | None) -> None:
        if (
            deployed is not None
            and deployed.source != self.source
            and deployed.version > Version(self.version)
        ):
            raise CannotRunJobError(
                f"The app {self.app} on Modal is from berd {deployed.version}, which "
                f"is newer than this berd {self.version}, so a job from here may "
                "not fit it. Upgrade berd, then submit again."
            )

    def _check_a_deploy_harms_no_job(self, deployed: DeployedApp | None) -> None:
        if deployed is None:
            return
        taken_away = sorted(set(deployed.blenders) - set(pinned_for_modal()))
        if taken_away:
            raise CannotRunJobError(
                f"The app {self.app} on Modal is from berd {deployed.version} and "
                f"has workers with Blender {listed(taken_away)}, which berd "
                f"{self.version} has none for. A deploy takes those workers away, "
                "and a job that renders on them fails. Run `berd deploy` when no "
                "job is rendering, then submit again."
            )

    def _check_no_job_is_in_flight(self, deployed: DeployedApp | None) -> None:
        if deployed is None:
            return
        not_ended = self._ask(lambda: jobs_not_ended(self._register()))
        if not_ended:
            replace_it = f"replace the app with `berd deploy {STOP_JOBS}`"
            raise CannotRunJobError(
                f"{not_ended_on(self.app, not_ended)} The app was built from "
                "other source than this berd, and a deploy over it stops every "
                "job on it. Wait until they have ended, or stop them and "
                f"{stops_them(not_ended, replace_it)} Then submit again."
            )

    def _deploy_if_behind(self) -> None:
        try:
            deployed = self._deployed()
            self._check_it_is_not_ahead(deployed)
            if not self._is_behind(deployed):
                return
            self._check_a_deploy_harms_no_job(deployed)
            self._check_no_job_is_in_flight(deployed)
            print(
                f"Deploying the app {self.app} to Modal before the job is submitted. "
                "The first deploy to a workspace takes about a minute.",
                file=sys.stderr,
            )
            within(self.deploy_seconds, partial(self.deploy, self.app))
        except CannotRunJobError as error:
            raise ModalBackendError(str(error)) from error
        except TookTooLongError as error:
            raise ModalBackendError(
                f"Modal did not answer in time about the app {self.app}, so nothing "
                f"renders: {error}. {SUBMIT_AGAIN}"
            ) from error
        except modal.exception.Error as error:
            raise ModalBackendError(
                f"Modal did not take the app {self.app}, so nothing renders. "
                f"{modal_said(error)}"
            ) from error

    def _no_worker_in(self, deployed: DeployedApp, blender_version: str) -> str:
        if deployed.version > Version(self.version):
            return (
                f"The app {self.app} on Modal is from berd {deployed.version}, "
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
    keep_days: float | None = None,
    start_minutes: float | None = None,
    environment: Mapping[str, str] = os.environ,
    gpu: bool | str | None = None,
) -> ModalBackend:
    return ModalBackend(
        storage,
        gpu=job_gpu(gpu),
        max_workers=limit_setting(
            max_workers, MAX_WORKERS_VARIABLE, int, DEFAULT_MAX_WORKERS, environment
        ),
        max_cost=limit_setting(
            max_cost, MAX_COST_VARIABLE, float, DEFAULT_MAX_COST, environment
        ),
        keep_days=limit_setting(
            keep_days, KEEP_DAYS_VARIABLE, float, DEFAULT_KEEP_DAYS, environment
        ),
        start_minutes=limit_setting(
            start_minutes,
            START_MINUTES_VARIABLE,
            float,
            DEFAULT_START_MINUTES,
            environment,
        ),
    )
