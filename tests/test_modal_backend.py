import argparse
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any, get_protocol_members

import modal
import pytest
from modal.exception import AuthError, ConnectionError, NotFoundError, RemoteError

from blendercloud import cli, operations
from blendercloud.backends import modal_app
from blendercloud.backends.backend_choice import backend_for
from blendercloud.backends.base import CannotRunJobError, RenderBackend, job_status
from blendercloud.backends.job_process import (
    CANCEL,
    RESULT,
    claim,
    claim_key,
    closed_key,
    open_job,
)
from blendercloud.backends.local import LocalBackend
from blendercloud.backends.modal_app import (
    APP_NAME,
    JOB_PROCESS,
    WORKER_PLATFORM,
    chunk_task_name,
)
from blendercloud.backends.modal_backend import (
    ModalBackend,
    ModalBackendError,
    call_key,
)
from blendercloud.core.blender_lock import pinned_blenders, pinned_version
from blendercloud.core.job import (
    RUNNING,
    JobSpec,
    JobState,
    JobStatus,
    cancel_key,
    job_prefix,
    video_key,
)
from blendercloud.core.local_storage import STAGING_DIRECTORY, LocalFolderStorage
from blendercloud.core.modal_storage import ModalVolumeStorage
from blendercloud.core.snapshot import scene_key
from blendercloud.core.storage import ObjectNotFoundError, Storage

SNAPSHOT_ID = "launch-20261127"
PINNED_BLENDER_VERSION = pinned_version()
PINNED_FOR_MODAL = [blender.version for blender in pinned_blenders(WORKER_PLATFORM)]
OTHER_BLENDER_VERSION = "4.5.0"
GPU = "RTX-PRO-6000"
CALL_ID = "fc-01KBACKENDTEST"
JOB_SECONDS = 600
CALL_ENDS_SECONDS = 60
LAST_FRAME_SECONDS = 10
POLL_SECONDS = 1


class CallStandIn:
    def __init__(self, modal_stand_in: "ModalStandIn", object_id: str) -> None:
        self.object_id = object_id
        self._modal = modal_stand_in

    def cancel(self) -> None:
        if self._modal.refuses is not None:
            raise self._modal.refuses
        self._modal.cancelled.append(self.object_id)


class FunctionStandIn:
    def __init__(self, modal_stand_in: "ModalStandIn", app: str, name: str) -> None:
        self._modal = modal_stand_in
        self._place = (app, name)

    def hydrate(self) -> None:
        if self._modal.refuses is not None:
            raise self._modal.refuses
        if self._place not in self._modal.deployed:
            raise NotFoundError(f"Lookup failed for Function {self._place}")

    def with_options(self, **options: object) -> "FunctionStandIn":
        self._modal.options.append(options)
        return self

    def spawn(self, *arguments: object) -> CallStandIn:
        self.hydrate()
        self._modal.spawned.append((*self._place, *arguments))
        return CallStandIn(self._modal, CALL_ID)


class ModalStandIn:
    def __init__(self, *blender_versions: str, app: str = APP_NAME) -> None:
        self.deployed = {(app, JOB_PROCESS)} | {
            (app, chunk_task_name(version)) for version in blender_versions
        }
        self.refuses: Exception | None = None
        self.options: list[dict[str, object]] = []
        self.spawned: list[tuple[object, ...]] = []
        self.cancelled: list[str] = []

    def function(self, app: str, name: str) -> FunctionStandIn:
        return FunctionStandIn(self, app, name)

    def call(self, call_id: str) -> CallStandIn:
        return CallStandIn(self, call_id)

    def backend(self, storage: Storage, **settings: Any) -> ModalBackend:
        return ModalBackend(
            storage, find_function=self.function, find_call=self.call, **settings
        )


class RefusesTheCallId(LocalFolderStorage):
    def put(self, key: str, data: bytes) -> None:
        if key.endswith("/modal-call"):
            raise OSError("the disk is full")
        super().put(key, data)


@pytest.fixture
def storage(tmp_path: Path) -> LocalFolderStorage:
    return LocalFolderStorage(tmp_path / "storage")


@pytest.fixture
def on_modal() -> ModalStandIn:
    return ModalStandIn(PINNED_BLENDER_VERSION)


@pytest.fixture
def backend(storage: LocalFolderStorage, on_modal: ModalStandIn) -> ModalBackend:
    return on_modal.backend(storage)


