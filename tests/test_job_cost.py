import json
import threading
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import modal
import pytest
from modal.exception import InternalError, NotFoundError

from berd import job_cost, job_list, operations, what_runs
from berd.backends.cost_limit import CostMeter
from berd.backends.job_count import Kept
from berd.backends.modal_jobs import NotEnded
from berd.backends.modal_registers import counts_of
from berd.core.job import (
    JobSpec,
    JobState,
    called_key,
    cancel_key,
    error_key,
    frame_key,
    spec_key,
    started_key,
    video_key,
)
from berd.core.local_storage import LocalFolderStorage
from berd.core.modal_storage import LINKS_APP, ModalVolumeStorage
from berd.core.storage import StoredObject

JOB_ID = "5c07d2e9a1b4"
SPEC = JobSpec(
    snapshot_id="3f9a1c0b77e2",
    blender_version="5.2.5",
    frame_start=1,
    frame_end=8,
    frame_rate=24,
    chunk_size=4,
    max_workers=2,
    max_cost=2.5,
)
COUNTED_AT = datetime(2026, 12, 29, 15, 4, 11, tzinfo=UTC)
PATIENCE = 0.3
HANG_SECONDS = 20


@dataclass(frozen=True)
class VolumeOnThisMachine(ModalVolumeStorage):
    folder: LocalFolderStorage = field(compare=False)

    def list(self, prefix: str = "") -> Sequence[StoredObject]:
        return self.folder.list(prefix)

    def get(self, key: str) -> bytes:
        return self.folder.get(key)

    def put(self, key: str, data: bytes) -> None:
        self.folder.put(key, data)


def a_count(spent: float, at: datetime = COUNTED_AT) -> str:
    meter = CostMeter(limit=2.5, job_second=0.0001, worker_second=0.001, spent=spent)
    return Kept(at.timestamp(), 42.0, meter.kept(), ("fc-1",), 0.002).to_json()


def store_job(storage: LocalFolderStorage | VolumeOnThisMachine) -> None:
    storage.put(spec_key(JOB_ID), SPEC.to_json().encode())
    for chunk in SPEC.chunks():
        storage.put(called_key(JOB_ID, chunk), b"")
        storage.put(started_key(JOB_ID, chunk), b"")
    storage.put(frame_key(JOB_ID, 1), b"a frame")


@pytest.fixture
def on_modal(tmp_path: Path) -> VolumeOnThisMachine:
    storage = VolumeOnThisMachine("berd", LocalFolderStorage(tmp_path / "volume"))
    store_job(storage)
    return storage


