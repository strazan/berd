import argparse
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, get_protocol_members

import modal
import pytest
from modal.exception import (
    AuthError,
    ConnectionError,
    InvalidError,
    NotFoundError,
    RemoteError,
)

from berd import cli, operations
from berd.backends import modal_app
from berd.backends import modal_backend as modal_backend_module
from berd.backends.backend_choice import backend_for
from berd.backends.base import CannotRunJobError, RenderBackend, job_status
from berd.backends.chunk_start import DEFAULT_START_MINUTES, started_chunks
from berd.backends.job_gpus import OFFERED_GPUS
from berd.backends.job_process import (
    CANCEL,
    RESULT,
    claim,
    claim_key,
    closed_key,
    open_job,
)
from berd.backends.local import LocalBackend
from berd.backends.modal_app import (
    APP_NAME,
    BLENDERS_TAG,
    DEPLOY_STRATEGY,
    JOB_PROCESS,
    MAX_WORKERS,
    SOURCE_TAG,
    VERSION_TAG,
    WORKER_PLATFORM,
    chunk_task_name,
    no_checkout_for_git,
    no_room_for_a_schedule,
    with_its_volume,
    worker_second,
)
from berd.backends.modal_backend import (
    DEFAULT_MAX_COST,
    DEFAULT_MAX_WORKERS,
    JOB_GPU,
    KEEP_DAYS_VARIABLE,
    MAX_COST_VARIABLE,
    MAX_WORKERS_VARIABLE,
    START_MINUTES_VARIABLE,
    WORKERS_AT_ANY_LIMIT,
    ModalBackend,
    ModalBackendError,
    call_key,
    modal_backend,
)
from berd.backends.modal_build import build_key
from berd.backends.modal_prices import GPU_SECOND
from berd.backends.modal_regions import JOB_REGION
from berd.backends.modal_registers import APP_TAG
from berd.core.blender_lock import pinned_blenders, pinned_version
from berd.core.job import (
    RUNNING,
    Chunk,
    JobError,
    JobSpec,
    JobState,
    JobStatus,
    cancel_key,
    job_prefix,
    spec_key,
    video_key,
)
from berd.core.local_storage import STAGING_DIRECTORY, LocalFolderStorage
from berd.core.modal_sign_in import NO_TOKEN
from berd.core.modal_storage import ModalVolumeStorage
from berd.core.snapshot import Manifest, PackedFile, manifest_key, scene_key
from berd.core.storage import ObjectNotFoundError, Storage, StoredObject
from berd.core.storage_setting import on_its_mount

SNAPSHOT_ID = "launch-20261127"
PINNED_BLENDER_VERSION = pinned_version()
PINNED_FOR_MODAL = [blender.version for blender in pinned_blenders(WORKER_PLATFORM)]
OTHER_BLENDER_VERSION = "4.5.0"
THIS_BERD = "0.2.0"
OLDER_BERD = "0.1.9"
NEWER_BERD = "0.10.0"
THIS_SOURCE = "0123456789abcdef"
OTHER_SOURCE = "fedcba9876543210"
DEPLOYING = (
    "Deploying the app berd to Modal before the job is submitted. "
    "The first deploy to a workspace takes about a minute.\n"
)
GPU = "RTX-PRO-6000"
CALL_ID = "fc-01KBACKENDTEST"
JOB_SECONDS = 120
FRAMES = 20
CALL_ENDS_SECONDS = 60
LAST_FRAME_SECONDS = 10
LEFT_ASIDE_SECONDS = 30
POLL_SECONDS = 1
PATIENCE = 0.3
LONG_PATIENCE = 10
GIVES_UP_SOON = {"answer_seconds": PATIENCE, "deploy_seconds": PATIENCE}
HANG_SECONDS = 20
LATE_SECONDS = 5
LOOKUP_OF_THE_APP = "lookup of the app"
LOOKUP_OF_A_FUNCTION = "lookup of a function"
SPAWN = "spawn"
DEPLOY = "deploy"
CANCEL_OF_THE_CALL = "cancel of the call"
NO_ANSWER = "Modal did not answer within 0.3 seconds"
NOTHING_RENDERS = "The job is cancelled, so nothing renders."


class CallStandIn:
    def __init__(self, modal_stand_in: "ModalStandIn", object_id: str) -> None:
        self.object_id = object_id
        self._modal = modal_stand_in

    def cancel(self) -> None:
        self._modal.answer(CANCEL_OF_THE_CALL)
        if self._modal.refuses is not None:
            raise self._modal.refuses
        self._modal.cancelled.append(self.object_id)


class FunctionStandIn:
    def __init__(self, modal_stand_in: "ModalStandIn", app: str, name: str) -> None:
        self._modal = modal_stand_in
        self._place = (app, name)

    def hydrate(self) -> None:
        self._modal.answer(LOOKUP_OF_A_FUNCTION)
        self._look_up()

    def spawn(self, *arguments: object) -> CallStandIn:
        self._look_up()
        if self._modal.starts_nothing is not None:
            raise self._modal.starts_nothing
        self._modal.spawned.append((*self._place, *arguments))
        self._modal.answer(SPAWN)
        return CallStandIn(self._modal, CALL_ID)

    def _look_up(self) -> None:
        if self._modal.refuses is not None:
            raise self._modal.refuses
        if self._place not in self._modal.deployed:
            raise NotFoundError(f"Lookup failed for Function {self._place}")

    def with_options(self, **options: object) -> "FunctionStandIn":
        self._modal.options.append(options)
        return self


class AppStandIn:
    def __init__(self, stamp: dict[str, str]) -> None:
        self._stamp = stamp

    def get_tags(self) -> dict[str, str]:
        return dict(self._stamp)


class ModalStandIn:
    def __init__(self) -> None:
        self.deployed: set[tuple[str, str]] = set()
        self.stamps: dict[str, dict[str, str]] = {}
        self.refuses: Exception | None = None
        self.options: list[dict[str, object]] = []
        self.starts_nothing: Exception | None = None
        self.deploys: list[str] = []
        self.spawned: list[tuple[object, ...]] = []
        self.cancelled: list[str] = []
        self.register: dict[str, Storage] = {}
        self.storages: dict[Storage, float] = {}
        self.never_answers: set[str] = set()
        self.answers_after_all = threading.Event()

    def answer(self, request: str) -> None:
        if request in self.never_answers:
            self.answers_after_all.wait(HANG_SECONDS)

    @classmethod
    def with_app(
        cls,
        *blender_versions: str,
        app: str = APP_NAME,
        version: str | None = THIS_BERD,
        source: str | None = None,
    ) -> "ModalStandIn":
        on_modal = cls()
        on_modal.put_app(*blender_versions, app=app, version=version, source=source)
        return on_modal

    def put_app(
        self,
        *blender_versions: str,
        app: str,
        version: str | None = THIS_BERD,
        source: str | None = None,
    ) -> None:
        if source is None:
            source = THIS_SOURCE if version == THIS_BERD else OTHER_SOURCE
        self.deployed = {place for place in self.deployed if place[0] != app}
        self.deployed |= {(app, JOB_PROCESS)} | {
            (app, chunk_task_name(blender)) for blender in blender_versions
        }
        self.stamps[app] = (
            {}
            if version is None
            else {
                VERSION_TAG: version,
                BLENDERS_TAG: "_".join(blender_versions),
                SOURCE_TAG: source,
            }
        )

    def function(self, app: str, name: str) -> FunctionStandIn:
        return FunctionStandIn(self, app, name)

    def call(self, call_id: str) -> CallStandIn:
        return CallStandIn(self, call_id)

    def app(self, name: str) -> AppStandIn:
        self.answer(LOOKUP_OF_THE_APP)
        if self.refuses is not None:
            raise self.refuses
        if name not in self.stamps:
            raise NotFoundError(f"App {name!r} not found")
        return AppStandIn(self.stamps[name])

    def deploy(self, name: str) -> None:
        self.answer(DEPLOY)
        if self.refuses is not None:
            raise self.refuses
        self.deploys.append(name)
        self.put_app(*PINNED_FOR_MODAL, app=name)

    def backend(self, storage: Storage, **settings: Any) -> ModalBackend:
        return ModalBackend(
            storage,
            version=THIS_BERD,
            source=THIS_SOURCE,
            find_function=self.function,
            find_call=self.call,
            find_app=self.app,
            deploy=self.deploy,
            open_register=self.open_register,
            open_storages=lambda: self.storages,
            **{
                "answer_seconds": LONG_PATIENCE,
                "deploy_seconds": LONG_PATIENCE,
                **settings,
            },
        )

    def open_register(self) -> dict[str, Storage]:
        if self.refuses is not None:
            raise self.refuses
        return self.register


class NeverStores(LocalFolderStorage):
    def __init__(self, root: Path, *names: str) -> None:
        super().__init__(root)
        self.never_stored = names
        self.stores_after_all = threading.Event()

    def put(self, key: str, data: bytes) -> None:
        if key.endswith(self.never_stored):
            self.stores_after_all.wait(HANG_SECONDS)
        super().put(key, data)

    def create(self, key: str, data: bytes) -> None:
        if key.endswith(self.never_stored):
            self.stores_after_all.wait(HANG_SECONDS)
        super().create(key, data)


