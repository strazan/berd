from pathlib import Path

import pytest

from blendercloud.backends.base import job_status
from blendercloud.backends.job_process import (
    CANCEL,
    JobCancelledError,
    claim,
    closed_key,
    open_job,
    run_job,
)
from blendercloud.core.job import JobSpec, JobState, JobStatus, cancel_key
from blendercloud.core.local_storage import LocalFolderStorage

SPEC = JobSpec(
    snapshot_id="launch-20261126",
    blender_version="5.2.5",
    frame_start=1,
    frame_end=2,
    frame_rate=24,
)


class RecordsWrites(LocalFolderStorage):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.written: list[str] = []

    def put(self, key: str, data: bytes) -> None:
        self.written.append(key)
        super().put(key, data)


def runs_out_of_disk_space() -> str:
    raise OSError("No space left on device")


def sees_the_cancel() -> str:
    raise JobCancelledError


@pytest.fixture
def storage(tmp_path: Path) -> RecordsWrites:
    return RecordsWrites(tmp_path / "storage")


def test_job_whose_work_stops_with_an_unexpected_error_fails_with_the_error_and_its_type(
    storage: RecordsWrites,
) -> None:
    job_id = open_job(storage, SPEC)

    run_job(storage, job_id, runs_out_of_disk_space)

    assert job_status(storage, job_id) == JobStatus(
        JobState.FAILED, 0, 2, "OSError('No space left on device')"
    )
    assert storage.written[-1] == closed_key(job_id)


def test_job_process_marks_a_cancel_it_sees_before_it_closes_the_job(
    storage: RecordsWrites,
) -> None:
    job_id = open_job(storage, SPEC)
    assert claim(storage, job_id, CANCEL)
    storage.written.clear()

    run_job(storage, job_id, sees_the_cancel)

    assert storage.written == [cancel_key(job_id), closed_key(job_id)]