@pytest.fixture
def counts(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    kept = SimpleNamespace(of={}, asked=[])

    def kept_count(job_id: str) -> str | None:
        kept.asked.append(job_id)
        return kept.of.get(job_id)

    monkeypatch.setattr(job_cost, "kept_count", kept_count)
    return kept


@pytest.fixture
def never_answers() -> Iterator[threading.Event]:
    over = threading.Event()
    yield over
    over.set()


def test_status_of_a_job_that_renders_on_modal_tells_what_it_has_cost_so_far(
    on_modal: VolumeOnThisMachine, counts: SimpleNamespace
) -> None:
    counts.of[JOB_ID] = a_count(0.083149)

    found = operations.status(on_modal, JOB_ID)

    assert (found["state"], found["max_cost"]) == ("rendering", 2.5)
    assert (found["counted_cost"], found["counted_at"], found["counted_final"]) == (
        0.0831,
        "2026-12-29T15:04:11+00:00",
        False,
    )
    assert json.loads(json.dumps(found)) == found


def test_status_that_waits_reads_the_count_once(
    on_modal: VolumeOnThisMachine, counts: SimpleNamespace
) -> None:
    counts.of[JOB_ID] = a_count(0.5)

    found = operations.status(on_modal, JOB_ID, wait_seconds=1)

    assert found["counted_cost"] == 0.5
    assert counts.asked == [JOB_ID]


def test_job_on_the_local_machine_has_no_count_and_modal_is_not_asked(
    tmp_path: Path, counts: SimpleNamespace
) -> None:
    storage = LocalFolderStorage(tmp_path / "storage")
    store_job(storage)
    counts.of[JOB_ID] = a_count(0.5)

    found = operations.status(storage, JOB_ID)

    assert (found["counted_cost"], found["counted_at"], found["counted_final"]) == (
        None,
        None,
        None,
    )
    assert counts.asked == []


@pytest.mark.parametrize("ends_with", [video_key, error_key, cancel_key])
def test_job_that_has_ended_has_no_count_and_modal_is_not_asked(
    on_modal: VolumeOnThisMachine, counts: SimpleNamespace, ends_with: object
) -> None:
    on_modal.put(ends_with(JOB_ID), b"")
    counts.of[JOB_ID] = a_count(0.5)

    found = operations.status(on_modal, JOB_ID)

    assert found["state"] in ("done", "failed", "cancelled")
    assert (found["counted_cost"], found["counted_final"]) == (None, None)
    assert counts.asked == []


@pytest.mark.parametrize(
    "kept",
    [None, "not a count", json.dumps({"at": 1.0}), json.dumps(["a", "list"])],
    ids=["nothing kept yet", "no JSON", "another count", "a list"],
)
def test_job_whose_count_is_not_there_or_cannot_be_read_has_none(
    on_modal: VolumeOnThisMachine, counts: SimpleNamespace, kept: str | None
) -> None:
    counts.of[JOB_ID] = kept

    found = operations.status(on_modal, JOB_ID)

    assert (found["state"], found["counted_cost"]) == ("rendering", None)
    assert (found["counted_at"], found["counted_final"]) == (None, None)


def test_status_is_told_without_the_count_when_modal_refuses_it(
    on_modal: VolumeOnThisMachine, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuses(job_id: str) -> str:
        raise InternalError("Modal is busy")

    monkeypatch.setattr(job_cost, "kept_count", refuses)

    found = operations.status(on_modal, JOB_ID)

    assert (found["state"], found["frames_done"]) == ("rendering", 1)
    assert found["counted_cost"] is None


def test_status_is_told_without_the_count_when_modal_does_not_answer_in_time(
    on_modal: VolumeOnThisMachine,
    never_answers: threading.Event,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(job_cost, "COUNT_SECONDS", PATIENCE)
    monkeypatch.setattr(
        job_cost, "kept_count", lambda job_id: never_answers.wait(HANG_SECONDS)
    )

    found = operations.status(on_modal, JOB_ID)

    assert (found["state"], found["counted_cost"]) == ("rendering", None)


def test_count_is_read_from_the_dict_the_app_keeps_the_counts_of_its_jobs_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []

    def from_name(name: str) -> dict[str, str]:
        asked.append(name)
        return {JOB_ID: a_count(0.25)}

    monkeypatch.setattr(modal.Dict, "from_name", from_name)

    assert job_cost.kept_count(JOB_ID) == a_count(0.25)
    assert job_cost.kept_count("another-job") is None
    assert asked == [counts_of(LINKS_APP)] * 2 == ["berd-counts"] * 2


def test_workspace_whose_app_has_kept_no_count_yet_has_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class NoSuchDict:
        def get(self, key: str) -> str:
            raise NotFoundError("Dict 'berd-counts' not found")

    monkeypatch.setattr(modal.Dict, "from_name", lambda name: NoSuchDict())

    assert job_cost.kept_count(JOB_ID) is None


def test_counted_is_what_the_meter_of_the_job_process_has_spent(
    on_modal: VolumeOnThisMachine, counts: SimpleNamespace
) -> None:
    counts.of[JOB_ID] = a_count(1.23456789)

    found = job_cost.counted(on_modal, JOB_ID, JobState.STITCHING)

    assert found == job_cost.Counted(1.2346, "2026-12-29T15:04:11+00:00", False)


def test_berd_jobs_tells_the_count_of_a_job_that_renders_on_modal(
    on_modal: VolumeOnThisMachine, counts: SimpleNamespace
) -> None:
    counts.of[JOB_ID] = a_count(0.5)
    on_modal.put(spec_key("0a1b2c3d4e5f"), SPEC.to_json().encode())
    on_modal.put(video_key("0a1b2c3d4e5f"), b"the video")

    listed = job_list.jobs(on_modal)

    by_id = {job["job_id"]: job for job in listed["jobs"]}
    assert (by_id[JOB_ID]["counted_cost"], by_id[JOB_ID]["counted_final"]) == (
        0.5,
        False,
    )
    assert (
        by_id["0a1b2c3d4e5f"]["counted_cost"],
        by_id["0a1b2c3d4e5f"]["counted_final"],
    ) == (None, None)
    assert counts.asked == [JOB_ID]


def test_berd_running_tells_the_count_of_each_job(
    on_modal: VolumeOnThisMachine,
    counts: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    counts.of[JOB_ID] = a_count(0.5)
    monkeypatch.setattr(
        what_runs, "jobs_on_the_app", lambda: NotEnded({JOB_ID: on_modal})
    )
    monkeypatch.setattr(what_runs, "sandboxes_of_the_workstations", list)

    [job] = what_runs.what_runs()["jobs"]

    assert (job["counted_cost"], job["max_cost"]) == (0.5, 2.5)
