from pathlib import Path

import modal
import pytest
from modal.exception import InvalidError, NotFoundError, PermissionDeniedError

from blendercloud.backends.job_process import cancel_job, closed_key, open_job
from blendercloud.backends.modal_jobs import (
    NotEnded,
    Unreadable,
    jobs_not_ended,
    named,
    not_ended_on,
    stops_them,
)
from blendercloud.backends.modal_sweep import volume_is_gone
from blendercloud.core.job import JobSpec
from blendercloud.core.local_storage import LocalFolderStorage
from blendercloud.core.modal_storage import ModalVolumeStorage
from blendercloud.core.storage import Storage

READ_REFUSED = "User sigge does not have read access to volume vo-1."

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

    assert not_ended == NotEnded(
        {
            rendering: storage,
            rendering_elsewhere: elsewhere,
            cancelled_and_still_open: storage,
        }
    )
    assert list(not_ended.readable) == sorted(not_ended.readable)
    assert not_ended.job_ids() == list(not_ended.readable)
    assert set(register) >= {closed, "never-written", "taken-out-meanwhile"}


def test_register_without_jobs_has_none_that_have_not_ended() -> None:
    assert jobs_not_ended({}) == NotEnded()
    assert not jobs_not_ended({})


class CannotBeRead(LocalFolderStorage):
    def get(self, key: str) -> bytes:
        raise PermissionDeniedError(READ_REFUSED)


def no_volume_is_gone(storage: object) -> bool:
    return False


def test_job_whose_storage_cannot_be_read_counts_as_not_ended_with_the_reason(
    storage: LocalFolderStorage, tmp_path: Path
) -> None:
    cannot_be_read = CannotBeRead(tmp_path / "of a colleague")
    rendering = open_job(storage, SPEC)
    register = {"5f4e3d2c1b0a": cannot_be_read, rendering: storage}

    not_ended = jobs_not_ended(register, no_volume_is_gone)

    assert not_ended == NotEnded(
        {rendering: storage},
        {"5f4e3d2c1b0a": Unreadable(cannot_be_read, READ_REFUSED)},
    )
    assert not_ended
    assert not_ended.job_ids() == [rendering, "5f4e3d2c1b0a"]
    assert set(register) == {"5f4e3d2c1b0a", rendering}


def test_job_whose_volume_modal_no_longer_has_has_ended_and_leaves_the_register(
    storage: LocalFolderStorage, tmp_path: Path
) -> None:
    deleted = CannotBeRead(tmp_path / "deleted")
    kept = CannotBeRead(tmp_path / "kept")
    register = {"5f4e3d2c1b0a": deleted, "0a1b2c3d4e5f": kept}

    not_ended = jobs_not_ended(register, lambda storage: storage is deleted)

    assert not_ended == NotEnded({}, {"0a1b2c3d4e5f": Unreadable(kept, READ_REFUSED)})
    assert register == {"0a1b2c3d4e5f": kept}


def test_job_stays_not_ended_when_the_question_about_its_volume_fails_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class LookupFails:
        def hydrate(self) -> None:
            raise ConnectionError("Could not connect to the Modal server.")

    class VolumeCannotBeRead(ModalVolumeStorage):
        def get(self, key: str) -> bytes:
            raise PermissionDeniedError(READ_REFUSED)

    monkeypatch.setattr(modal.Volume, "from_name", lambda name: LookupFails())
    cannot_be_read = VolumeCannotBeRead("renders")
    register = {"5f4e3d2c1b0a": cannot_be_read}

    not_ended = jobs_not_ended(register)

    assert not_ended.unreadable == {
        "5f4e3d2c1b0a": Unreadable(cannot_be_read, READ_REFUSED)
    }
    assert register == {"5f4e3d2c1b0a": cannot_be_read}


def test_error_without_words_is_told_by_its_name(tmp_path: Path) -> None:
    class Silent(LocalFolderStorage):
        def get(self, key: str) -> bytes:
            raise TimeoutError

    silent = Silent(tmp_path / "silent")

    not_ended = jobs_not_ended({"0a1b2c3d4e5f": silent}, no_volume_is_gone)

    assert not_ended.unreadable == {"0a1b2c3d4e5f": Unreadable(silent, "TimeoutError")}


