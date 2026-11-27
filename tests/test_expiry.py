import os
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path

import modal
import pytest

from blendercloud.backends import expiry
from blendercloud.backends.expiry import expire
from blendercloud.backends.modal_app import EXPIRY, SWEEP
from blendercloud.backends.modal_expiry import (
    EXPIRY_STARTED,
    expire_storages,
    start_expiry_if_due,
    storages_named,
)
from blendercloud.backends.modal_schedule import sweep_then_expiry
from blendercloud.core.local_storage import LocalFolderStorage
from blendercloud.core.modal_storage import ModalVolumeStorage
from blendercloud.core.storage import ObjectNotFoundError, StoredObject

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

    assert expire(storage, KEEP) == ["old"]

    assert keys(storage) == [
        *sorted(f"jobs/recent/{name}" for name in JOB),
        "snapshots/launch/manifest.json",
    ]


def test_what_workers_left_aside_is_removed_from_a_job_before_its_objects_are(
    storage: RecordsDeletes, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_job(storage, "old", days_ago=31)
    write_job(storage, "recent", days_ago=29)
    removed = []
    monkeypatch.setattr(
        expiry,
        "remove_staged",
        lambda storage, folder: removed.append((folder, list(storage.deleted))),
    )

    assert expire(storage, KEEP) == ["old"]

    assert removed == [("jobs/old", [])]
    assert len(storage.deleted) == len(JOB)


def test_job_whose_leftovers_cannot_be_removed_keeps_its_objects_for_the_next_expiry(
    storage: RecordsDeletes, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_job(storage, "old", days_ago=31)

    def refuses(storage: RecordsDeletes, folder: str) -> None:
        raise OSError("Modal did not answer")

    monkeypatch.setattr(expiry, "remove_staged", refuses)

    with pytest.raises(OSError, match="Modal did not answer"):
        expire(storage, KEEP)

    assert storage.deleted == []
    assert keys(storage) == sorted(f"jobs/old/{name}" for name in JOB)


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
    storage.gone_already = {"jobs/old/open", "jobs/old/claim"}

    assert expire(storage, KEEP) == ["old"]

    assert keys(storage) == ["jobs/old/claim", "jobs/old/open"]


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
