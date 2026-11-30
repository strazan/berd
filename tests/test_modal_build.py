from pathlib import Path

import pytest

from berd.backends.job_process import JobFailedError, open_job
from berd.backends.modal_build import JOB_VARIABLE, build_key, keep_build, other_build
from berd.core.job import JobSpec
from berd.core.local_storage import LocalFolderStorage

SPEC = JobSpec(
    snapshot_id="launch-20261130",
    blender_version="5.2.5",
    frame_start=1,
    frame_end=8,
    frame_rate=24,
)
THIS_BUILD = "0123456789abcdef"
BUILD_BEFORE = "fedcba9876543210"


@pytest.fixture
def storage(tmp_path: Path) -> LocalFolderStorage:
    return LocalFolderStorage(tmp_path / "storage")


def test_build_a_job_is_submitted_to_is_kept_in_the_folder_of_the_job(
    storage: LocalFolderStorage,
) -> None:
    job_id = open_job(storage, SPEC)

    keep_build(storage, job_id, THIS_BUILD)

    assert build_key(job_id) == f"jobs/{job_id}/build"
    assert storage.get(build_key(job_id)) == b"0123456789abcdef"


def test_build_the_job_names_may_work_on_it(storage: LocalFolderStorage) -> None:
    job_id = open_job(storage, SPEC)
    keep_build(storage, job_id, THIS_BUILD)

    assert other_build("the job process", storage, job_id, THIS_BUILD) is None


@pytest.mark.parametrize("what", ["the job process", "this worker"])
def test_another_build_than_the_job_names_is_told_why_it_may_not_work_on_it(
    storage: LocalFolderStorage, what: str
) -> None:
    job_id = open_job(storage, SPEC)
    keep_build(storage, job_id, THIS_BUILD)

    refusal = other_build(what, storage, job_id, BUILD_BEFORE)

    assert isinstance(refusal, JobFailedError)
    assert str(refusal) == (
        f"Modal started {what} on another build of the app than the one the job "
        "was submitted to: on the build from source fedcba9876543210, where the "
        "job names 0123456789abcdef. That can happen in the seconds after a "
        "deploy. Nothing was rendered there. Submit the snapshot again."
    )


def test_job_that_names_no_build_is_one_for_any(storage: LocalFolderStorage) -> None:
    job_id = open_job(storage, SPEC)

    assert other_build("the job process", storage, job_id, BUILD_BEFORE) is None


def test_job_is_named_to_its_job_process_in_a_variable_of_berd() -> None:
    assert JOB_VARIABLE == "BERD_JOB"