INVALID_NAME = (
    "Invalid Volume name: 'not a volume'.\n\nNames may contain only alphanumeric "
    "characters, dashes, periods, and underscores, must be shorter than 64 "
    "characters, and cannot conflict with App ID strings."
)


def test_error_that_modal_wrote_on_several_lines_is_told_on_one(tmp_path: Path) -> None:
    class RefusedOnSeveralLines(LocalFolderStorage):
        def get(self, key: str) -> bytes:
            raise InvalidError(INVALID_NAME)

    refused = RefusedOnSeveralLines(tmp_path / "renders")

    not_ended = jobs_not_ended({"0a1b2c3d4e5f": refused}, no_volume_is_gone)

    assert not_ended.unreadable["0a1b2c3d4e5f"].reason == (
        "Invalid Volume name: 'not a volume'. Names may contain only alphanumeric "
        "characters, dashes, periods, and underscores, must be shorter than 64 "
        "characters, and cannot conflict with App ID strings."
    )
    assert "\n" not in not_ended_on("blendercloud", not_ended)


def test_storage_is_named_as_its_setting_where_it_has_one(tmp_path: Path) -> None:
    class Other:
        pass

    assert named(ModalVolumeStorage("renders")) == "modal://renders"
    assert named(LocalFolderStorage(tmp_path / "renders")) == str(tmp_path / "renders")
    assert named(Other()) == "Other"


def test_only_a_modal_volume_that_modal_does_not_find_is_gone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    class Found:
        def hydrate(self) -> None:
            pass

    class NotFound:
        def hydrate(self) -> None:
            raise NotFoundError("Volume 'renders' not found")

    class Refused:
        def hydrate(self) -> None:
            raise PermissionDeniedError(READ_REFUSED)

    class NoAnswer:
        def hydrate(self) -> None:
            raise TimeoutError

    asked = []
    answers = {
        "there": Found(),
        "deleted": NotFound(),
        "refused": Refused(),
        "no-answer": NoAnswer(),
    }

    def from_name(name: str) -> object:
        asked.append(name)
        return answers[name]

    monkeypatch.setattr(modal.Volume, "from_name", from_name)

    assert volume_is_gone(ModalVolumeStorage("deleted"))
    assert not volume_is_gone(ModalVolumeStorage("there"))
    assert not volume_is_gone(ModalVolumeStorage("refused"))
    assert not volume_is_gone(ModalVolumeStorage("no-answer"))
    assert not volume_is_gone(LocalFolderStorage(tmp_path))
    assert asked == ["deleted", "there", "refused", "no-answer"]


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
    storage: LocalFolderStorage, job_ids: list[str], sentence: str
) -> None:
    not_ended = NotEnded(dict.fromkeys(job_ids, storage))

    assert not_ended_on("blendercloud", not_ended) == sentence
    assert stops_them(not_ended, "run `bcloud deploy --stop-jobs`") == (
        "run `bcloud deploy --stop-jobs`."
    )


def test_sentence_about_a_job_that_cannot_be_read_names_its_storage_and_the_reason(
    storage: LocalFolderStorage,
) -> None:
    unreadable = {"c3": Unreadable(ModalVolumeStorage("renders"), READ_REFUSED)}

    assert not_ended_on("blendercloud", NotEnded({"a1": storage}, unreadable)) == (
        "1 job has not ended on the app blendercloud on Modal: a1. Job c3 is in the "
        "register of the app blendercloud on Modal, and its storage modal://renders "
        "cannot be read, so the job may still render: User sigge does not have read "
        "access to volume vo-1."
    )
    assert not_ended_on("blendercloud", NotEnded({}, unreadable)).startswith("Job c3 ")
    assert stops_them(NotEnded({}, unreadable), "run `bcloud deploy --stop-jobs`") == (
        "run `bcloud deploy --stop-jobs`, which stops the app to end a job whose "
        "storage it cannot read."
    )
