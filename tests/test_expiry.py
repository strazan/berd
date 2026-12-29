import os
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path

import modal
import pytest
from modal.exception import ConflictError

from berd.backends import expiry
from berd.backends.expiry import expire
from berd.backends.job_process import CANCEL
from berd.backends.modal_app import EXPIRY, SWEEP
from berd.backends.modal_expiry import (
    EXPIRY_STARTED,
    expire_storages,
    start_expiry_if_due,
    storages_named,
)
from berd.backends.modal_schedule import sweep_then_expiry
from berd.backends.modal_sweep import register_named
from berd.core.local_storage import LocalFolderStorage
from berd.core.modal_storage import ModalVolumeStorage
from berd.core.storage import ObjectNotFoundError, StoredObject

KEEP = timedelta(days=30)
DAY = 24 * 60 * 60
EXPIRY_SECONDS = 60
JOB = [
    "job.json",
    "open",
    "modal-call",
    "estimate.json",
    "frames/frame_0001.png",
    "frames/frame_0002.png",
    "devices/frames_0001_0008.716076e5.json",
    "incoming/5f2c/render.mp4",
    "video/render.mp4",
    "claim",
    "closed",
]


class RecordsDeletes(LocalFolderStorage):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.deleted: list[str] = []
        self.gone_already: set[str] = set()

    def delete(self, key: str) -> None:
        self.deleted.append(key)
        if key in self.gone_already:
            raise ObjectNotFoundError(f"No object at {key!r}")
        super().delete(key)


class KeepsNoTimes(LocalFolderStorage):
    def list(self, prefix: str = "") -> list[StoredObject]:
        return [StoredObject(found.key, found.size) for found in super().list(prefix)]


class CannotBeListed(LocalFolderStorage):
    def list(self, prefix: str = "") -> list[StoredObject]:
        raise OSError("The Volume cannot be read")


@pytest.fixture
def storage(tmp_path: Path) -> RecordsDeletes:
    return RecordsDeletes(tmp_path / "storage")


def write_job(
    storage: LocalFolderStorage, job_id: str, days_ago: float, names: list[str] = JOB
) -> None:
    written = time.time() - days_ago * DAY
    for name in names:
        storage.put(f"jobs/{job_id}/{name}", b"data")
        os.utime(storage.root / "jobs" / job_id / name, (written, written))


def keys(storage: LocalFolderStorage) -> list[str]:
    return [stored.key for stored in storage.list()]


def test_job_that_nothing_was_written_for_in_the_days_it_is_kept_is_removed_whole(
    storage: RecordsDeletes,
) -> None:
    write_job(storage, "old", days_ago=31)
    write_job(storage, "recent", days_ago=29)
    storage.put("snapshots/launch/manifest.json", b"{}")
    os.utime(storage.root / "snapshots/launch/manifest.json", (0, 0))
    storage.put("costs/old.json", b"{}")
    os.utime(storage.root / "costs/old.json", (0, 0))

    assert expire(storage, KEEP) == ["old"]

    assert keys(storage) == [
        "costs/old.json",
        *sorted(f"jobs/recent/{name}" for name in JOB),
        "snapshots/launch/manifest.json",
    ]


