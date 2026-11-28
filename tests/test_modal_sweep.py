import time
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import modal
import pytest
from modal.exception import (
    ConnectionError,
    FunctionTimeoutError,
    NotFoundError,
    RemoteError,
)

from blendercloud.backends import modal_sweep
from blendercloud.backends.base import job_status
from blendercloud.backends.job_process import (
    CANCEL,
    RESULT,
    cancel_job,
    claim,
    closed_key,
    open_job,
)
from blendercloud.backends.modal_app import (
    APP_NAME,
    SWEEP,
    chunk_task_name,
    worker_of_a_job,
)
from blendercloud.backends.modal_backend import ModalBackend
from blendercloud.backends.modal_call import call_key
from blendercloud.backends.modal_expiry import EXPIRY_STARTED, storages_named
from blendercloud.backends.modal_registers import registers_of
from blendercloud.backends.modal_sweep import (
    NEVER_STARTED,
    STARTING,
    STOPPED_ON_MODAL,
    CallState,
    register_named,
    state_of,
    sweep,
)
from blendercloud.core.job import (
    JobSpec,
    JobState,
    JobStatus,
    job_prefix,
    video_key,
)
from blendercloud.core.local_storage import LocalFolderStorage
from blendercloud.core.modal_storage import ModalVolumeStorage, volume_to_hand_on
from blendercloud.core.snapshot import scene_key
from blendercloud.core.storage import Storage

CALL_ID = "fc-01KSWEEPTEST"
FIRST_FRAME_SECONDS = 90
EXPIRY_SECONDS = 60
WORKER_STOPS_SECONDS = 30
LAST_FRAME_SECONDS = 4
SPEC = JobSpec(
    snapshot_id="launch-20261127",
    blender_version="5.2.5",
    frame_start=1,
    frame_end=4,
    frame_rate=24,
)
ENDS_OF_A_CALL = [
    RemoteError("Function call was cancelled by user or a failure."),
    RemoteError(""),
    FunctionTimeoutError("Task's current input hit its timeout of 86400s"),
    NotFoundError("No Function Call with ID 'fc-01' found"),
    OSError("No space left on device"),
    None,
]


class CallStandIn:
    def __init__(self, answer: BaseException | None, refuses: Exception | None) -> None:
        self.answer = answer
        self.refuses = refuses
        self.cancelled = False

    def get(self, timeout: float) -> None:
        assert timeout == 0
        if self.answer is not None:
            raise self.answer

    def cancel(self) -> None:
        if self.refuses is not None:
            raise self.refuses
        self.cancelled = True


class Calls:
    def __init__(self) -> None:
        self.answers: dict[str, BaseException | None] = {}
        self.refuses: Exception | None = None
        self.asked: list[CallStandIn] = []

    def find(self, call_id: str) -> CallStandIn:
        call = CallStandIn(self.answers.get(call_id, TimeoutError()), self.refuses)
        self.asked.append(call)
        return call

    def cancelled(self) -> int:
        return sum(call.cancelled for call in self.asked)


class Unreadable(LocalFolderStorage):
    def get(self, key: str) -> bytes:
        raise OSError("The Volume cannot be read")


@pytest.fixture
def storage(tmp_path: Path) -> LocalFolderStorage:
    return LocalFolderStorage(tmp_path / "storage")


@pytest.fixture
def calls() -> Calls:
    return Calls()


def submitted(storage: Storage, call_id: str | None = CALL_ID) -> str:
    job_id = open_job(storage, SPEC)
    if call_id is not None:
        storage.put(call_key(job_id), call_id.encode())
    return job_id


def keys_of(storage: Storage, job_id: str) -> set[str]:
    return {stored.key for stored in storage.list(job_prefix(job_id))}


def swept(storage: Storage, calls: Calls, *job_ids: str, **settings: Any) -> dict:
    register = dict.fromkeys(job_ids, storage)
    found = sweep(register, calls.find, **settings)
    assert sorted(register) == sorted(found["left"])
    return {outcome: jobs for outcome, jobs in found.items() if jobs}


def test_job_that_renders_while_its_call_runs_is_left_alone(
    storage: LocalFolderStorage, calls: Calls
) -> None:
    job_id = submitted(storage)
    before = keys_of(storage, job_id)

    assert swept(storage, calls, job_id) == {"left": [job_id]}

    assert keys_of(storage, job_id) == before
    assert calls.cancelled() == 0


