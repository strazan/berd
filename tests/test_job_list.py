import json
import os
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from berd import job_list, operations
from berd.cli import main
from berd.core.job import (
    RUNNING,
    Estimate,
    JobSpec,
    cancel_key,
    error_key,
    estimate_key,
    frame_key,
    spec_key,
    video_key,
)
from berd.core.local_storage import LocalFolderStorage
from berd.core.storage import ObjectNotFoundError, Storage, StoredObject
from berd.core.storage_setting import STORAGE_VARIABLE

SPEC = JobSpec(
    snapshot_id="3f9a1c0b77e2",
    blender_version="5.2.5",
    frame_start=3,
    frame_end=8,
    frame_rate=24,
)
ON_MODAL = replace(SPEC, max_workers=4, max_cost=2.5, gpu="L40S")
SUBMITTED = datetime(2026, 12, 29, 12, 0, tzinfo=UTC)
FIRST, SECOND, THIRD = "0a0000000001", "0b0000000002", "0c0000000003"
BETWEEN_SUBMITS_SECONDS = 1.2

Berd = Callable[..., tuple[int, str, str]]


def store_job(
    storage: Storage,
    job_id: str,
    spec: JobSpec = SPEC,
    frames: tuple[int, ...] = (),
) -> None:
    storage.put(spec_key(job_id), spec.to_json().encode())
    for frame in frames:
        storage.put(frame_key(job_id, frame), b"a frame")


def submitted(storage: LocalFolderStorage, job_id: str, at: datetime) -> None:
    os.utime(storage.root / spec_key(job_id), (at.timestamp(), at.timestamp()))


def ids(listed: dict) -> list[str]:
    return [job["job_id"] for job in listed["jobs"]]


class CountsReads(LocalFolderStorage):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.listed: list[str] = []
        self.read: list[str] = []

    def list(self, prefix: str = "") -> list[StoredObject]:
        self.listed.append(prefix)
        return super().list(prefix)

    def get(self, key: str) -> bytes:
        self.read.append(key)
        return super().get(key)


class LosesAJob(LocalFolderStorage):
    def __init__(self, root: Path, lost: str) -> None:
        super().__init__(root)
        self.lost = lost

    def get(self, key: str) -> bytes:
        if key == spec_key(self.lost):
            raise ObjectNotFoundError(f"No object at {key!r}")
        return super().get(key)


class KeepsNoTimes(LocalFolderStorage):
    def list(self, prefix: str = "") -> list[StoredObject]:
        return [
            StoredObject(stored.key, stored.size) for stored in super().list(prefix)
        ]


@pytest.fixture
def storage(tmp_path: Path) -> LocalFolderStorage:
    return LocalFolderStorage(tmp_path / "storage")


@pytest.fixture
def berd(capsys: pytest.CaptureFixture[str]) -> Berd:
    def run(*arguments: object) -> tuple[int, str, str]:
        exit_status = main([str(argument) for argument in arguments])
        captured = capsys.readouterr()
        return exit_status, captured.out, captured.err

    return run


def test_jobs_of_a_storage_are_listed_with_the_one_submitted_last_first(
    each_storage: Storage,
) -> None:
    before = datetime.now(UTC)
    store_job(each_storage, SECOND, frames=(3, 4))
    time.sleep(BETWEEN_SUBMITS_SECONDS)
    store_job(each_storage, FIRST, ON_MODAL)
    each_storage.put(error_key(FIRST), b"The job reached its cost limit")

    listed = job_list.jobs(each_storage)

    newer, older = listed["jobs"]
    assert (listed["more"], listed["unreadable"]) == (False, [])
    assert newer | {"submitted_at": None, "seconds_running": None} == {
        "job_id": FIRST,
        "state": "failed",
        "submitted_at": None,
        "seconds_running": None,
        "frames_done": 0,
        "frames_total": 6,
        "gpu": "L40S",
        "max_cost": 2.5,
        "estimated_cost": None,
        "counted_cost": None,
        "counted_final": None,
    }
    assert older | {"submitted_at": None, "seconds_running": None} == {
        "job_id": SECOND,
        "state": "rendering",
        "submitted_at": None,
        "seconds_running": None,
        "frames_done": 2,
        "frames_total": 6,
        "gpu": None,
        "max_cost": None,
        "estimated_cost": None,
        "counted_cost": None,
        "counted_final": None,
    }
    at = [datetime.fromisoformat(job["submitted_at"]) for job in (older, newer)]
    assert before - timedelta(seconds=2) <= at[0] < at[1]
    assert json.loads(json.dumps(listed)) == listed