def job(blender_version: str = PINNED_BLENDER_VERSION, **settings: Any) -> JobSpec:
    return JobSpec(
        snapshot_id=SNAPSHOT_ID,
        blender_version=blender_version,
        frame_start=1,
        frame_end=4,
        frame_rate=24,
        chunk_size=2,
        **settings,
    )


def keys_of(storage: Storage, job_id: str) -> set[str]:
    return {stored.key for stored in storage.list(job_prefix(job_id))}


def test_modal_backend_has_every_operation_of_a_render_backend() -> None:
    assert get_protocol_members(RenderBackend) <= set(vars(ModalBackend))


def test_job_whose_blender_has_a_worker_in_the_deployed_app_can_run(
    storage: LocalFolderStorage, on_modal: ModalStandIn, backend: ModalBackend
) -> None:
    backend.check(job())

    assert on_modal.spawned == []
    assert storage.list() == []


def test_app_that_is_not_deployed_is_named_with_the_command_that_deploys_it(
    storage: LocalFolderStorage, on_modal: ModalStandIn
) -> None:
    backend = on_modal.backend(storage, app="renders-of-another-team")

    with pytest.raises(CannotRunJobError) as refused:
        backend.check(job())

    assert str(refused.value) == (
        "The app renders-of-another-team is not in the Modal workspace of the "
        "token. Run `bcloud deploy`, then submit again."
    )


def test_pinned_blender_the_deployed_app_lacks_asks_for_a_deploy(
    storage: LocalFolderStorage,
) -> None:
    backend = ModalStandIn().backend(storage)

    with pytest.raises(CannotRunJobError) as refused:
        backend.check(job())

    assert str(refused.value) == (
        f"The app blendercloud on Modal has no worker with Blender "
        f"{PINNED_BLENDER_VERSION}. Run `bcloud deploy`, then submit again."
    )


def test_blender_that_is_not_pinned_names_the_versions_modal_renders_with(
    backend: ModalBackend,
) -> None:
    with pytest.raises(CannotRunJobError) as refused:
        backend.check(job(OTHER_BLENDER_VERSION))

    assert str(refused.value) == (
        "The app blendercloud on Modal has no worker with Blender 4.5.0, which "
        "saved the snapshot. A snapshot renders with the version that saved it. "
        "Save the snapshot from a Blender that Modal renders with: "
        f"{', '.join(PINNED_FOR_MODAL)}."
    )


@pytest.mark.parametrize(
    ("refusal", "message"),
    [
        (
            AuthError("Token missing."),
            "Modal took no token from this machine. Set MODAL_TOKEN_ID and "
            "MODAL_TOKEN_SECRET to a token of the workspace that renders. "
            "Modal said: Token missing.",
        ),
        (
            ConnectionError("Could not connect to the Modal server."),
            "Modal said: Could not connect to the Modal server.",
        ),
    ],
)
def test_job_that_modal_cannot_be_asked_about_is_refused_with_what_modal_said(
    on_modal: ModalStandIn, backend: ModalBackend, refusal: Exception, message: str
) -> None:
    on_modal.refuses = refusal

    with pytest.raises(CannotRunJobError) as refused:
        backend.check(job())

    assert str(refused.value) == message


def test_submit_starts_the_job_process_of_the_app_and_keeps_its_call(
    storage: LocalFolderStorage, on_modal: ModalStandIn, backend: ModalBackend
) -> None:
    job_id = backend.submit(job())

    assert on_modal.spawned == [(APP_NAME, JOB_PROCESS, storage, job_id, None)]
    assert storage.get(call_key(job_id)) == CALL_ID.encode()
    assert backend.status(job_id) == job_status(storage, job_id)
    assert backend.status(job_id).state is JobState.RENDERING