def test_closed_job_is_forgotten_and_nothing_is_asked_of_modal(
    storage: LocalFolderStorage, calls: Calls
) -> None:
    job_id = submitted(storage)
    storage.put(closed_key(job_id), b"")

    assert swept(storage, calls, job_id) == {"forgotten": [job_id]}

    assert calls.asked == []


def test_job_whose_storage_no_longer_holds_it_is_forgotten(
    storage: LocalFolderStorage, calls: Calls
) -> None:
    assert swept(storage, calls, "5c07d2e9a1b4") == {"forgotten": ["5c07d2e9a1b4"]}


def test_cancelled_job_whose_call_still_runs_is_stopped_and_closed(
    storage: LocalFolderStorage, calls: Calls
) -> None:
    job_id = submitted(storage)
    cancel_job(storage, job_id)

    assert swept(storage, calls, job_id) == {"stopped": [job_id]}

    assert calls.cancelled() == 1
    assert job_status(storage, job_id) == JobStatus(JobState.CANCELLED, 0, 4)
    assert closed_key(job_id) in keys_of(storage, job_id)


def test_cancel_that_claimed_the_job_and_stopped_there_is_finished_by_the_sweep(
    storage: LocalFolderStorage, calls: Calls
) -> None:
    job_id = submitted(storage)
    assert claim(storage, job_id, CANCEL)

    assert swept(storage, calls, job_id) == {"stopped": [job_id]}

    assert calls.cancelled() == 1
    assert job_status(storage, job_id) == JobStatus(JobState.CANCELLED, 0, 4)


def test_cancelled_job_that_modal_does_not_stop_is_kept_for_the_next_sweep(
    storage: LocalFolderStorage, calls: Calls
) -> None:
    job_id = submitted(storage)
    cancel_job(storage, job_id)
    calls.refuses = ConnectionError("Could not connect to the Modal server.")

    assert swept(storage, calls, job_id) == {"left": [job_id]}
    assert closed_key(job_id) not in keys_of(storage, job_id)

    calls.refuses = None
    assert swept(storage, calls, job_id) == {"stopped": [job_id]}
    assert closed_key(job_id) in keys_of(storage, job_id)