def test_job_tells_when_it_was_submitted_and_how_long_it_has_run(
    storage: LocalFolderStorage,
) -> None:
    store_job(storage, FIRST)
    submitted(storage, FIRST, SUBMITTED)

    listed = job_list.jobs(storage, now=SUBMITTED + timedelta(seconds=95))

    [job] = listed["jobs"]
    assert job["submitted_at"] == "2026-12-29T12:00:00+00:00"
    assert job["seconds_running"] == 95


def test_job_tells_the_cost_its_estimate_says(storage: LocalFolderStorage) -> None:
    store_job(storage, FIRST, ON_MODAL)
    estimate = Estimate(seconds=100, cost=0.2113, frames=3, seconds_per_frame=2.7)
    storage.put(estimate_key(FIRST), estimate.to_json().encode())
    store_job(storage, SECOND, ON_MODAL)
    storage.put(estimate_key(SECOND), b"no estimate")

    listed = job_list.jobs(storage)

    costs = {job["job_id"]: job["estimated_cost"] for job in listed["jobs"]}
    assert costs == {FIRST: 0.2113, SECOND: None}


def test_no_more_jobs_are_listed_than_the_limit_and_the_list_says_there_are_more(
    storage: LocalFolderStorage,
) -> None:
    for minutes, job_id in enumerate((FIRST, SECOND, THIRD)):
        store_job(storage, job_id)
        submitted(storage, job_id, SUBMITTED + timedelta(minutes=minutes))

    two = job_list.jobs(storage, limit=2)
    three = job_list.jobs(storage, limit=3)

    assert (ids(two), two["more"]) == ([THIRD, SECOND], True)
    assert (ids(three), three["more"]) == ([THIRD, SECOND, FIRST], False)


def test_only_the_jobs_that_are_listed_are_read_after_one_listing(
    tmp_path: Path,
) -> None:
    storage = CountsReads(tmp_path / "storage")
    for minutes, job_id in enumerate((FIRST, SECOND, THIRD)):
        store_job(storage, job_id, frames=(3, 4, 5))
        submitted(storage, job_id, SUBMITTED + timedelta(minutes=minutes))

    listed = job_list.jobs(storage, limit=1)

    assert ids(listed) == [THIRD]
    assert storage.listed == ["jobs/"]
    assert storage.read == [spec_key(THIRD)]


@pytest.mark.parametrize(
    "ends_with",
    [None, "frames", video_key, error_key, cancel_key],
    ids=["rendering", "stitching", "done", "failed", "cancelled"],
)
def test_running_leaves_out_the_jobs_whose_status_says_that_they_ended(
    storage: LocalFolderStorage, ends_with: Callable[[str], str] | str | None
) -> None:
    frames = tuple(SPEC.frames) if ends_with == "frames" else (3,)
    store_job(storage, FIRST, frames=frames)
    if callable(ends_with):
        storage.put(ends_with(FIRST), b"")
    runs = operations.status(storage, FIRST)["state"] in RUNNING

    listed = job_list.jobs(storage, running=True)

    assert ids(listed) == ([FIRST] if runs else [])
    assert ids(job_list.jobs(storage)) == [FIRST]


def test_running_counts_the_limit_among_the_jobs_that_run(
    storage: LocalFolderStorage,
) -> None:
    for minutes, job_id in enumerate((FIRST, SECOND, THIRD)):
        store_job(storage, job_id)
        submitted(storage, job_id, SUBMITTED + timedelta(minutes=minutes))
    storage.put(cancel_key(THIRD), b"")

    listed = job_list.jobs(storage, limit=1, running=True)

    assert (ids(listed), listed["more"]) == ([SECOND], True)


