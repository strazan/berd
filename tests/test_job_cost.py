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
from berd.backends.job_count import Kept, KeptCost, cost_key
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
from berd.core.storage import ObjectExistsError, Storage, StoredObject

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


ENDED_AT = "2026-12-29T15:06:40+00:00"


def keep_the_cost(
    storage: VolumeOnThisMachine, cost: float = 0.215432, final: bool = True
) -> None:
    kept = KeptCost(JOB_ID, cost, ENDED_AT, final)
    storage.put(cost_key(JOB_ID), kept.to_json().encode())


@pytest.mark.parametrize("ends_with", [video_key, error_key, cancel_key])
def test_status_of_a_job_that_has_ended_tells_what_it_cost_in_the_end(
    on_modal: VolumeOnThisMachine, counts: SimpleNamespace, ends_with: object
) -> None:
    on_modal.put(ends_with(JOB_ID), b"")
    keep_the_cost(on_modal)
    counts.of[JOB_ID] = a_count(0.5)

    found = operations.status(on_modal, JOB_ID)

    assert found["state"] in ("done", "failed", "cancelled")
    assert (found["counted_cost"], found["counted_at"], found["counted_final"]) == (
        0.2154,
        ENDED_AT,
        True,
    )
    assert counts.asked == []


def test_job_that_ended_without_keeping_its_cost_tells_the_last_count_that_is_left(
    on_modal: VolumeOnThisMachine, counts: SimpleNamespace
) -> None:
    on_modal.put(error_key(JOB_ID), b"Modal stopped the process of the job")
    counts.of[JOB_ID] = a_count(0.5)

    found = operations.status(on_modal, JOB_ID)

    assert (found["state"], found["counted_cost"]) == ("failed", 0.5)
    assert (found["counted_at"], found["counted_final"]) == (
        "2026-12-29T15:04:11+00:00",
        False,
    )


def test_cost_the_sweep_kept_for_a_job_whose_process_was_gone_is_not_final(
    on_modal: VolumeOnThisMachine, counts: SimpleNamespace
) -> None:
    on_modal.put(error_key(JOB_ID), b"Modal stopped the process of the job")
    keep_the_cost(on_modal, final=False)

    found = operations.status(on_modal, JOB_ID)

    assert (found["counted_cost"], found["counted_final"]) == (0.2154, False)


def test_job_that_has_ended_and_kept_nothing_has_no_count(
    on_modal: VolumeOnThisMachine, counts: SimpleNamespace
) -> None:
    on_modal.put(video_key(JOB_ID), b"")

    found = operations.status(on_modal, JOB_ID)

    assert (found["counted_cost"], found["counted_at"], found["counted_final"]) == (
        None,
        None,
        None,
    )
    assert counts.asked == [JOB_ID]


@pytest.mark.parametrize(
    "kept",
    [
        b"no cost",
        b"{}",
        KeptCost("another-job", 9.0, ENDED_AT, True).to_json().encode(),
    ],
    ids=["no JSON", "another shape", "of another job"],
)
def test_kept_cost_that_is_no_cost_of_this_job_is_not_told(
    on_modal: VolumeOnThisMachine, counts: SimpleNamespace, kept: bytes
) -> None:
    on_modal.put(video_key(JOB_ID), b"")
    on_modal.put(cost_key(JOB_ID), kept)

    found = operations.status(on_modal, JOB_ID)

    assert (found["state"], found["counted_cost"]) == ("done", None)


def test_job_that_runs_tells_its_count_and_not_a_cost_that_lies_in_the_storage(
    on_modal: VolumeOnThisMachine, counts: SimpleNamespace
) -> None:
    keep_the_cost(on_modal, cost=9.0)
    counts.of[JOB_ID] = a_count(0.5)

    found = operations.status(on_modal, JOB_ID)

    assert (found["counted_cost"], found["counted_final"]) == (0.5, False)


def test_job_on_the_local_machine_that_has_ended_reads_no_cost(
    tmp_path: Path, counts: SimpleNamespace
) -> None:
    storage = LocalFolderStorage(tmp_path / "storage")
    store_job(storage)
    storage.put(video_key(JOB_ID), b"")
    storage.put(
        cost_key(JOB_ID), KeptCost(JOB_ID, 9.0, ENDED_AT, True).to_json().encode()
    )

    found = operations.status(storage, JOB_ID)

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


def test_berd_jobs_tells_the_count_of_a_job_that_renders_and_the_cost_an_ended_job_kept(
    on_modal: VolumeOnThisMachine, counts: SimpleNamespace
) -> None:
    counts.of[JOB_ID] = a_count(0.5)
    done, before = "0a1b2c3d4e5f", "77e2ab015c07"
    for ended in (done, before):
        on_modal.put(spec_key(ended), SPEC.to_json().encode())
        on_modal.put(video_key(ended), b"the video")
        counts.of[ended] = a_count(9.0)
    kept = KeptCost(done, 0.215432, ENDED_AT, True)
    on_modal.put(cost_key(done), kept.to_json().encode())

    listed = job_list.jobs(on_modal)

    told = {
        job["job_id"]: (job["counted_cost"], job["counted_final"])
        for job in listed["jobs"]
    }
    assert told == {JOB_ID: (0.5, False), done: (0.2154, True), before: (None, None)}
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


def test_every_storage_keeps_the_cost_of_a_job_beside_its_jobs(
    each_storage: Storage,
) -> None:
    final = KeptCost(JOB_ID, 0.215432, ENDED_AT, True)
    left = KeptCost(JOB_ID, 0.2, "2026-12-29T15:06:35+00:00", False)

    each_storage.create(cost_key(JOB_ID), left.to_json().encode())
    each_storage.put(cost_key(JOB_ID), final.to_json().encode())

    assert KeptCost.from_json(each_storage.get(cost_key(JOB_ID))) == final
    assert [stored.key for stored in each_storage.list("costs/")] == [
        f"costs/{JOB_ID}.json"
    ]
    assert [stored.key for stored in each_storage.list("jobs/")] == []
    with pytest.raises(ObjectExistsError):
        each_storage.create(cost_key(JOB_ID), left.to_json().encode())
    assert KeptCost.from_json(each_storage.get(cost_key(JOB_ID))) == final
