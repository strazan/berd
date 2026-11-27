import os
import time
from pathlib import Path

import pytest

from blendercloud.backends.base import job_status
from blendercloud.backends.job_process import (
    CANCEL,
    JobCancelledError,
    cancel_job,
    claim,
    claim_key,
    closed_key,
    new_staged_video_key,
    open_job,
    run_job,
    stitch_staged,
)
from blendercloud.core.job import (
    JobError,
    JobSpec,
    JobState,
    JobStatus,
    cancel_key,
    video_key,
)
from blendercloud.core.local_storage import LocalFolderStorage

NO_FFMPEG = "ffmpeg-must-not-start"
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


def test_cancel_of_a_cancelled_job_writes_nothing_so_the_time_it_ran_stays(
    storage: RecordsWrites, tmp_path: Path
) -> None:
    job_id = open_job(storage, SPEC)
    cancel_job(storage, job_id)
    a_minute_ago = time.time() - 60
    for stored in storage.list():
        os.utime(tmp_path / "storage" / stored.key, (a_minute_ago, a_minute_ago))
    storage.written.clear()

    cancel_job(storage, job_id)

    assert storage.written == []
    assert job_status(storage, job_id).seconds_running == 0


def test_job_process_that_sees_a_cancel_that_is_marked_only_closes_the_job(
    storage: RecordsWrites,
) -> None:
    job_id = open_job(storage, SPEC)
    cancel_job(storage, job_id)
    storage.written.clear()

    run_job(storage, job_id, sees_the_cancel)

    assert storage.written == [closed_key(job_id)]


def test_stitch_a_backend_starts_for_a_cancelled_job_is_refused_and_writes_nothing(
    storage: RecordsWrites,
) -> None:
    job_id = open_job(storage, SPEC)
    cancel_job(storage, job_id)
    before = [stored.key for stored in storage.list()]

    with pytest.raises(JobError, match=f"^Job {job_id} is cancelled"):
        stitch_staged(storage, job_id, NO_FFMPEG, new_staged_video_key(job_id))

    assert [stored.key for stored in storage.list()] == before
    assert job_status(storage, job_id) == JobStatus(JobState.CANCELLED, 0, 2)


def test_cancel_of_a_job_that_has_its_video_claims_and_marks_nothing(
    storage: RecordsWrites,
) -> None:
    job_id = open_job(storage, SPEC)
    storage.put(video_key(job_id), b"stitched by hand")
    before = [stored.key for stored in storage.list()]

    cancel_job(storage, job_id)

    assert [stored.key for stored in storage.list()] == before
    assert claim_key(job_id) not in before
    assert job_status(storage, job_id) == JobStatus(JobState.DONE, 2, 2)


def test_cancel_that_stopped_after_its_claim_is_finished_also_when_a_video_came_since(
    storage: RecordsWrites,
) -> None:
    job_id = open_job(storage, SPEC)
    assert claim(storage, job_id, CANCEL)
    storage.put(video_key(job_id), b"stitched by hand")
    assert job_status(storage, job_id) == JobStatus(JobState.DONE, 2, 2)

    cancel_job(storage, job_id)

    assert job_status(storage, job_id) == JobStatus(JobState.CANCELLED, 0, 2)