def test_folder_without_a_job_json_or_with_a_name_that_is_no_job_id_is_no_job(
    storage: LocalFolderStorage,
) -> None:
    store_job(storage, FIRST)
    storage.put(frame_key(SECOND, 3), b"a frame of a job that is half removed")
    storage.put("jobs/Not-A-Job/job.json", SPEC.to_json().encode())
    storage.put("jobs/notes.txt", b"not a job")

    listed = job_list.jobs(storage)

    assert (ids(listed), listed["more"], listed["unreadable"]) == ([FIRST], False, [])


def test_job_whose_job_json_cannot_be_read_is_named_with_the_reason(
    storage: LocalFolderStorage,
) -> None:
    store_job(storage, FIRST)
    storage.put(spec_key(SECOND), b"{}")

    listed = job_list.jobs(storage)

    assert ids(listed) == [FIRST]
    [unreadable] = listed["unreadable"]
    assert unreadable["job_id"] == SECOND
    assert unreadable["why"].startswith("job.json does not match the job spec")


def test_job_that_is_removed_after_the_listing_is_left_out(tmp_path: Path) -> None:
    storage = LosesAJob(tmp_path / "storage", lost=SECOND)
    store_job(storage, FIRST)
    store_job(storage, SECOND)

    listed = job_list.jobs(storage)

    assert (ids(listed), listed["unreadable"]) == ([FIRST], [])


def test_storage_that_keeps_no_times_lists_its_jobs_without_times(
    tmp_path: Path,
) -> None:
    storage = KeepsNoTimes(tmp_path / "storage")
    store_job(storage, FIRST, frames=(3,))
    store_job(storage, SECOND)

    listed = job_list.jobs(storage)

    assert ids(listed) == [SECOND, FIRST]
    assert [job["submitted_at"] for job in listed["jobs"]] == [None, None]
    assert [job["seconds_running"] for job in listed["jobs"]] == [None, None]
    assert [job["frames_done"] for job in listed["jobs"]] == [0, 1]


def test_storage_with_no_job_lists_none(tmp_path: Path) -> None:
    storage = LocalFolderStorage(tmp_path / "never made")

    assert job_list.jobs(storage) == {
        "storage": str(tmp_path / "never made"),
        "jobs": [],
        "more": False,
        "unreadable": [],
    }


def test_berd_jobs_prints_the_jobs_of_the_storage_of_the_variable(
    storage: LocalFolderStorage, berd: Berd, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(STORAGE_VARIABLE, str(storage.root))
    for minutes, job_id in enumerate((FIRST, SECOND)):
        store_job(storage, job_id)
        submitted(storage, job_id, SUBMITTED + timedelta(minutes=minutes))
    storage.put(video_key(SECOND), b"the video")

    everything = berd("jobs")
    one = berd("jobs", "--limit", 1)
    running = berd("jobs", "--running")

    assert [(status, error) for status, _, error in (everything, one, running)] == [
        (0, "")
    ] * 3
    assert json.loads(everything[1])["storage"] == str(storage.root)
    assert ids(json.loads(everything[1])) == [SECOND, FIRST]
    assert (ids(json.loads(one[1])), json.loads(one[1])["more"]) == ([SECOND], True)
    assert ids(json.loads(running[1])) == [FIRST]


def test_berd_jobs_lists_the_storage_the_option_names(
    storage: LocalFolderStorage, berd: Berd, tmp_path: Path
) -> None:
    store_job(storage, FIRST)

    exit_status, out, error = berd("jobs", "--storage", storage.root)
    _, elsewhere, _ = berd("jobs", "--storage", tmp_path / "elsewhere")

    assert (exit_status, error) == (0, "")
    assert ids(json.loads(out)) == [FIRST]
    assert ids(json.loads(elsewhere)) == []


@pytest.mark.parametrize("limit", ["0", "-1", "many", "1.5"])
def test_berd_jobs_refuses_a_limit_that_is_no_number_of_jobs(
    capsys: pytest.CaptureFixture[str], limit: str
) -> None:
    with pytest.raises(SystemExit) as exit_:
        main(["jobs", "--limit", limit])

    assert exit_.value.code == 2
    assert f"'{limit}' is not a number of jobs" in capsys.readouterr().err
