from pathlib import Path

import pytest

from blendercloud.backends.job_process import cancel_job, closed_key, open_job
from blendercloud.backends.modal_jobs import jobs_not_ended, not_ended_on
from blendercloud.core.job import JobSpec
from blendercloud.core.local_storage import LocalFolderStorage
from blendercloud.core.storage import Storage

SPEC = JobSpec(
    snapshot_id="launch-20261127",
    blender_version="5.2.5",
    frame_start=1,
    frame_end=4,
    frame_rate=24,
)


@pytest.fixture
def storage(tmp_path: Path) -> LocalFolderStorage:
    return LocalFolderStorage(tmp_path / "storage")


def test_jobs_not_ended_are_those_of_the_register_that_are_written_and_not_closed(
    storage: LocalFolderStorage, tmp_path: Path
) -> None:
    elsewhere = LocalFolderStorage(tmp_path / "another storage")
    rendering = open_job(storage, SPEC)
    rendering_elsewhere = open_job(elsewhere, SPEC)
    cancelled_and_still_open = open_job(storage, SPEC)
    cancel_job(storage, cancelled_and_still_open)
    closed = open_job(storage, SPEC)
    storage.put(closed_key(closed), b"")
    register: dict[str, Storage | None] = {
        rendering: storage,
        rendering_elsewhere: elsewhere,
        cancelled_and_still_open: storage,
        closed: storage,
        "never-written": storage,
        "taken-out-meanwhile": None,
    }

    not_ended = jobs_not_ended(register)

    assert not_ended == {
        rendering: storage,
        rendering_elsewhere: elsewhere,
        cancelled_and_still_open: storage,
    }
    assert list(not_ended) == sorted(not_ended)


def test_register_without_jobs_has_none_that_have_not_ended() -> None:
    assert jobs_not_ended({}) == {}


@pytest.mark.parametrize(
    ("job_ids", "sentence"),
    [
        (["a1"], "1 job has not ended on the app blendercloud on Modal: a1."),
        (
            ["a1", "b2"],
            "2 jobs have not ended on the app blendercloud on Modal: a1, b2.",
        ),
    ],
    ids=["one", "two"],
)
def test_sentence_about_jobs_not_ended_names_them(
    job_ids: list[str], sentence: str
) -> None:
    assert not_ended_on("blendercloud", job_ids) == sentence
