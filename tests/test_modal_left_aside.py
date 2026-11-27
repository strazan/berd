import pytest

from blendercloud.backends import modal_left_aside
from blendercloud.backends.modal_left_aside import remove_what_workers_left_aside
from blendercloud.core.modal_storage import ModalVolumeStorage


def test_what_workers_left_aside_is_removed_from_the_folder_of_their_job(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    storage = ModalVolumeStorage("renders")
    removed = []
    monkeypatch.setattr(
        modal_left_aside,
        "remove_staged",
        lambda storage, folder: removed.append((storage, folder)),
    )

    remove_what_workers_left_aside(storage, "job-a")

    assert removed == [(storage, "jobs/job-a")]
    assert capsys.readouterr().out == ""


def test_removal_that_fails_is_told_in_the_log_and_raises_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuses(storage: ModalVolumeStorage, folder: str) -> None:
        raise OSError("Modal did not answer within 60 seconds")

    monkeypatch.setattr(modal_left_aside, "remove_staged", refuses)

    remove_what_workers_left_aside(ModalVolumeStorage("renders"), "job-a")

    assert capsys.readouterr().out.endswith(
        " bcloud job job-a: what its workers left aside could not be removed now, "
        "the expiry of the job removes it: "
        "OSError('Modal did not answer within 60 seconds')\n"
    )