def test_sweep_removes_what_workers_left_aside_from_the_jobs_it_closes_and_no_other(
    storage: LocalFolderStorage, calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    removed = []
    monkeypatch.setattr(
        modal_sweep,
        "remove_what_workers_left_aside",
        lambda storage, job_id: removed.append(
            (job_id, closed_key(job_id) in keys_of(storage, job_id))
        ),
    )
    renders = submitted(storage, "fc-01KRENDERS")
    gone = submitted(storage, "fc-01KGONE")
    calls.answers["fc-01KGONE"] = None
    cancelled = submitted(storage, "fc-01KCANCELLED")
    cancel_job(storage, cancelled)
    closed = submitted(storage, "fc-01KCLOSED")
    storage.put(closed_key(closed), b"")

    swept(storage, calls, renders, gone, cancelled, closed)

    assert removed == [(gone, True), (cancelled, True)]


@pytest.mark.parametrize("end", ENDS_OF_A_CALL, ids=repr)
def test_job_whose_call_is_gone_fails_with_what_can_have_stopped_it(
    storage: LocalFolderStorage, calls: Calls, end: Exception | None
) -> None:
    job_id = submitted(storage)
    calls.answers[CALL_ID] = end

    assert swept(storage, calls, job_id) == {"ended": [job_id]}

    assert job_status(storage, job_id) == JobStatus(
        JobState.FAILED, 0, 4, STOPPED_ON_MODAL
    )
    assert STOPPED_ON_MODAL == (
        "The process of the job on Modal stopped before the job had ended: it was "
        "cancelled there, its app was stopped, or it ran into its time limit. "
        "Submit the snapshot again."
    )
    assert storage.get(job_prefix(job_id) + "claim") == RESULT
    assert closed_key(job_id) in keys_of(storage, job_id)
    assert calls.cancelled() == 0


def test_job_is_not_ended_while_modal_cannot_say_what_became_of_its_call(
    storage: LocalFolderStorage, calls: Calls
) -> None:
    job_id = submitted(storage)
    calls.answers[CALL_ID] = ConnectionError("Could not connect to the Modal server.")

    assert swept(storage, calls, job_id) == {"left": [job_id]}

    assert job_status(storage, job_id) == JobStatus(JobState.RENDERING, 0, 4)


def test_job_that_claimed_its_result_and_left_none_fails_when_its_call_is_gone(
    storage: LocalFolderStorage, calls: Calls
) -> None:
    job_id = submitted(storage)
    assert claim(storage, job_id, RESULT)
    calls.answers[CALL_ID] = None

    assert swept(storage, calls, job_id) == {"ended": [job_id]}

    assert job_status(storage, job_id).state is JobState.FAILED


def test_done_job_that_was_not_closed_stays_done_and_is_closed(
    storage: LocalFolderStorage, calls: Calls
) -> None:
    job_id = submitted(storage)
    assert claim(storage, job_id, RESULT)
    storage.put(video_key(job_id), b"video")
    calls.answers[CALL_ID] = None

    assert swept(storage, calls, job_id) == {"ended": [job_id]}

    assert job_status(storage, job_id) == JobStatus(JobState.DONE, 4, 4)
    assert closed_key(job_id) in keys_of(storage, job_id)


def test_job_without_a_call_is_given_time_to_start_then_fails(
    storage: LocalFolderStorage, calls: Calls, tmp_path: Path
) -> None:
    job_id = submitted(storage, call_id=None)
    now = datetime.now(UTC)
    just_now = now + STARTING - timedelta(seconds=5)
    later = now + STARTING + timedelta(seconds=5)

    assert swept(storage, calls, job_id, now=just_now) == {"left": [job_id]}
    assert job_status(storage, job_id).state is JobState.RENDERING

    assert swept(storage, calls, job_id, now=later) == {"ended": [job_id]}
    assert job_status(storage, job_id) == JobStatus(
        JobState.FAILED, 0, 4, NEVER_STARTED
    )
    assert calls.asked == []


def test_cancelled_job_without_a_call_is_closed(
    storage: LocalFolderStorage, calls: Calls
) -> None:
    job_id = submitted(storage, call_id=None)
    cancel_job(storage, job_id)

    assert swept(storage, calls, job_id) == {"stopped": [job_id]}

    assert closed_key(job_id) in keys_of(storage, job_id)
    assert calls.asked == []


def test_job_that_cannot_be_swept_does_not_keep_the_others_from_being_swept(
    storage: LocalFolderStorage, calls: Calls, tmp_path: Path
) -> None:
    cancelled = submitted(storage)
    cancel_job(storage, cancelled)
    register = {"5c07d2e9a1b4": Unreadable(tmp_path / "other"), cancelled: storage}

    found = sweep(register, calls.find, gone=lambda storage: False)

    assert found["left"] == ["5c07d2e9a1b4"]
    assert found["stopped"] == [cancelled]
    assert list(register) == ["5c07d2e9a1b4"]


def test_job_that_cannot_be_swept_is_forgotten_when_modal_no_longer_has_its_volume(
    calls: Calls, tmp_path: Path
) -> None:
    deleted = Unreadable(tmp_path / "deleted")
    kept = Unreadable(tmp_path / "kept")
    register = {"5c07d2e9a1b4": deleted, "0a1b2c3d4e5f": kept}

    found = sweep(register, calls.find, gone=lambda storage: storage is deleted)

    assert found["forgotten"] == ["5c07d2e9a1b4"]
    assert found["left"] == ["0a1b2c3d4e5f"]
    assert register == {"0a1b2c3d4e5f": kept}
    assert calls.asked == []


@pytest.mark.parametrize(
    ("answer", "state"),
    [
        (TimeoutError(), CallState.RUNNING),
        *((end, CallState.GONE) for end in ENDS_OF_A_CALL),
        (ConnectionError("Could not connect to the Modal server."), CallState.UNKNOWN),
    ],
    ids=repr,
)
def test_call_runs_is_gone_or_cannot_be_told(
    answer: BaseException | None, state: CallState
) -> None:
    assert state_of(CallStandIn(answer, None)) is state


@pytest.mark.modal
def test_sweep_on_modal_called_as_its_schedule_calls_it_sweeps_the_registers_of_its_own_app(
    deployed_app: str, modal_volume_storage: ModalVolumeStorage
) -> None:
    storage = modal_volume_storage
    closed = open_job(storage, SPEC)
    storage.put(closed_key(closed), b"")
    jobs, storages = registers_of(deployed_app)
    register_named(jobs)[closed] = storage
    storages_named(storages)[storage] = 0

    def of_the_workspace() -> set[str]:
        real = set(registers_of(APP_NAME))
        return {found.name for found in modal.Dict.objects.list()} & real

    before = of_the_workspace()

    swept = modal.Function.from_name(deployed_app, SWEEP).remote()

    assert (jobs, storages) == (f"{deployed_app}-jobs", f"{deployed_app}-storages")
    assert swept["forgotten"] == [closed]
    assert list(register_named(jobs).keys()) == []
    deadline = time.monotonic() + EXPIRY_SECONDS
    while storage.list(job_prefix(closed)):
        assert time.monotonic() < deadline, "The expiry of the app removed nothing"
        time.sleep(1)
    started = storages_named(storages).get(EXPIRY_STARTED)
    assert abs(datetime.now(UTC) - started) < timedelta(minutes=5)
    assert of_the_workspace() == before


@pytest.mark.modal
def test_sweep_on_modal_ends_a_job_whose_call_was_cancelled_there_and_forgets_the_closed(
    deployed_app: str,
    modal_volume_storage: ModalVolumeStorage,
    blender_version: str,
    slow_scene_file: Path,
    slow_scene_frames: int,
    leave_aside: Callable[[ModalVolumeStorage, str], str],
    left_aside: Callable[[ModalVolumeStorage, str], list[str]],
) -> None:
    storage = modal_volume_storage
    storage.put_file(scene_key(SPEC.snapshot_id), slow_scene_file)
    frames = slow_scene_frames
    register, storages = f"{deployed_app}-jobs", f"{deployed_app}-storages"
    backend = ModalBackend(
        storage,
        app=deployed_app,
        max_workers=1,
        max_cost=0.03,
        open_register=partial(register_named, register),
    )
    one_long_chunk = replace(
        SPEC, blender_version=blender_version, frame_end=frames, chunk_size=frames
    )

    def rendered(job_id: str) -> int:
        return job_status(storage, job_id).frames_done

    try:
        storages_named(storages)[EXPIRY_STARTED] = datetime.now(UTC)
        cancelled = backend.submit(one_long_chunk)
        backend.cancel(cancelled)
        process_is_gone = open_job(storage, one_long_chunk)
        storage.put(call_key(process_is_gone), storage.get(call_key(cancelled)))
        register_named(register)[process_is_gone] = storage
        worker = worker_of_a_job(
            modal.Function.from_name(deployed_app, chunk_task_name(blender_version)),
            storage,
            None,
            process_is_gone,
            one_long_chunk.snapshot_id,
        )
        chunk = worker.spawn(
            storage, process_is_gone, 1, frames, volume_to_hand_on(storage)
        )
        deadline = time.monotonic() + FIRST_FRAME_SECONDS
        while not rendered(process_is_gone):
            assert time.monotonic() < deadline, "The worker stored no frame"
            time.sleep(1)
        registered = sorted(register_named(register).keys())
        left = leave_aside(storage, f"jobs/{process_is_gone}")

        modal.Function.from_name(deployed_app, SWEEP).remote(register, storages)

        assert left not in left_aside(storage, f"jobs/{process_is_gone}")
        assert registered == sorted([process_is_gone, cancelled])
        assert list(register_named(register).keys()) == []
    finally:
        for made in (register, storages):
            modal.Dict.objects.delete(made, allow_missing=True)
    stored = chunk.get(timeout=WORKER_STOPS_SECONDS)
    time.sleep(LAST_FRAME_SECONDS)
    assert stored == list(range(1, len(stored) + 1))
    assert 0 < len(stored) < frames
    assert job_status(storage, process_is_gone) == JobStatus(
        JobState.FAILED, len(stored), frames, STOPPED_ON_MODAL
    )
    assert job_status(storage, cancelled) == JobStatus(JobState.CANCELLED, 0, frames)
    for job_id in (process_is_gone, cancelled):
        assert closed_key(job_id) in keys_of(storage, job_id)