class RecordsRequests(LocalFolderStorage):
    def __init__(self, root: Path, asked: list[str]) -> None:
        super().__init__(root)
        self.asked = asked

    def list(self, prefix: str = "") -> Sequence[StoredObject]:
        self.asked.append(f"list {prefix}")
        return super().list(prefix)

    def get(self, key: str) -> bytes:
        self.asked.append(f"get {key}")
        return super().get(key)

    def create(self, key: str, data: bytes) -> None:
        self.asked.append(f"create {key}")
        super().create(key, data)

    def put(self, key: str, data: bytes) -> None:
        self.asked.append(f"put {key}")
        super().put(key, data)


class RefusesTheCallId(LocalFolderStorage):
    def put(self, key: str, data: bytes) -> None:
        if key.endswith("/modal-call"):
            raise OSError("the disk is full")
        super().put(key, data)


@pytest.fixture
def storage(tmp_path: Path) -> LocalFolderStorage:
    return LocalFolderStorage(tmp_path / "storage")


@pytest.fixture
def on_modal() -> Iterator[ModalStandIn]:
    on_modal = ModalStandIn.with_app(*PINNED_FOR_MODAL)
    yield on_modal
    on_modal.answers_after_all.set()


@pytest.fixture
def never_stores(tmp_path: Path) -> Iterator[Callable[..., NeverStores]]:
    made = []

    def storage(*names: str) -> NeverStores:
        made.append(NeverStores(tmp_path / "storage", *names))
        return made[-1]

    yield storage
    for storage_made in made:
        storage_made.stores_after_all.set()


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


def keys(storage: Storage) -> list[str]:
    return [stored.key for stored in storage.list()]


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


def test_job_can_run_where_no_app_is_deployed_and_the_check_deploys_nothing(
    storage: LocalFolderStorage,
) -> None:
    on_modal = ModalStandIn()

    on_modal.backend(storage).check(job())

    assert on_modal.deploys == []
    assert storage.list() == []


def test_submit_deploys_the_app_first_where_none_is_deployed(
    storage: LocalFolderStorage, capsys: pytest.CaptureFixture[str]
) -> None:
    on_modal = ModalStandIn()

    job_id = on_modal.backend(storage).submit(job())

    assert on_modal.deploys == [APP_NAME]
    assert on_modal.spawned == [(APP_NAME, JOB_PROCESS, storage, job_id, None, 10.0)]
    assert capsys.readouterr() == ("", DEPLOYING)


@pytest.mark.parametrize("deployed_by", [OLDER_BERD, None, "not a version"])
def test_submit_deploys_over_an_app_from_an_older_berd_or_one_without_a_stamp(
    storage: LocalFolderStorage, deployed_by: str | None
) -> None:
    on_modal = ModalStandIn.with_app(*PINNED_FOR_MODAL, version=deployed_by)
    backend = on_modal.backend(storage)

    backend.check(job())
    assert on_modal.deploys == []
    job_id = backend.submit(job())

    assert on_modal.deploys == [APP_NAME]
    assert on_modal.stamps[APP_NAME][VERSION_TAG] == THIS_BERD
    assert on_modal.spawned == [(APP_NAME, JOB_PROCESS, storage, job_id, None, 10.0)]


def test_submit_deploys_over_an_app_of_the_same_version_that_was_built_from_other_source(
    storage: LocalFolderStorage, capsys: pytest.CaptureFixture[str]
) -> None:
    on_modal = ModalStandIn.with_app(*PINNED_FOR_MODAL, source=OTHER_SOURCE)
    backend = on_modal.backend(storage)

    backend.check(job())
    assert on_modal.deploys == []
    job_id = backend.submit(job())

    assert on_modal.deploys == [APP_NAME]
    assert on_modal.stamps[APP_NAME][SOURCE_TAG] == THIS_SOURCE
    assert on_modal.spawned == [(APP_NAME, JOB_PROCESS, storage, job_id, None, 10.0)]
    assert capsys.readouterr() == ("", DEPLOYING)


def a_job_not_ended(on_modal: ModalStandIn, tmp_path: Path) -> str:
    of_a_colleague = LocalFolderStorage(tmp_path / "storage of a colleague")
    job_id = open_job(of_a_colleague, job())
    on_modal.register[job_id] = of_a_colleague
    return job_id


def test_app_built_from_other_source_is_not_deployed_over_while_a_job_on_it_has_not_ended(
    storage: LocalFolderStorage, tmp_path: Path
) -> None:
    on_modal = ModalStandIn.with_app(*PINNED_FOR_MODAL, source=OTHER_SOURCE)
    rendering = a_job_not_ended(on_modal, tmp_path)
    backend = on_modal.backend(storage)
    message = (
        f"1 job has not ended on the app berd on Modal: {rendering}. The "
        "app was built from other source than this berd, and a deploy over it "
        "stops every job on it. Wait until they have ended, or stop them and "
        "replace the app with `berd deploy --stop-jobs`. Then submit again."
    )

    with pytest.raises(CannotRunJobError) as refused:
        backend.check(job())
    with pytest.raises(ModalBackendError) as not_submitted:
        backend.submit(job())

    assert str(refused.value) == str(not_submitted.value) == message
    assert on_modal.deploys == []
    assert on_modal.spawned == []
    assert storage.list() == []


class CannotBeRead(LocalFolderStorage):
    def get(self, key: str) -> bytes:
        raise ConnectionError("Could not connect to the Modal server.")