def test_job_process_of_a_job_in_a_modal_volume_is_started_with_the_volume_mounted(
    storage: LocalFolderStorage,
    on_modal: ModalStandIn,
    backend: ModalBackend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    volumes = {"/mnt/modal-volume-renders": "the Volume renders"}
    monkeypatch.setattr(modal_app, "volumes_to_mount", lambda storage: volumes)

    job_id = backend.submit(job())

    assert on_modal.options == [{"gpu": None, "volumes": volumes}]
    assert on_modal.spawned == [(APP_NAME, JOB_PROCESS, storage, job_id, None)]


def test_gpu_of_the_backend_goes_to_the_job_process(
    storage: LocalFolderStorage, on_modal: ModalStandIn
) -> None:
    job_id = on_modal.backend(storage, gpu=GPU).submit(job())

    assert on_modal.options == []
    assert on_modal.spawned == [(APP_NAME, JOB_PROCESS, storage, job_id, GPU)]


def test_job_that_modal_does_not_start_is_cancelled_and_closed(
    storage: LocalFolderStorage, on_modal: ModalStandIn, backend: ModalBackend
) -> None:
    on_modal.refuses = ConnectionError("Could not connect to the Modal server.")

    with pytest.raises(ModalBackendError) as failed:
        backend.submit(job())

    assert str(failed.value) == (
        "Modal did not start the job, so nothing renders. "
        "Modal said: Could not connect to the Modal server."
    )
    (job_id,) = {stored.key.split("/")[1] for stored in storage.list()}
    assert backend.status(job_id).state is JobState.CANCELLED
    assert closed_key(job_id) in keys_of(storage, job_id)
    assert call_key(job_id) not in keys_of(storage, job_id)


def test_call_whose_id_could_not_be_kept_is_stopped(
    tmp_path: Path, on_modal: ModalStandIn
) -> None:
    backend = on_modal.backend(RefusesTheCallId(tmp_path / "storage"))

    with pytest.raises(OSError, match="the disk is full"):
        backend.submit(job())

    assert on_modal.cancelled == [CALL_ID]


def test_cancel_stops_the_call_of_the_job_and_closes_it(
    storage: LocalFolderStorage, on_modal: ModalStandIn, backend: ModalBackend
) -> None:
    job_id = backend.submit(job())

    backend.cancel(job_id)

    assert backend.status(job_id).state is JobState.CANCELLED
    assert storage.get(claim_key(job_id)) == CANCEL
    assert on_modal.cancelled == [CALL_ID]
    assert closed_key(job_id) in keys_of(storage, job_id)


def test_cancel_of_a_closed_job_asks_nothing_of_modal(
    on_modal: ModalStandIn, backend: ModalBackend
) -> None:
    job_id = backend.submit(job())
    backend.cancel(job_id)

    backend.cancel(job_id)

    assert on_modal.cancelled == [CALL_ID]


def test_cancel_leaves_a_job_that_already_has_its_result_alone(
    storage: LocalFolderStorage, on_modal: ModalStandIn, backend: ModalBackend
) -> None:
    job_id = backend.submit(job())
    claim(storage, job_id, RESULT)

    backend.cancel(job_id)

    assert on_modal.cancelled == []
    assert cancel_key(job_id) not in keys_of(storage, job_id)
    assert closed_key(job_id) not in keys_of(storage, job_id)


def test_cancel_that_modal_refuses_says_so_and_stops_the_call_when_tried_again(
    storage: LocalFolderStorage, on_modal: ModalStandIn, backend: ModalBackend
) -> None:
    job_id = backend.submit(job())
    on_modal.refuses = ConnectionError("Could not connect to the Modal server.")

    with pytest.raises(ModalBackendError) as failed:
        backend.cancel(job_id)

    assert str(failed.value) == (
        f"Job {job_id} is cancelled, and its call {CALL_ID} on Modal was not "
        "stopped, so it may still render. Cancel the job again. "
        "Modal said: Could not connect to the Modal server."
    )
    assert backend.status(job_id).state is JobState.CANCELLED
    assert closed_key(job_id) not in keys_of(storage, job_id)

    on_modal.refuses = None
    backend.cancel(job_id)

    assert on_modal.cancelled == [CALL_ID]
    assert closed_key(job_id) in keys_of(storage, job_id)


def test_cancel_of_a_job_that_has_no_call_on_modal_only_marks_it_cancelled(
    storage: LocalFolderStorage, on_modal: ModalStandIn, backend: ModalBackend
) -> None:
    job_id = open_job(storage, job())

    backend.cancel(job_id)

    assert backend.status(job_id).state is JobState.CANCELLED
    assert on_modal.cancelled == []
    assert closed_key(job_id) not in keys_of(storage, job_id)


def test_cancel_of_a_job_that_does_not_exist_says_the_object_is_missing(
    backend: ModalBackend,
) -> None:
    with pytest.raises(ObjectNotFoundError):
        backend.cancel("5c07d2e9a1b4")


def test_jobs_of_a_modal_volume_render_on_modal_and_others_on_this_machine(
    storage: LocalFolderStorage,
) -> None:
    volume = ModalVolumeStorage("renders")

    assert backend_for(volume) == ModalBackend(volume)
    assert backend_for(volume, "/named/blender", "/named/ffmpeg") == ModalBackend(
        volume
    )
    assert isinstance(backend_for(storage), LocalBackend)


def test_error_of_modal_in_a_command_is_one_line_and_exit_1(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def verb(options: argparse.Namespace) -> dict[str, Any]:
        raise ConnectionError("Could not connect to the Modal server.")

    assert cli.report("submit", verb, argparse.Namespace()) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "bcloud submit: Could not connect to the Modal server.\n"


def wait_until(
    done: Callable[[JobStatus], bool], backend: ModalBackend, job_id: str
) -> JobStatus:
    deadline = time.monotonic() + JOB_SECONDS
    while not done(status := backend.status(job_id)):
        assert time.monotonic() < deadline, f"The job is still {status}"
        time.sleep(POLL_SECONDS)
    return status


def has_ended(job_id: str, storage: Storage) -> None:
    call = modal.FunctionCall.from_id(storage.get(call_key(job_id)).decode())
    with pytest.raises(RemoteError, match="cancelled"):
        call.get(timeout=CALL_ENDS_SECONDS)


@pytest.mark.modal
def test_job_submitted_to_modal_renders_there_and_ends_with_a_video(
    deployed_app: str,
    modal_volume_storage: ModalVolumeStorage,
    blender_version: str,
    scene_file: Path,
    probe_video: Callable[[Path], dict[str, Any]],
    tmp_path: Path,
) -> None:
    modal_volume_storage.put_file(scene_key(SNAPSHOT_ID), scene_file)
    backend = ModalBackend(modal_volume_storage, app=deployed_app)
    spec = job(blender_version)
    with pytest.raises(CannotRunJobError, match="has no worker with Blender 4"):
        backend.check(replace(spec, blender_version=OTHER_BLENDER_VERSION))
    backend.check(spec)

    job_id = backend.submit(spec)

    done = wait_until(lambda status: status.state not in RUNNING, backend, job_id)
    assert done == JobStatus(JobState.DONE, 4, 4)
    volume = modal.Volume.from_name(modal_volume_storage.volume)
    assert STAGING_DIRECTORY in [entry.path for entry in volume.listdir("/")]
    modal_volume_storage.get_file(video_key(job_id), tmp_path / "render.mp4")
    assert probe_video(tmp_path / "render.mp4")["nb_read_frames"] == "4"
    backend.cancel(job_id)
    assert backend.status(job_id).state is JobState.DONE


@pytest.mark.modal
def test_job_cancelled_on_modal_while_it_renders_stops_rendering(
    deployed_app: str,
    modal_volume_storage: ModalVolumeStorage,
    blender_version: str,
    scene_file: Path,
) -> None:
    modal_volume_storage.put_file(scene_key(SNAPSHOT_ID), scene_file)
    backend = ModalBackend(modal_volume_storage, app=deployed_app)
    job_id = backend.submit(
        replace(job(blender_version), frame_end=400, chunk_size=400)
    )
    wait_until(lambda status: status.frames_done > 0, backend, job_id)

    cancelled = operations.cancel(backend, job_id)

    assert cancelled["state"] == "cancelled"
    assert closed_key(job_id) in keys_of(modal_volume_storage, job_id)
    has_ended(job_id, modal_volume_storage)
    time.sleep(LAST_FRAME_SECONDS)
    after_the_last_frame = backend.status(job_id)
    time.sleep(LAST_FRAME_SECONDS)
    assert backend.status(job_id).frames_done == after_the_last_frame.frames_done < 400
    assert after_the_last_frame.state is JobState.CANCELLED


@pytest.mark.modal
def test_job_cancelled_on_modal_before_its_process_started_is_closed(
    deployed_app: str,
    modal_volume_storage: ModalVolumeStorage,
    blender_version: str,
    scene_file: Path,
) -> None:
    modal_volume_storage.put_file(scene_key(SNAPSHOT_ID), scene_file)
    backend = ModalBackend(modal_volume_storage, app=deployed_app)
    job_id = backend.submit(
        replace(job(blender_version), frame_end=400, chunk_size=400)
    )

    backend.cancel(job_id)

    assert backend.status(job_id).state is JobState.CANCELLED
    assert closed_key(job_id) in keys_of(modal_volume_storage, job_id)
    has_ended(job_id, modal_volume_storage)
    time.sleep(LAST_FRAME_SECONDS)
    assert backend.status(job_id).frames_done == 0


@pytest.mark.modal
def test_app_that_is_not_deployed_on_modal_refuses_the_job(
    modal_volume_storage: ModalVolumeStorage, blender_version: str
) -> None:
    backend = ModalBackend(modal_volume_storage, app=f"{APP_NAME}-test-never-deployed")

    with pytest.raises(CannotRunJobError, match="Run `bcloud deploy`"):
        backend.check(job(blender_version))