def test_folder_of_a_job_is_removed_whole_once_the_job_is_unknown_and_before_its_other_objects(
    storage: RecordsDeletes, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_job(storage, "old", days_ago=31)
    write_job(storage, "recent", days_ago=29)
    removed = []
    monkeypatch.setattr(
        expiry,
        "remove_folder",
        lambda storage, folder: removed.append((folder, list(storage.deleted))),
    )

    assert expire(storage, KEEP) == ["old"]

    assert removed == [("jobs/old", ["jobs/old/job.json"])]
    assert len(storage.deleted) == len(JOB)


def refuses_the_folder_of(
    *jobs: str,
) -> Callable[[LocalFolderStorage, str], None]:
    def remove_folder(storage: LocalFolderStorage, folder: str) -> None:
        if folder in [f"jobs/{job_id}" for job_id in jobs]:
            raise ConflictError(f"Modal refused to remove {folder}")

    return remove_folder


def test_job_whose_folder_cannot_be_removed_keeps_its_other_objects_for_the_next_expiry(
    storage: RecordsDeletes, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_job(storage, "old", days_ago=31)
    monkeypatch.setattr(expiry, "remove_folder", refuses_the_folder_of("old"))

    assert expire(storage, KEEP) == []

    assert storage.deleted == ["jobs/old/job.json"]
    assert keys(storage) == sorted(f"jobs/old/{name}" for name in JOB[1:])
    monkeypatch.setattr(expiry, "remove_folder", refuses_the_folder_of())
    assert expire(storage, KEEP) == ["old"]
    assert keys(storage) == []


def test_job_whose_folder_cannot_be_removed_does_not_keep_the_jobs_beside_it_from_expiring(
    storage: RecordsDeletes, monkeypatch: pytest.MonkeyPatch
) -> None:
    for job_id in ("before", "refused", "then"):
        write_job(storage, job_id, days_ago=31)
    monkeypatch.setattr(expiry, "remove_folder", refuses_the_folder_of("refused"))
    told = []

    expired = expire(
        storage, KEEP, tell=lambda job_id, what: told.append((job_id, what))
    )

    assert expired == ["before", "then"]
    assert keys(storage) == sorted(f"jobs/refused/{name}" for name in JOB[1:])
    assert told == [
        (
            "refused",
            "The job is past the days it is kept and could not be removed. The next "
            "expiry tries again: ConflictError('Modal refused to remove jobs/refused')",
        )
    ]


def test_job_with_an_object_that_cannot_be_deleted_does_not_keep_the_jobs_beside_it_from_expiring(
    storage: RecordsDeletes, monkeypatch: pytest.MonkeyPatch
) -> None:
    for job_id in ("before", "refused", "then"):
        write_job(storage, job_id, days_ago=31)
    delete = storage.delete

    def refuses_a_frame(key: str) -> None:
        if key == "jobs/refused/frames/frame_0001.png":
            raise OSError("Modal did not answer")
        delete(key)

    monkeypatch.setattr(storage, "delete", refuses_a_frame)

    assert expire(storage, KEEP) == ["before", "then"]

    assert {key.split("/")[1] for key in keys(storage)} == {"refused"}
    assert "jobs/refused/job.json" not in keys(storage)


def test_job_that_could_not_be_removed_is_said_in_the_log_of_the_expiry_on_modal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    storage = RecordsDeletes(tmp_path / "storage")
    write_job(storage, "old", days_ago=31)
    monkeypatch.setattr(expiry, "remove_folder", refuses_the_folder_of("old"))

    assert expire_storages({storage: 30}) == {str(storage): []}

    (line,) = capsys.readouterr().out.splitlines()
    assert line.endswith(
        " berd job old: The job is past the days it is kept and could not be removed. "
        "The next expiry tries again: ConflictError('Modal refused to remove jobs/old')"
    )


def test_job_goes_unknown_first_so_that_it_never_reads_as_one_that_renders(
    storage: RecordsDeletes,
) -> None:
    write_job(storage, "old", days_ago=31)

    expire(storage, KEEP)

    assert storage.deleted[0] == "jobs/old/job.json"
    assert sorted(storage.deleted) == sorted(f"jobs/old/{name}" for name in JOB)


def test_job_that_wrote_a_frame_lately_stays_whatever_the_age_of_its_other_objects(
    storage: RecordsDeletes,
) -> None:
    write_job(storage, "long", days_ago=45)
    write_job(storage, "long", days_ago=1, names=["frames/frame_0003.png"])

    assert expire(storage, KEEP) == []

    assert storage.deleted == []


def test_what_an_expiry_that_stopped_midway_left_is_removed_by_the_next(
    storage: RecordsDeletes,
) -> None:
    write_job(storage, "old", days_ago=31, names=JOB[4:])

    assert expire(storage, KEEP) == ["old"]

    assert keys(storage) == []


def test_object_that_another_expiry_removed_first_does_not_stop_this_one(
    storage: RecordsDeletes,
) -> None:
    write_job(storage, "old", days_ago=31)
    storage.gone_already = {"jobs/old/job.json", "jobs/old/open", "jobs/old/claim"}

    assert expire(storage, KEEP) == ["old"]

    assert keys(storage) == ["jobs/old/claim", "jobs/old/job.json", "jobs/old/open"]


def test_age_is_counted_from_the_time_given(storage: RecordsDeletes) -> None:
    write_job(storage, "today", days_ago=0)
    in_a_month = datetime.now(UTC) + timedelta(days=30, minutes=1)

    assert expire(storage, KEEP, datetime.now(UTC) + timedelta(days=29)) == []
    assert expire(storage, KEEP, in_a_month) == ["today"]


def test_storage_that_keeps_no_times_loses_no_job(tmp_path: Path) -> None:
    storage = KeepsNoTimes(tmp_path / "storage")
    write_job(storage, "old", days_ago=400)

    assert expire(storage, KEEP) == []

    assert len(keys(storage)) == len(JOB)


def test_each_registered_storage_is_expired_after_its_own_days(tmp_path: Path) -> None:
    a_week, a_month = (RecordsDeletes(tmp_path / name) for name in ("week", "month"))
    for storage in (a_week, a_month):
        write_job(storage, "ten-days-old", days_ago=10)
        write_job(storage, "new", days_ago=1)

    expired = expire_storages({a_week: 7, a_month: 30})

    assert expired == {str(a_week): ["ten-days-old"], str(a_month): []}
    assert keys(a_week) == sorted(f"jobs/new/{name}" for name in JOB)
    assert len(keys(a_month)) == 2 * len(JOB)


def test_storage_that_cannot_be_read_does_not_keep_the_others_from_expiring(
    tmp_path: Path,
) -> None:
    broken = CannotBeListed(tmp_path / "broken")
    storage = RecordsDeletes(tmp_path / "storage")
    write_job(storage, "old", days_ago=31)

    expired = expire_storages({broken: 30, storage: 30})

    assert expired == {str(storage): ["old"]}


NOON = datetime(2026, 11, 27, 12, tzinfo=UTC)


def test_expiry_is_started_when_none_was_and_then_once_a_day() -> None:
    storages: dict = {}
    started = []

    def start_at(now: datetime) -> bool:
        return start_expiry_if_due(storages, lambda: started.append(now), now)

    assert start_at(NOON)
    assert not start_at(NOON + timedelta(minutes=5))
    assert not start_at(NOON + timedelta(hours=23, minutes=55))
    assert start_at(NOON + timedelta(days=1))
    assert not start_at(NOON + timedelta(days=1, minutes=5))

    assert started == [NOON, NOON + timedelta(days=1)]
    assert storages == {EXPIRY_STARTED: NOON + timedelta(days=1)}


def test_expiry_that_was_missed_for_days_is_started_once_at_the_next_look() -> None:
    storages = {EXPIRY_STARTED: NOON}
    started = []
    back = NOON + timedelta(days=3, hours=7)

    for minutes in (0, 5, 10):
        now = back + timedelta(minutes=minutes)
        start_expiry_if_due(storages, partial(started.append, now), now)

    assert started == [back]


def test_expiry_that_could_not_be_started_is_tried_again_at_the_next_look() -> None:
    storages: dict = {}

    def modal_refuses() -> None:
        raise OSError("Modal did not start the call")

    with pytest.raises(OSError, match="did not start the call"):
        start_expiry_if_due(storages, modal_refuses, NOON)

    assert storages == {}
    assert start_expiry_if_due(storages, lambda: None, NOON + timedelta(minutes=5))


def test_time_of_the_last_expiry_in_the_register_is_not_taken_for_a_storage(
    tmp_path: Path,
) -> None:
    storage = RecordsDeletes(tmp_path / "storage")
    write_job(storage, "old", days_ago=31)
    storages = {storage: 30}
    start_expiry_if_due(storages, lambda: None, NOON)

    assert expire_storages(storages) == {str(storage): ["old"]}
    assert list(storages) == [storage, EXPIRY_STARTED]


def test_sweep_that_fails_does_not_keep_the_expiry_from_being_started() -> None:
    done = []

    def sweep() -> None:
        done.append("sweep")
        raise OSError("The register cannot be read")

    with pytest.raises(OSError, match="The register cannot be read"):
        sweep_then_expiry(sweep, lambda: done.append("expiry"))

    assert done == ["sweep", "expiry"]


def test_expiry_that_cannot_be_started_comes_after_the_sweep_has_run() -> None:
    done = []

    def start_expiry() -> None:
        raise OSError("The register of the storages cannot be read")

    with pytest.raises(OSError, match="register of the storages"):
        sweep_then_expiry(lambda: done.append("sweep"), start_expiry)

    assert done == ["sweep"]


def test_scheduled_run_gives_back_what_the_sweep_did() -> None:
    swept = {"ended": ["job-a"]}

    assert sweep_then_expiry(lambda: swept, lambda: True) is swept


@pytest.mark.modal
def test_sweep_on_modal_starts_the_expiry_once_and_not_again_at_the_next_sweep(
    deployed_app: str, modal_volume_storage: ModalVolumeStorage
) -> None:
    storage = modal_volume_storage
    storage.put("jobs/old/job.json", b"{}")
    storage.put("jobs/old/frames/frame_0001.png", b"a frame")
    jobs, storages = f"{deployed_app}-jobs", f"{deployed_app}-storages"
    sweep = modal.Function.from_name(deployed_app, SWEEP)
    try:
        storages_named(storages)[storage] = 0

        sweep.remote(jobs, storages)
        first = storages_named(storages).get(EXPIRY_STARTED)
        deadline = time.monotonic() + EXPIRY_SECONDS
        while storage.list("jobs/"):
            assert time.monotonic() < deadline, "The expiry removed nothing"
            time.sleep(1)
        storage.put("jobs/older/job.json", b"{}")
        sweep.remote(jobs, storages)
        time.sleep(EXPIRY_SECONDS / 4)

        assert storages_named(storages).get(EXPIRY_STARTED) == first
    finally:
        for register in (jobs, storages):
            modal.Dict.objects.delete(register, allow_missing=True)
    assert abs(datetime.now(UTC) - first) < timedelta(minutes=5)
    assert [stored.key for stored in storage.list()] == ["jobs/older/job.json"]


@pytest.mark.modal
def test_job_on_modal_with_links_in_its_folder_expires_whole_and_keeps_neither_the_sweep_nor_the_expiry_from_the_job_beside_it(
    deployed_app: str,
    modal_volume_storage: ModalVolumeStorage,
    leave_links: Callable[[str, ModalVolumeStorage, str, dict[str, str]], None],
    links_in: Callable[[ModalVolumeStorage, str], list[str]],
) -> None:
    storage = modal_volume_storage
    for job_id in ("a", "b"):
        for name in ("job.json", "open", "frames/frame_0001.png"):
            storage.put(f"jobs/{job_id}/{name}", b"data")
        storage.create(f"jobs/{job_id}/claim", CANCEL)
    snapshot = {
        "snapshots/launch/manifest.json": b"{}",
        "snapshots/launch/scene.blend": b"a scene",
    }
    for key, data in snapshot.items():
        storage.put(key, data)
    leave_links(
        deployed_app,
        storage,
        "a",
        {
            ".staging": "../../snapshots/launch",
            "cancelled": "../../snapshots/launch/manifest.json",
            "frames/frame_0002.png": "../../../snapshots/launch/scene.blend",
            "frames/of-another-job": f"/mnt/modal-volume-{storage.volume}/jobs/b",
        },
    )
    assert links_in(storage, "jobs") == [
        "jobs/a/.staging",
        "jobs/a/cancelled",
        "jobs/a/frames/frame_0002.png",
        "jobs/a/frames/of-another-job",
    ]
    jobs, of_the_sweep, storages = (
        f"{deployed_app}-{register}" for register in ("jobs", "storages", "expired")
    )
    try:
        for job_id in ("a", "b"):
            register_named(jobs)[job_id] = storage
        storages_named(storages)[storage] = 0

        swept = modal.Function.from_name(deployed_app, SWEEP).remote(jobs, of_the_sweep)
        expired = modal.Function.from_name(deployed_app, EXPIRY).remote(storages)
    finally:
        for register in (jobs, of_the_sweep, storages):
            modal.Dict.objects.delete(register, allow_missing=True)

    assert swept == {"left": ["a"], "forgotten": [], "stopped": ["b"], "ended": []}
    assert expired == {str(storage): ["a", "b"]}
    assert list(modal.Volume.from_name(storage.volume).listdir("/jobs")) == []
    assert {stored.key: storage.get(stored.key) for stored in storage.list()} == (
        snapshot
    )
    for job_id in ("a", "b"):
        storage.create(f"jobs/{job_id}/claim", CANCEL)


@pytest.mark.modal
def test_expiry_on_modal_removes_the_jobs_of_a_registered_volume_and_keeps_its_snapshots(
    deployed_app: str,
    modal_volume_storage: ModalVolumeStorage,
    leave_aside: Callable[[ModalVolumeStorage, str], str],
    left_aside: Callable[[ModalVolumeStorage, str], list[str]],
) -> None:
    storage = modal_volume_storage
    for name in JOB[:6]:
        storage.put(f"jobs/old/{name}", b"data")
    leave_aside(storage, "jobs/old")
    storage.create("jobs/old/claim", b"result")
    storage.put("snapshots/launch/manifest.json", b"{}")
    register = f"{deployed_app}-storages"
    try:
        storages_named(register)[storage] = 0

        expired = modal.Function.from_name(deployed_app, EXPIRY).remote(register)
    finally:
        modal.Dict.objects.delete(register, allow_missing=True)

    assert expired == {str(storage): ["old"]}
    assert [stored.key for stored in storage.list()] == [
        "snapshots/launch/manifest.json"
    ]
    assert left_aside(storage, "jobs/old") == []
    storage.create("jobs/old/claim", b"cancel")