def test_app_is_not_deployed_over_while_the_storage_of_a_job_on_it_cannot_be_read(
    storage: LocalFolderStorage, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    on_modal = ModalStandIn.with_app(*PINNED_FOR_MODAL, source=OTHER_SOURCE)
    of_a_colleague = CannotBeRead(tmp_path / "storage of a colleague")
    on_modal.register["5f4e3d2c1b0a"] = of_a_colleague
    backend = on_modal.backend(storage)
    message = (
        "Job 5f4e3d2c1b0a is in the register of the app berd on Modal, and "
        f"its storage {tmp_path}/storage of a colleague cannot be read, so the job "
        "may still render: "
        "Could not connect to the Modal server. The app was built from other source "
        "than this berd, and a deploy over it stops every job on it. Wait until "
        "they have ended, or stop them and replace the app with "
        "`berd deploy --stop-jobs`, which stops the app to end a job whose "
        "storage it cannot read. Then submit again."
    )

    with pytest.raises(CannotRunJobError) as refused:
        backend.check(job())
    with pytest.raises(ModalBackendError) as not_submitted:
        backend.submit(job())

    assert str(refused.value) == str(not_submitted.value) == message
    assert on_modal.deploys == []
    assert on_modal.spawned == []
    assert storage.list() == []
    assert on_modal.register == {"5f4e3d2c1b0a": of_a_colleague}


def test_app_built_from_other_source_is_deployed_over_once_its_jobs_have_ended(
    storage: LocalFolderStorage, tmp_path: Path
) -> None:
    on_modal = ModalStandIn.with_app(*PINNED_FOR_MODAL, source=OTHER_SOURCE)
    ended = a_job_not_ended(on_modal, tmp_path)
    on_modal.register[ended].put(closed_key(ended), b"")
    backend = on_modal.backend(storage)

    backend.check(job())
    backend.submit(job())

    assert on_modal.deploys == [APP_NAME]


def test_job_not_ended_does_not_keep_a_submit_from_an_app_built_from_this_source(
    storage: LocalFolderStorage, tmp_path: Path
) -> None:
    on_modal = ModalStandIn.with_app(*PINNED_FOR_MODAL)
    a_job_not_ended(on_modal, tmp_path)
    backend = on_modal.backend(storage)

    backend.check(job())
    job_id = backend.submit(job())

    assert on_modal.deploys == []
    assert on_modal.spawned[-1][:4] == (APP_NAME, JOB_PROCESS, storage, job_id)


def test_job_left_in_the_register_does_not_keep_a_submit_from_deploying_where_no_app_is(
    storage: LocalFolderStorage, tmp_path: Path
) -> None:
    on_modal = ModalStandIn()
    a_job_not_ended(on_modal, tmp_path)

    on_modal.backend(storage).submit(job())

    assert on_modal.deploys == [APP_NAME]


def test_submit_deploys_over_an_app_whose_stamp_names_no_source(
    storage: LocalFolderStorage,
) -> None:
    on_modal = ModalStandIn.with_app(*PINNED_FOR_MODAL)
    del on_modal.stamps[APP_NAME][SOURCE_TAG]

    on_modal.backend(storage).submit(job())

    assert on_modal.deploys == [APP_NAME]


def test_newer_app_built_from_other_source_is_not_deployed_over_and_gets_no_job(
    storage: LocalFolderStorage,
) -> None:
    on_modal = ModalStandIn.with_app(*PINNED_FOR_MODAL, version=NEWER_BERD)
    backend = on_modal.backend(storage)
    message = (
        "The app berd on Modal is from berd 0.10.0, which is newer than "
        "this berd 0.2.0, so a job from here may not fit it. Upgrade berd, "
        "then submit again."
    )

    with pytest.raises(CannotRunJobError) as refused:
        backend.check(job())
    with pytest.raises(ModalBackendError) as not_submitted:
        backend.submit(job())

    assert str(refused.value) == str(not_submitted.value) == message
    assert on_modal.deploys == []
    assert on_modal.spawned == []
    assert storage.list() == []


@pytest.mark.parametrize("deployed_by", [OLDER_BERD, THIS_BERD, NEWER_BERD])
def test_submit_leaves_an_app_that_was_built_from_this_source_as_it_is(
    storage: LocalFolderStorage,
    capsys: pytest.CaptureFixture[str],
    deployed_by: str,
) -> None:
    on_modal = ModalStandIn.with_app(
        *PINNED_FOR_MODAL, version=deployed_by, source=THIS_SOURCE
    )
    backend = on_modal.backend(storage)

    backend.check(job())
    job_id = backend.submit(job())

    assert on_modal.deploys == []
    assert on_modal.stamps[APP_NAME][VERSION_TAG] == deployed_by
    assert on_modal.spawned == [(APP_NAME, JOB_PROCESS, storage, job_id, None, 10.0)]
    assert capsys.readouterr() == ("", "")


def test_older_app_with_a_worker_this_berd_has_none_for_is_not_deployed_over(
    storage: LocalFolderStorage,
) -> None:
    on_modal = ModalStandIn.with_app(
        *PINNED_FOR_MODAL, OTHER_BLENDER_VERSION, version=OLDER_BERD
    )
    backend = on_modal.backend(storage)
    message = (
        "The app berd on Modal is from berd 0.1.9 and has workers with "
        "Blender 4.5.0, which berd 0.2.0 has none for. A deploy takes those "
        "workers away, and a job that renders on them fails. Run `berd deploy` "
        "when no job is rendering, then submit again."
    )

    with pytest.raises(CannotRunJobError) as refused:
        backend.check(job())
    with pytest.raises(ModalBackendError) as not_submitted:
        backend.submit(job())

    assert str(refused.value) == str(not_submitted.value) == message
    assert on_modal.deploys == []
    assert on_modal.spawned == []
    assert storage.list() == []


def test_submit_that_cannot_deploy_for_the_limit_of_scheduled_functions_says_what_to_do(
    storage: LocalFolderStorage,
) -> None:
    on_modal = ModalStandIn()
    on_modal.refuses = no_room_for_a_schedule(
        APP_NAME,
        InvalidError(
            "Deployment failed: reached limit of 5 scheduled functions "
            "(# already deployed => 4, # in this app => 2).\nPlease upgrade your "
            "workspace plan and re-deploy: https://modal.com/settings/studio/plans"
        ),
    )

    with pytest.raises(ModalBackendError) as failed:
        on_modal.backend(storage).submit(job())

    assert str(failed.value) == (
        "Modal did not take the app berd, so nothing renders. The Modal "
        "workspace may have 5 functions with a schedule over all its apps, and with "
        "the app berd it would have more, so the app was not deployed. Stop "
        "an app that is not needed (`modal app list`, then `modal app stop <app>`), "
        "or move the workspace to a plan that allows more. Modal said: Deployment "
        "failed: reached limit of 5 scheduled functions (# already deployed => 4, "
        "# in this app => 2)."
    )
    assert list(storage.list()) == []


def test_deploy_that_modal_refuses_submits_no_job(
    storage: LocalFolderStorage,
) -> None:
    on_modal = ModalStandIn()
    on_modal.refuses = ConnectionError("Could not connect to the Modal server.")

    with pytest.raises(ModalBackendError) as failed:
        on_modal.backend(storage).submit(job())

    assert str(failed.value) == (
        "Modal did not take the app berd, so nothing renders. "
        "Modal said: Could not connect to the Modal server."
    )
    assert storage.list() == []


def test_pinned_blender_that_an_app_of_this_berd_lacks_asks_for_a_deploy(
    storage: LocalFolderStorage,
) -> None:
    backend = ModalStandIn.with_app().backend(storage)

    with pytest.raises(CannotRunJobError) as refused:
        backend.check(job())

    assert str(refused.value) == (
        f"The app berd on Modal has no worker with Blender "
        f"{PINNED_BLENDER_VERSION}. Run `berd deploy`, then submit again."
    )


@pytest.mark.parametrize(
    "on_modal",
    [
        ModalStandIn(),
        ModalStandIn.with_app(*PINNED_FOR_MODAL),
        ModalStandIn.with_app(*PINNED_FOR_MODAL, version=OLDER_BERD),
    ],
    ids=["no app", "app of this berd", "older app"],
)
def test_blender_that_is_not_pinned_names_the_versions_modal_renders_with(
    storage: LocalFolderStorage, on_modal: ModalStandIn
) -> None:
    with pytest.raises(CannotRunJobError) as refused:
        on_modal.backend(storage).check(job(OTHER_BLENDER_VERSION))

    assert str(refused.value) == (
        "Modal has no worker with Blender 4.5.0, which saved the snapshot. "
        "A snapshot renders with the version that saved it. "
        "Save the snapshot from a Blender that Modal renders with: "
        f"{', '.join(PINNED_FOR_MODAL)}."
    )


def test_blender_that_a_newer_app_lacks_names_the_versions_that_app_renders_with(
    storage: LocalFolderStorage,
) -> None:
    on_modal = ModalStandIn.with_app(
        "6.0.0", "6.1.0", version=NEWER_BERD, source=THIS_SOURCE
    )

    with pytest.raises(CannotRunJobError) as refused:
        on_modal.backend(storage).check(job())

    assert str(refused.value) == (
        "The app berd on Modal is from berd 0.10.0, which is newer than "
        f"this one. Modal has no worker with Blender {PINNED_BLENDER_VERSION}, "
        "which saved the snapshot. A snapshot renders with the version that saved "
        "it. Save the snapshot from a Blender that Modal renders with: 6.0.0, 6.1.0."
    )
    assert on_modal.deploys == []


@pytest.mark.parametrize(
    ("refusal", "message"),
    [
        (
            AuthError("Token missing."),
            NO_TOKEN,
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

    assert on_modal.spawned == [(APP_NAME, JOB_PROCESS, storage, job_id, None, 10.0)]
    assert storage.get(call_key(job_id)) == CALL_ID.encode()
    assert on_modal.register == {job_id: storage}
    assert on_modal.storages == {storage: 30}
    assert backend.status(job_id) == job_status(storage, job_id)
    assert backend.status(job_id).state is JobState.RENDERING


def test_job_is_written_with_the_limits_of_the_backend(
    storage: LocalFolderStorage, on_modal: ModalStandIn, backend: ModalBackend
) -> None:
    cautious = on_modal.backend(storage, max_workers=2, max_cost=0.25)

    by_default = JobSpec.from_json(storage.get(spec_key(backend.submit(job()))))
    limited = JobSpec.from_json(storage.get(spec_key(cautious.submit(job()))))

    assert (DEFAULT_MAX_WORKERS, DEFAULT_MAX_COST) == (4, 1.0)
    assert by_default == job(max_workers=4, max_cost=1.0)
    assert limited == job(max_workers=2, max_cost=0.25)


def test_more_workers_than_the_app_runs_at_once_are_refused(
    storage: LocalFolderStorage, on_modal: ModalStandIn
) -> None:
    on_modal.backend(storage, max_workers=MAX_WORKERS).check(job())

    with pytest.raises(CannotRunJobError) as refused:
        on_modal.backend(storage, max_workers=MAX_WORKERS + 1).check(job())

    assert str(refused.value) == (
        "A job on Modal renders on 50 workers at most, and 51 were asked for. "
        "Ask for 50 or fewer."
    )


HEAVY = (4096, 3072)
MANY_FRAMES = 124


def many_frames() -> JobSpec:
    return replace(job(), frame_end=MANY_FRAMES)


def test_fifty_workers_at_the_default_limit_are_refused_with_the_limit_they_need(
    storage: LocalFolderStorage, on_modal: ModalStandIn
) -> None:
    snapshot_that_renders_with(storage, "CYCLES")
    fifty_cards = on_modal.backend(storage, max_workers=50, gpu="RTX-PRO-6000")

    with pytest.raises(CannotRunJobError) as refused:
        fifty_cards.check(many_frames())

    assert str(refused.value) == (
        "The cost limit of $1.00 does not pay for the first minute of the job's 50 "
        "workers. They hold $0.76 of it for their start and stay, and a minute of "
        "them costs $3.04, so the job would reach its limit before it has a frame. "
        "Give it a limit of $3.80 or more, or 10 workers or fewer: `berd submit "
        "--max-cost` and `--max-workers`, or BERD_MAX_COST and BERD_MAX_WORKERS. "
        "That limit is the least for so many workers, not what the job costs: its "
        "estimate says that once it has three frames."
    )
    assert on_modal.spawned == []
    assert list(storage.list("jobs/")) == []


@pytest.mark.parametrize(
    ("gpu", "resolution", "least"),
    [
        ("RTX-PRO-6000", (1920, 1080), 3.80),
        ("RTX-PRO-6000", HEAVY, 3.83),
        ("L40S", (1920, 1080), 2.34),
        ("A10", (1920, 1080), 1.30),
        (None, (1920, 1080), 1.21),
    ],
    ids=["RTX PRO 6000", "RTX PRO 6000, large frames", "L40S", "A10", "no GPU"],
)
def test_limit_fifty_workers_need_is_what_they_hold_and_a_minute_of_them_at_their_price(
    storage: LocalFolderStorage,
    on_modal: ModalStandIn,
    gpu: str | None,
    resolution: tuple[int, int],
    least: float,
) -> None:
    snapshot_that_renders_with(storage, "CYCLES", resolution)
    memory = 12396 if resolution == HEAVY else 8192

    def with_a_limit_of(dollars: float) -> ModalBackend:
        return on_modal.backend(storage, max_workers=50, gpu=gpu, max_cost=dollars)

    with_a_limit_of(least).check(many_frames())
    with pytest.raises(CannotRunJobError, match=f"limit of \\${least:.2f} or more"):
        with_a_limit_of(least - 0.01).check(many_frames())
    assert least - 0.01 < 50 * 75 * worker_second(gpu, memory) <= least


@pytest.mark.parametrize("workers", [1, 4, 10])
def test_up_to_ten_workers_are_let_through_at_any_limit_and_left_to_the_job_process(
    storage: LocalFolderStorage, on_modal: ModalStandIn, workers: int
) -> None:
    snapshot_that_renders_with(storage, "CYCLES")
    cheap = on_modal.backend(
        storage, max_workers=workers, gpu="RTX-PRO-6000", max_cost=0.01
    )

    cheap.check(many_frames())


def test_eleven_workers_are_the_first_that_must_bring_a_limit_for_their_first_minute(
    storage: LocalFolderStorage, on_modal: ModalStandIn
) -> None:
    snapshot_that_renders_with(storage, "CYCLES")
    eleven_cards = on_modal.backend(
        storage, max_workers=11, gpu="RTX-PRO-6000", max_cost=0.83
    )

    with pytest.raises(CannotRunJobError, match="first minute of the job's 11 workers"):
        eleven_cards.check(many_frames())
    replace(eleven_cards, max_cost=0.84).check(many_frames())
    replace(eleven_cards, max_workers=10).check(many_frames())


def test_ten_workers_with_the_dearest_card_pay_for_their_first_minute_at_the_default() -> (
    None
):
    dearest = max(worker_second(card) for card in OFFERED_GPUS)

    assert WORKERS_AT_ANY_LIMIT == 10
    assert 10 * 75 * dearest < DEFAULT_MAX_COST < 11 * 75 * dearest * 2


def test_job_with_fewer_chunks_than_workers_is_asked_to_pay_for_a_worker_a_chunk(
    storage: LocalFolderStorage, on_modal: ModalStandIn
) -> None:
    snapshot_that_renders_with(storage, "CYCLES")
    fifty_cards = on_modal.backend(storage, max_workers=50, gpu="RTX-PRO-6000")
    ten_chunks, twenty_chunks = (
        replace(job(), frame_end=20),
        replace(job(), frame_end=40),
    )

    fifty_cards.check(ten_chunks)
    with pytest.raises(CannotRunJobError, match="first minute of the job's 20 workers"):
        fifty_cards.check(twenty_chunks)
    assert (len(ten_chunks.chunks()), len(twenty_chunks.chunks())) == (10, 20)


def test_many_workers_of_a_job_that_names_several_cards_must_pay_at_the_dearest(
    storage: LocalFolderStorage, on_modal: ModalStandIn
) -> None:
    snapshot_that_renders_with(storage, "CYCLES")

    def fifty(gpu: str, dollars: float) -> ModalBackend:
        return on_modal.backend(storage, max_workers=50, gpu=gpu, max_cost=dollars)

    for in_order in ("A10,RTX-PRO-6000", "RTX-PRO-6000,L40S,A10"):
        fifty(in_order, 3.80).check(many_frames())
        with pytest.raises(CannotRunJobError, match=r"limit of \$3\.80 or more"):
            fifty(in_order, 3.79).check(many_frames())
    fifty("A10,L40S", 2.34).check(many_frames())
    with pytest.raises(CannotRunJobError, match=r"limit of \$2\.34 or more"):
        fifty("A10,L40S", 2.33).check(many_frames())


def test_job_as_a_submit_makes_it_is_asked_to_pay_for_the_workers_its_frames_are_split_for(
    storage: LocalFolderStorage, on_modal: ModalStandIn
) -> None:
    snapshot_that_renders_with(storage, "CYCLES")
    fifty_cards = on_modal.backend(storage, max_workers=50, gpu="RTX-PRO-6000")
    split_to_its_workers = replace(job(), frame_end=62, chunk_size=None)
    with_a_chunk_for_each = replace(split_to_its_workers, frame_end=124)

    with pytest.raises(CannotRunJobError, match="first minute of the job's 31 workers"):
        fifty_cards.check(split_to_its_workers)
    replace(fifty_cards, max_cost=2.36).check(split_to_its_workers)
    assert 2.35 < 31 * 75 * worker_second("RTX-PRO-6000") <= 2.36
    with pytest.raises(CannotRunJobError, match="first minute of the job's 50 workers"):
        replace(fifty_cards, max_cost=2.36).check(with_a_chunk_for_each)


def test_gpu_whose_price_is_not_known_is_refused_because_its_cost_has_no_limit(
    storage: LocalFolderStorage, on_modal: ModalStandIn
) -> None:
    with pytest.raises(CannotRunJobError, match="no price for the GPU 'RTX-9090'"):
        on_modal.backend(storage, gpu="RTX-9090").check(job())

    assert on_modal.spawned == []


def snapshot_that_renders_with(
    storage: Storage, engine: str, resolution: tuple[int, int] = (16, 16)
) -> None:
    manifest = Manifest(
        snapshot_id=SNAPSHOT_ID,
        created_at="2026-11-27T22:00:00+00:00",
        blender_version=PINNED_BLENDER_VERSION,
        source=None,
        scene="Scene",
        engine=engine,
        frame_start=1,
        frame_end=4,
        frame_step=1,
        frame_rate=24,
        resolution=resolution,
        size=5,
        sha256="ab" * 32,
        files=(PackedFile(path="scene.blend", size=5, sha256="cd" * 32),),
        findings=(),
    )
    storage.put(manifest_key(SNAPSHOT_ID), manifest.to_json().encode())


@pytest.mark.parametrize(
    ("engine", "name"),
    [
        ("BLENDER_WORKBENCH", "Workbench"),
        ("AN_ADDON_ENGINE", "AN_ADDON_ENGINE"),
    ],
)
def test_gpu_is_refused_for_a_snapshot_of_an_engine_not_measured_on_a_gpu(
    storage: LocalFolderStorage, on_modal: ModalStandIn, engine: str, name: str
) -> None:
    snapshot_that_renders_with(storage, engine)

    with pytest.raises(CannotRunJobError) as refusal:
        on_modal.backend(storage, gpu=GPU).check(job())

    assert str(refusal.value) == (
        f"The snapshot renders with {name}, and a job is given a GPU on Modal for "
        "Cycles and EEVEE only: those two were measured there on a GPU, and no "
        "other engine was run on one yet. Submit the snapshot without a GPU, and "
        "it renders on CPU workers."
    )
    assert on_modal.spawned == []
    assert list(storage.list("jobs/")) == []


@pytest.mark.parametrize("engine", ["CYCLES", "BLENDER_EEVEE"])
def test_gpu_is_taken_for_a_snapshot_that_renders_with_cycles_or_eevee(
    storage: LocalFolderStorage, on_modal: ModalStandIn, engine: str
) -> None:
    snapshot_that_renders_with(storage, engine)

    on_modal.backend(storage, gpu=GPU).check(job())


def test_job_without_a_gpu_is_not_asked_which_engine_renders_it(
    storage: LocalFolderStorage, backend: ModalBackend
) -> None:
    snapshot_that_renders_with(storage, "BLENDER_WORKBENCH")

    backend.check(job())


def test_submit_of_a_job_with_a_gpu_answers_with_the_gpu_and_the_status_says_it(
    storage: LocalFolderStorage, on_modal: ModalStandIn
) -> None:
    snapshot_that_renders_with(storage, "CYCLES")
    on_a_gpu = on_modal.backend(storage, gpu=GPU)

    with_a_gpu = operations.submit(storage, on_a_gpu, SNAPSHOT_ID)
    without = operations.submit(storage, on_modal.backend(storage), SNAPSHOT_ID)

    assert (with_a_gpu["gpu"], without["gpu"]) == ("RTX-PRO-6000", None)
    assert operations.status(storage, with_a_gpu["job_id"])["gpu"] == "RTX-PRO-6000"
    assert operations.status(storage, without["job_id"])["gpu"] is None
    assert [spawned[4] for spawned in on_modal.spawned] == ["RTX-PRO-6000", None]


def test_modal_backend_of_a_storage_gets_the_fastest_card_when_none_is_named() -> None:
    renders = ModalVolumeStorage("renders")

    assert modal_backend(renders, gpu=True).gpu == JOB_GPU == "RTX-PRO-6000"
    assert modal_backend(renders).gpu is None
    assert JOB_GPU in GPU_SECOND


def test_card_a_submit_names_goes_to_the_job_process_and_into_the_job(
    storage: LocalFolderStorage, on_modal: ModalStandIn
) -> None:
    job_id = on_modal.backend(storage, gpu="L40S").submit(job())

    assert on_modal.spawned == [(APP_NAME, JOB_PROCESS, storage, job_id, "L40S", 10.0)]
    assert JobSpec.from_json(storage.get(spec_key(job_id))).gpu == "L40S"
    assert operations.status(storage, job_id)["gpu"] == "L40S"


def test_cards_a_submit_names_in_order_go_to_the_job_process_and_into_the_job(
    storage: LocalFolderStorage, on_modal: ModalStandIn
) -> None:
    snapshot_that_renders_with(storage, "CYCLES")
    in_order = modal_backend(storage, gpu="rtx-pro-6000, a10").gpu
    backend = on_modal.backend(storage, gpu=in_order)

    backend.check(job())
    submitted = operations.submit(storage, backend, SNAPSHOT_ID)

    job_id = submitted["job_id"]
    assert in_order == submitted["gpu"] == "RTX-PRO-6000,A10"
    assert on_modal.spawned[-1][2:5] == (storage, job_id, "RTX-PRO-6000,A10")
    assert JobSpec.from_json(storage.get(spec_key(job_id))).gpu == "RTX-PRO-6000,A10"
    assert operations.status(storage, job_id)["gpu"] == "RTX-PRO-6000,A10"


def test_job_whose_cards_include_one_without_a_price_is_refused(
    storage: LocalFolderStorage, on_modal: ModalStandIn
) -> None:
    with pytest.raises(CannotRunJobError, match="no price for the GPU 'RTX-9090'"):
        on_modal.backend(storage, gpu="L40S,RTX-9090").check(job())

    assert on_modal.spawned == []


@pytest.mark.parametrize("limits", [{"max_workers": 0}, {"max_cost": 0}])
def test_limit_that_is_none_is_refused_before_anything_is_written(
    storage: LocalFolderStorage, on_modal: ModalStandIn, limits: dict[str, Any]
) -> None:
    with pytest.raises(JobError):
        on_modal.backend(storage, **limits).submit(job())

    assert storage.list() == []
    assert on_modal.spawned == []


def test_storage_of_a_job_is_registered_with_the_days_its_jobs_are_kept(
    storage: LocalFolderStorage, on_modal: ModalStandIn
) -> None:
    on_modal.backend(storage, keep_days=7).submit(job())

    assert on_modal.storages == {storage: 7}


@pytest.mark.parametrize(
    ("app", "jobs", "storages"),
    [
        (APP_NAME, "berd-jobs", "berd-storages"),
        ("render-farm", "render-farm-jobs", "render-farm-storages"),
    ],
)
def test_job_and_its_storage_go_into_the_registers_of_the_app_it_is_submitted_to(
    storage: LocalFolderStorage,
    on_modal: ModalStandIn,
    monkeypatch: pytest.MonkeyPatch,
    app: str,
    jobs: str,
    storages: str,
) -> None:
    opened: dict[str, dict] = {}
    for open_named in ("register_named", "storages_named"):
        monkeypatch.setattr(
            modal_backend_module, open_named, lambda name: opened.setdefault(name, {})
        )
    on_modal.put_app(*PINNED_FOR_MODAL, app=app)
    backend = replace(
        on_modal.backend(storage, app=app), open_register=None, open_storages=None
    )

    job_id = backend.submit(job())

    assert opened == {jobs: {job_id: storage}, storages: {storage: 30}}


def test_days_to_keep_jobs_come_from_what_is_given_then_the_variable_then_30(
    storage: LocalFolderStorage,
) -> None:
    variable = {KEEP_DAYS_VARIABLE: "7"}

    assert modal_backend(storage, environment={}).keep_days == 30
    assert modal_backend(storage, environment=variable).keep_days == 7
    assert modal_backend(storage, keep_days=2, environment=variable).keep_days == 2
    with pytest.raises(JobError, match="BERD_KEEP_DAYS is 'never'"):
        modal_backend(storage, environment={KEEP_DAYS_VARIABLE: "never"})


def test_job_process_is_told_how_long_a_chunk_may_wait_for_a_worker_to_start(
    storage: LocalFolderStorage, on_modal: ModalStandIn
) -> None:
    job_id = on_modal.backend(storage, start_minutes=2.5).submit(job())

    assert on_modal.spawned == [(APP_NAME, JOB_PROCESS, storage, job_id, None, 2.5)]


def test_minutes_to_wait_for_a_start_come_from_what_is_given_then_the_variable_then_10(
    storage: LocalFolderStorage,
) -> None:
    variable = {START_MINUTES_VARIABLE: "45"}

    assert DEFAULT_START_MINUTES == 10
    assert modal_backend(storage, environment={}).start_minutes == 10
    assert modal_backend(storage, environment=variable).start_minutes == 45
    assert (
        modal_backend(storage, start_minutes=0.5, environment=variable).start_minutes
        == 0.5
    )
    assert backend_for(ModalVolumeStorage("renders"), start_minutes=3) == ModalBackend(
        ModalVolumeStorage("renders"), start_minutes=3
    )
    with pytest.raises(JobError, match="BERD_START_MINUTES is 'soon'"):
        modal_backend(storage, environment={START_MINUTES_VARIABLE: "soon"})


def test_limits_come_from_what_is_given_then_the_variables_then_the_defaults(
    storage: LocalFolderStorage,
) -> None:
    variables = {MAX_WORKERS_VARIABLE: "8", MAX_COST_VARIABLE: "12.5"}

    assert modal_backend(storage, environment={}) == ModalBackend(
        storage, max_workers=4, max_cost=1.0
    )
    assert modal_backend(storage, environment=variables) == ModalBackend(
        storage, max_workers=8, max_cost=12.5
    )
    assert modal_backend(storage, 2, 0.5, environment=variables) == ModalBackend(
        storage, max_workers=2, max_cost=0.5
    )
    assert modal_backend(
        storage, environment={MAX_WORKERS_VARIABLE: "", MAX_COST_VARIABLE: ""}
    ) == ModalBackend(storage)


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        (MAX_WORKERS_VARIABLE, "many"),
        (MAX_WORKERS_VARIABLE, "2.5"),
        (MAX_WORKERS_VARIABLE, "0"),
        (MAX_COST_VARIABLE, "a dollar"),
        (MAX_COST_VARIABLE, "0"),
        (MAX_COST_VARIABLE, "-1"),
        (MAX_COST_VARIABLE, "inf"),
        (MAX_COST_VARIABLE, "nan"),
    ],
)
def test_variable_that_is_no_limit_is_named_with_what_it_holds(
    storage: LocalFolderStorage, variable: str, value: str
) -> None:
    with pytest.raises(JobError) as refused:
        modal_backend(storage, environment={variable: value})

    assert str(refused.value) == (
        f"{variable} is {value!r}, and must be a number above 0."
    )


def named(job_id: str) -> dict[str, dict[str, str]]:
    return {"env": {"BERD_JOB": job_id}}


def test_job_process_of_each_job_is_asked_for_with_options_no_job_before_it_had(
    storage: LocalFolderStorage, on_modal: ModalStandIn, backend: ModalBackend
) -> None:
    first, second = backend.submit(job()), backend.submit(job())

    asked_for_first, asked_for_second = on_modal.options
    assert asked_for_first != asked_for_second
    assert asked_for_first["env"] == {"BERD_JOB": first}
    assert asked_for_second["env"] == {"BERD_JOB": second}


def test_job_names_the_build_it_is_submitted_to_before_its_process_is_started(
    storage: LocalFolderStorage,
    on_modal: ModalStandIn,
    backend: ModalBackend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    named_at_the_start: list[bytes] = []
    spawn = FunctionStandIn.spawn

    def spawn_and_read(function: FunctionStandIn, *arguments: object) -> CallStandIn:
        named_at_the_start.append(storage.get(build_key(str(arguments[1]))))
        return spawn(function, *arguments)

    monkeypatch.setattr(FunctionStandIn, "spawn", spawn_and_read)

    job_id = backend.submit(job())

    assert named_at_the_start == [backend.source.encode()]
    assert storage.get(build_key(job_id)) == backend.source.encode()


def test_job_process_of_a_job_in_a_modal_volume_is_started_with_the_volume_mounted(
    storage: LocalFolderStorage,
    on_modal: ModalStandIn,
    backend: ModalBackend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    volumes = {"/mnt/modal-volume-renders": "the Volume renders"}
    monkeypatch.setattr(modal_app, "volumes_to_mount", lambda storage: volumes)

    job_id = backend.submit(job())

    assert on_modal.options == [
        {"gpu": None, "volumes": volumes, "region": "us-east", **named(job_id)}
    ]
    assert on_modal.spawned == [(APP_NAME, JOB_PROCESS, storage, job_id, None, 10.0)]


def test_job_process_of_a_job_with_large_frames_is_started_with_the_memory_its_video_needs(
    storage: LocalFolderStorage, on_modal: ModalStandIn, backend: ModalBackend
) -> None:
    snapshot_that_renders_with(storage, "CYCLES", (4096, 3072))

    job_id = backend.submit(job())

    in_its_region = {"gpu": None, "volumes": {}, "region": "us-east"}
    assert on_modal.options == [{**in_its_region, **named(job_id), "memory": 8691}]
    assert on_modal.spawned == [(APP_NAME, JOB_PROCESS, storage, job_id, None, 10.0)]


def test_job_process_of_a_job_that_names_a_resolution_is_started_with_the_memory_of_that(
    storage: LocalFolderStorage, on_modal: ModalStandIn, backend: ModalBackend
) -> None:
    snapshot_that_renders_with(storage, "CYCLES", (1920, 1080))

    job_id = backend.submit(job(width=4096, height=3072))

    in_its_region = {"gpu": None, "volumes": {}, "region": "us-east"}
    assert on_modal.options == [{**in_its_region, **named(job_id), "memory": 8691}]
    assert JobSpec.from_json(storage.get(spec_key(job_id))).resolution == (4096, 3072)


def test_job_process_of_a_job_at_a_small_resolution_of_a_large_scene_is_started_as_a_small_one(
    storage: LocalFolderStorage, on_modal: ModalStandIn, backend: ModalBackend
) -> None:
    snapshot_that_renders_with(storage, "CYCLES", (4096, 3072))

    job_id = backend.submit(job(width=1920, height=1080))

    assert on_modal.options == [
        {"gpu": None, "volumes": {}, "region": "us-east", **named(job_id)}
    ]


def test_limit_fifty_workers_need_follows_the_resolution_a_job_names(
    storage: LocalFolderStorage, on_modal: ModalStandIn
) -> None:
    snapshot_that_renders_with(storage, "CYCLES", (1920, 1080))
    large = replace(many_frames(), width=HEAVY[0], height=HEAVY[1])

    def with_a_limit_of(dollars: float) -> ModalBackend:
        return on_modal.backend(
            storage, max_workers=50, gpu="RTX-PRO-6000", max_cost=dollars
        )

    with_a_limit_of(3.80).check(many_frames())
    with_a_limit_of(3.83).check(large)
    with pytest.raises(CannotRunJobError, match=r"limit of \$3\.83 or more"):
        with_a_limit_of(3.82).check(large)


def test_job_that_modal_does_not_start_says_what_memory_its_job_process_was_asked_for_with(
    storage: LocalFolderStorage, on_modal: ModalStandIn, backend: ModalBackend
) -> None:
    snapshot_that_renders_with(storage, "CYCLES", (1920, 1080))
    on_modal.starts_nothing = InvalidError("Modal has no container of that memory.")

    with pytest.raises(ModalBackendError) as failed:
        backend.submit(job(width=65536, height=65536))

    assert str(failed.value) == (
        "Modal did not start the job, so nothing renders. "
        "Modal said: Modal has no container of that memory. "
        "The job process was asked for with 2,792,241 MiB of memory, for the video "
        "of frames of 65536 by 65536."
    )
    (job_id,) = {stored.key.split("/")[1] for stored in storage.list("jobs/")}
    assert backend.status(job_id).state is JobState.CANCELLED
    assert closed_key(job_id) in keys_of(storage, job_id)
    assert on_modal.spawned == []


@pytest.mark.parametrize("resolution", [(1920, 1080), (16, 16)])
def test_job_process_of_a_job_with_small_frames_is_started_as_it_was_before(
    storage: LocalFolderStorage,
    on_modal: ModalStandIn,
    backend: ModalBackend,
    resolution: tuple[int, int],
) -> None:
    snapshot_that_renders_with(storage, "CYCLES", resolution)

    job_id = backend.submit(job())

    assert on_modal.options == [
        {"gpu": None, "volumes": {}, "region": "us-east", **named(job_id)}
    ]


def test_job_process_of_a_snapshot_whose_manifest_is_no_manifest_is_started_as_before(
    storage: LocalFolderStorage, on_modal: ModalStandIn, backend: ModalBackend
) -> None:
    storage.put(manifest_key(SNAPSHOT_ID), b"{}")

    job_id = backend.submit(job())

    assert on_modal.options == [
        {"gpu": None, "volumes": {}, "region": "us-east", **named(job_id)}
    ]


def test_job_process_is_asked_for_in_the_region_of_modals_servers_whatever_the_storage(
    storage: LocalFolderStorage, on_modal: ModalStandIn, backend: ModalBackend
) -> None:
    backend.submit(job())

    assert [asked["region"] for asked in on_modal.options] == ["us-east"]


def test_gpu_of_the_backend_goes_to_the_job_process_and_into_the_job(
    storage: LocalFolderStorage, on_modal: ModalStandIn
) -> None:
    job_id = on_modal.backend(storage, gpu=GPU).submit(job())

    assert on_modal.options == [
        {"gpu": None, "volumes": {}, "region": "us-east", **named(job_id)}
    ]
    assert on_modal.spawned == [(APP_NAME, JOB_PROCESS, storage, job_id, GPU, 10.0)]
    assert JobSpec.from_json(storage.get(spec_key(job_id))).gpu == GPU


def test_job_of_a_backend_without_a_gpu_has_none(
    storage: LocalFolderStorage, backend: ModalBackend
) -> None:
    job_id = backend.submit(replace(job(), gpu=GPU))

    assert JobSpec.from_json(storage.get(spec_key(job_id))).gpu is None


def test_job_that_modal_does_not_start_is_cancelled_and_closed(
    storage: LocalFolderStorage, on_modal: ModalStandIn, backend: ModalBackend
) -> None:
    on_modal.starts_nothing = ConnectionError("Could not connect to the Modal server.")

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


def the_one_job(storage: Storage) -> str:
    (job_id,) = {stored.key.split("/")[1] for stored in storage.list()}
    return job_id


def eventually(happened: Callable[[], bool]) -> bool:
    deadline = time.monotonic() + LATE_SECONDS
    while not happened() and time.monotonic() < deadline:
        time.sleep(0.01)
    return happened()


def test_submit_whose_start_modal_never_answers_fails_in_time_and_cancels_the_job(
    storage: LocalFolderStorage, on_modal: ModalStandIn
) -> None:
    backend = on_modal.backend(storage, **GIVES_UP_SOON)
    on_modal.never_answers = {SPAWN}
    began = time.monotonic()

    with pytest.raises(ModalBackendError) as failed:
        backend.submit(job())

    assert time.monotonic() - began < HANG_SECONDS / 2
    job_id = the_one_job(storage)
    assert str(failed.value) == (
        f"{NO_ANSWER} when job {job_id} was to be started. {NOTHING_RENDERS} "
        "Submit the snapshot again."
    )
    assert backend.status(job_id).state is JobState.CANCELLED
    assert closed_key(job_id) in keys_of(storage, job_id)
    assert on_modal.cancelled == []

    on_modal.answers_after_all.set()

    assert eventually(lambda: on_modal.cancelled == [CALL_ID])


def test_submit_whose_call_id_is_never_stored_stops_the_call_and_cancels_the_job(
    never_stores: Callable[..., NeverStores], on_modal: ModalStandIn
) -> None:
    storage = never_stores("/modal-call")
    backend = on_modal.backend(storage, **GIVES_UP_SOON)

    with pytest.raises(ModalBackendError) as failed:
        backend.submit(job())

    job_id = the_one_job(storage)
    assert str(failed.value) == (
        f"{NO_ANSWER} when the id of the call of job {job_id} was to be written. "
        f"{NOTHING_RENDERS} Submit the snapshot again."
    )
    assert on_modal.cancelled == [CALL_ID]
    assert backend.status(job_id).state is JobState.CANCELLED
    assert closed_key(job_id) in keys_of(storage, job_id)


def test_submit_whose_job_is_never_stored_starts_nothing_and_cancels_a_job_that_comes_late(
    never_stores: Callable[..., NeverStores], on_modal: ModalStandIn
) -> None:
    storage = never_stores("/job.json")
    backend = on_modal.backend(storage, **GIVES_UP_SOON)

    with pytest.raises(ModalBackendError) as failed:
        backend.submit(job())

    assert str(failed.value) == (
        f"{NO_ANSWER} when the job was to be written, so nothing was started. "
        "Submit the snapshot again."
    )
    assert on_modal.spawned == []
    assert storage.list() == []

    storage.stores_after_all.set()

    assert eventually(lambda: any(key.endswith("/closed") for key in keys(storage)))
    assert backend.status(the_one_job(storage)).state is JobState.CANCELLED
    assert on_modal.spawned == []


def test_job_that_can_be_neither_started_nor_cancelled_is_named_with_the_way_to_cancel_it(
    never_stores: Callable[..., NeverStores], on_modal: ModalStandIn
) -> None:
    storage = never_stores("/claim")
    on_modal.never_answers = {SPAWN}

    with pytest.raises(ModalBackendError) as failed:
        on_modal.backend(storage, **GIVES_UP_SOON).submit(job())

    job_id = the_one_job(storage)
    assert str(failed.value) == (
        f"{NO_ANSWER} when job {job_id} was to be started. The job could not be "
        f"cancelled either, so it may render: run `berd cancel {job_id}`. "
        "Submit the snapshot again."
    )


@pytest.mark.parametrize("request_to_modal", [LOOKUP_OF_THE_APP, LOOKUP_OF_A_FUNCTION])
def test_check_that_modal_never_answers_refuses_the_job_in_time(
    storage: LocalFolderStorage, on_modal: ModalStandIn, request_to_modal: str
) -> None:
    on_modal.never_answers = {request_to_modal}

    with pytest.raises(CannotRunJobError) as refused:
        on_modal.backend(storage, **GIVES_UP_SOON).check(job())

    assert str(refused.value) == (
        f"{NO_ANSWER} when it was asked whether it can render the job. "
        "Nothing was written or started. Try again."
    )
    assert storage.list() == []


@pytest.mark.parametrize(
    ("on_modal", "request_to_modal"),
    [
        (ModalStandIn.with_app(*PINNED_FOR_MODAL), LOOKUP_OF_THE_APP),
        (ModalStandIn(), DEPLOY),
    ],
    ids=["lookup of the app", "deploy"],
)
def test_submit_that_modal_never_answers_about_the_app_writes_no_job(
    storage: LocalFolderStorage, on_modal: ModalStandIn, request_to_modal: str
) -> None:
    on_modal.never_answers = {request_to_modal}

    try:
        with pytest.raises(ModalBackendError) as failed:
            on_modal.backend(storage, **GIVES_UP_SOON).submit(job())
    finally:
        on_modal.answers_after_all.set()

    assert str(failed.value) == (
        "Modal did not answer in time about the app berd, so nothing "
        "renders: no answer within 0.3 seconds. Submit the snapshot again."
    )
    assert storage.list() == []
    assert on_modal.spawned == []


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


def test_cancel_of_a_done_job_returns_it_as_done_and_asks_nothing_of_modal(
    storage: LocalFolderStorage, on_modal: ModalStandIn, backend: ModalBackend
) -> None:
    job_id = backend.submit(job())
    assert claim(storage, job_id, RESULT)
    storage.put(video_key(job_id), b"video")
    before = keys_of(storage, job_id)

    cancelled = operations.cancel(backend, job_id)

    assert cancelled["state"] == "done"
    assert on_modal.cancelled == []
    assert keys_of(storage, job_id) == before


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


def test_cancel_whose_stop_modal_never_answers_says_so_in_time_and_stops_the_call_when_tried_again(
    storage: LocalFolderStorage, on_modal: ModalStandIn, backend: ModalBackend
) -> None:
    job_id = backend.submit(job())
    on_modal.never_answers = {CANCEL_OF_THE_CALL}
    began = time.monotonic()

    with pytest.raises(ModalBackendError) as failed:
        on_modal.backend(storage, **GIVES_UP_SOON).cancel(job_id)

    assert time.monotonic() - began < HANG_SECONDS / 2
    assert str(failed.value) == (
        f"Job {job_id} is cancelled, and its call {CALL_ID} on Modal was not "
        f"stopped, so it may still render. Cancel the job again. {NO_ANSWER}."
    )
    assert backend.status(job_id).state is JobState.CANCELLED
    assert closed_key(job_id) not in keys_of(storage, job_id)

    on_modal.never_answers = set()
    backend.cancel(job_id)

    assert on_modal.cancelled == [CALL_ID]
    assert closed_key(job_id) in keys_of(storage, job_id)


@pytest.fixture
def asked(on_modal: ModalStandIn) -> list[str]:
    return on_modal.cancelled


@pytest.fixture
def requests(tmp_path: Path, asked: list[str]) -> RecordsRequests:
    return RecordsRequests(tmp_path / "storage", asked)


def test_cancel_of_a_job_that_renders_asks_the_storage_five_times_and_modal_once(
    requests: RecordsRequests, on_modal: ModalStandIn, asked: list[str]
) -> None:
    backend = on_modal.backend(requests)
    job_id = backend.submit(job())
    asked.clear()

    backend.cancel(job_id)

    assert asked == [
        f"list jobs/{job_id}/",
        f"create {claim_key(job_id)}",
        f"put {cancel_key(job_id)}",
        f"get {call_key(job_id)}",
        CALL_ID,
        f"put {closed_key(job_id)}",
    ]


def test_cancel_of_a_closed_job_asks_the_storage_twice(
    requests: RecordsRequests, on_modal: ModalStandIn, asked: list[str]
) -> None:
    backend = on_modal.backend(requests)
    job_id = backend.submit(job())
    backend.cancel(job_id)
    asked.clear()

    backend.cancel(job_id)

    assert asked == [f"list jobs/{job_id}/", f"get {claim_key(job_id)}"]


def test_cancel_again_after_a_stop_that_modal_refused_asks_the_storage_four_times_and_modal_once(
    requests: RecordsRequests, on_modal: ModalStandIn, asked: list[str]
) -> None:
    backend = on_modal.backend(requests)
    job_id = backend.submit(job())
    on_modal.refuses = ConnectionError("Could not connect to the Modal server.")
    with pytest.raises(ModalBackendError):
        backend.cancel(job_id)
    on_modal.refuses = None
    asked.clear()

    backend.cancel(job_id)

    assert asked == [
        f"list jobs/{job_id}/",
        f"get {claim_key(job_id)}",
        f"get {call_key(job_id)}",
        CALL_ID,
        f"put {closed_key(job_id)}",
    ]


def test_cancel_of_a_job_that_has_its_result_asks_the_storage_twice(
    requests: RecordsRequests, on_modal: ModalStandIn, asked: list[str]
) -> None:
    backend = on_modal.backend(requests)
    job_id = backend.submit(job())
    claim(requests, job_id, RESULT)
    asked.clear()

    backend.cancel(job_id)

    assert asked == [f"list jobs/{job_id}/", f"get {claim_key(job_id)}"]


def test_cancel_of_a_job_whose_call_is_not_written_yet_looks_for_it_after_the_mark(
    requests: RecordsRequests, on_modal: ModalStandIn, asked: list[str]
) -> None:
    job_id = open_job(requests, job())
    asked.clear()

    on_modal.backend(requests).cancel(job_id)

    assert asked == [
        f"list jobs/{job_id}/",
        f"create {claim_key(job_id)}",
        f"put {cancel_key(job_id)}",
        f"get {call_key(job_id)}",
    ]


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
    assert backend_for(volume, max_workers=3, max_cost=2.5) == ModalBackend(
        volume, max_workers=3, max_cost=2.5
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
    assert captured.err == "berd submit: Could not connect to the Modal server.\n"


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
    try:
        call.get(timeout=CALL_ENDS_SECONDS)
    except RemoteError as stopped_by_modal:
        assert "cancelled" in str(stopped_by_modal)


@pytest.mark.modal
def test_job_submitted_where_no_app_is_deployed_gets_the_app_and_ends_with_a_video(
    modal_app_name: str,
    modal_volume_storage: ModalVolumeStorage,
    blender_version: str,
    scene_file: Path,
    probe_video: Callable[[Path], dict[str, Any]],
    tmp_path: Path,
    leave_aside: Callable[[ModalVolumeStorage, str], str],
    left_aside: Callable[[ModalVolumeStorage, str], list[str]],
) -> None:
    modal_volume_storage.put_file(scene_key(SNAPSHOT_ID), scene_file)
    backend = ModalBackend(modal_volume_storage, app=modal_app_name)
    spec = replace(job(blender_version), frame_end=8, chunk_size=None)
    with pytest.raises(CannotRunJobError, match="has no worker with Blender 4"):
        backend.check(replace(spec, blender_version=OTHER_BLENDER_VERSION))
    backend.check(spec)
    with pytest.raises(NotFoundError):
        modal.App.lookup(modal_app_name)

    job_id = backend.submit(spec)
    leave_aside(modal_volume_storage, f"jobs/{job_id}")

    assert modal.App.lookup(modal_app_name).get_tags() == {
        **modal_app.stamp(),
        APP_TAG: modal_app_name,
    }
    done = wait_until(lambda status: status.state not in RUNNING, backend, job_id)
    assert done == JobStatus(JobState.DONE, 8, 8)
    assert set(started_chunks(modal_volume_storage, job_id)) == {
        Chunk(1, 4),
        Chunk(5, 8),
    }
    volume = modal.Volume.from_name(modal_volume_storage.volume)
    assert STAGING_DIRECTORY in [entry.path for entry in volume.listdir("/")]
    modal_volume_storage.get_file(video_key(job_id), tmp_path / "render.mp4")
    assert probe_video(tmp_path / "render.mp4")["nb_read_frames"] == "8"
    backend.cancel(job_id)
    assert backend.status(job_id).state is JobState.DONE
    deadline = time.monotonic() + LEFT_ASIDE_SECONDS
    while left_aside(modal_volume_storage, f"jobs/{job_id}"):
        assert time.monotonic() < deadline, "What was left aside is still there"
        time.sleep(POLL_SECONDS)


@pytest.mark.modal
def test_job_cancelled_on_modal_while_it_renders_stops_rendering(
    deployed_app: str,
    modal_volume_storage: ModalVolumeStorage,
    blender_version: str,
    slow_scene_file: Path,
    slow_scene_frames: int,
) -> None:
    modal_volume_storage.put_file(scene_key(SNAPSHOT_ID), slow_scene_file)
    backend = ModalBackend(modal_volume_storage, app=deployed_app)
    one_long_chunk = replace(
        job(blender_version), frame_end=slow_scene_frames, chunk_size=slow_scene_frames
    )
    job_id = backend.submit(one_long_chunk)
    wait_until(lambda status: status.frames_done > 0, backend, job_id)

    cancelled = operations.cancel(backend, job_id)

    assert cancelled["state"] == "cancelled"
    assert closed_key(job_id) in keys_of(modal_volume_storage, job_id)
    has_ended(job_id, modal_volume_storage)
    time.sleep(LAST_FRAME_SECONDS)
    after_the_last_frame = backend.status(job_id)
    time.sleep(LAST_FRAME_SECONDS)
    assert (
        backend.status(job_id).frames_done
        == after_the_last_frame.frames_done
        < slow_scene_frames
    )
    assert after_the_last_frame.state is JobState.CANCELLED


@pytest.mark.modal
def test_submit_deploys_over_an_app_on_modal_built_from_other_source_and_a_job_cancelled_before_its_start_is_closed(
    deployed_app: str,
    modal_volume_storage: ModalVolumeStorage,
    blender_version: str,
    scene_file: Path,
) -> None:
    modal_volume_storage.put_file(scene_key(SNAPSHOT_ID), scene_file)
    older = {**modal_app.stamp(), SOURCE_TAG: OTHER_SOURCE}
    modal.App.lookup(deployed_app).set_tags(older)
    backend = ModalBackend(modal_volume_storage, app=deployed_app)
    job_id = backend.submit(
        replace(job(blender_version), frame_end=FRAMES, chunk_size=FRAMES)
    )

    backend.cancel(job_id)

    assert modal.App.lookup(deployed_app).get_tags() == {
        **modal_app.stamp(),
        APP_TAG: deployed_app,
    }
    assert backend.status(job_id).state is JobState.CANCELLED
    assert closed_key(job_id) in keys_of(modal_volume_storage, job_id)
    has_ended(job_id, modal_volume_storage)
    time.sleep(LAST_FRAME_SECONDS)
    assert backend.status(job_id).frames_done == 0


TAKEN_BY_THE_APP_BEFORE = "taken-by-the-app-before"
CALLS_AFTER_THE_DEPLOY = 30
BETWEEN_CALLS = 0.5


def deploy_an_app_from_before(name: str) -> modal.Function:
    """Deploys an app of another build under the name, and gives its job process.

    That job process renders nothing: it writes into the job that it took it.
    """
    before = modal.App(name, include_source=False)

    def took_the_job(storage: Storage, job_id: str, *limits: object) -> None:
        on_its_mount(storage).put(job_prefix(job_id) + TAKEN_BY_THE_APP_BEFORE, b"")

    before.function(
        name=JOB_PROCESS,
        image=modal_app.job_image(),
        serialized=True,
        cpu=0.25,
        timeout=CALL_ENDS_SECONDS,
        scaledown_window=modal_app.IDLE_SECONDS,
    )(took_the_job)
    with no_checkout_for_git():
        before.deploy(name=name, strategy=DEPLOY_STRATEGY)
    return modal.Function.from_name(name, JOB_PROCESS)


@pytest.mark.modal
def test_first_job_after_a_deploy_over_another_build_runs_on_the_build_that_was_deployed(
    modal_app_name: str,
    modal_volume_storage: ModalVolumeStorage,
    blender_version: str,
    scene_file: Path,
) -> None:
    """The job is started while Modal runs a container of the build before.

    For a call with the options of calls from before a deploy, Modal can start
    a container of the build before, and that container takes the calls that
    follow with those options. Every job process had the same options: the
    Volume and the region. So from the moment the deploy of this submit
    returns, calls with those options keep coming, two a second, and the
    submit goes on once the app before has taken one of them.
    """
    storage = modal_volume_storage
    storage.put_file(scene_key(SNAPSHOT_ID), scene_file)
    before = deploy_an_app_from_before(modal_app_name)
    with_the_options_before = with_its_volume(before, storage, region=JOB_REGION)
    limits = (None, DEFAULT_START_MINUTES)
    with_the_options_before.remote(storage, "a-job-before", *limits)
    other_source = {**modal_app.stamp(), SOURCE_TAG: OTHER_SOURCE}
    modal.App.lookup(modal_app_name).set_tags(other_source)

    def keep_calling() -> None:
        for number in range(CALLS_AFTER_THE_DEPLOY):
            with_the_options_before.spawn(storage, f"a-job-after-{number}", *limits)
            time.sleep(BETWEEN_CALLS)

    def app_before_took_a_call() -> bool:
        return any(
            stored.key.startswith("jobs/a-job-after-")
            and stored.key.endswith(TAKEN_BY_THE_APP_BEFORE)
            for stored in storage.list("jobs/")
        )

    calls = threading.Thread(target=keep_calling)

    def deploy_and_keep_calling(name: str) -> dict[str, Any]:
        deployed = modal_app.deploy(name)
        calls.start()
        while calls.is_alive() and not app_before_took_a_call():
            time.sleep(BETWEEN_CALLS)
        return deployed

    backend = ModalBackend(storage, app=modal_app_name, deploy=deploy_and_keep_calling)

    job_id = backend.submit(job(blender_version))

    calls.join()
    taken = job_prefix(job_id) + TAKEN_BY_THE_APP_BEFORE
    ended = wait_until(
        lambda status: status.state not in RUNNING or taken in keys_of(storage, job_id),
        backend,
        job_id,
    )
    assert taken not in keys_of(storage, job_id)
    assert ended == JobStatus(JobState.DONE, 4, 4)
    assert storage.get(build_key(job_id)) == modal_app.source_fingerprint().encode()


@pytest.mark.modal
def test_job_on_modal_with_one_worker_is_stopped_when_it_has_cost_what_it_may(
    deployed_app: str,
    modal_volume_storage: ModalVolumeStorage,
    blender_version: str,
    heavy_scene_file: Path,
) -> None:
    modal_volume_storage.put_file(scene_key(SNAPSHOT_ID), heavy_scene_file)
    backend = ModalBackend(
        modal_volume_storage, app=deployed_app, max_workers=1, max_cost=0.018
    )
    job_id = backend.submit(
        replace(job(blender_version), frame_end=FRAMES, chunk_size=FRAMES)
    )

    stopped = wait_until(lambda status: status.state not in RUNNING, backend, job_id)

    assert stopped.state is JobState.FAILED
    assert stopped.last_error.startswith(
        "The job reached its cost limit of $0.018, and its workers were stopped."
    )
    assert (stopped.frames_done, stopped.estimated_cost) == (0, None)


@pytest.mark.modal
def test_older_app_on_modal_with_a_worker_this_berd_has_none_for_is_left_alone(
    deployed_app: str, modal_volume_storage: ModalVolumeStorage, blender_version: str
) -> None:
    older = {
        VERSION_TAG: "0.0.1",
        BLENDERS_TAG: f"{OTHER_BLENDER_VERSION}_9.9.9",
        SOURCE_TAG: OTHER_SOURCE,
    }
    modal.App.lookup(deployed_app).set_tags(older)
    backend = ModalBackend(modal_volume_storage, app=deployed_app)

    with pytest.raises(
        CannotRunJobError, match=r"Blender 4\.5\.0, 9\.9\.9, which berd"
    ):
        backend.check(job(blender_version))
    with pytest.raises(ModalBackendError, match="when no job is rendering"):
        backend.submit(job(blender_version))

    assert modal.App.lookup(deployed_app).get_tags() == older
    assert modal_volume_storage.list() == []
