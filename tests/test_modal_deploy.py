import json
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from blendercloud.backends import modal_app, modal_deploy
from blendercloud.backends.base import job_status
from blendercloud.backends.job_process import open_job
from blendercloud.backends.modal_jobs import NotEnded, Unreadable
from blendercloud.cli import main
from blendercloud.core.job import JobSpec, JobState
from blendercloud.core.local_storage import LocalFolderStorage
from blendercloud.core.modal_storage import ModalVolumeStorage

SPEC = JobSpec(
    snapshot_id="launch-20261127",
    blender_version="5.2.5",
    frame_start=1,
    frame_end=4,
    frame_rate=24,
)
DEPLOYED = {"app": "blendercloud", "job_process": "run_job", "workers": {}}
HANG_SECONDS = 20


@pytest.fixture
def storage(tmp_path: Path) -> LocalFolderStorage:
    return LocalFolderStorage(tmp_path / "storage")


@pytest.fixture
def done(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    done: list[Any] = []
    monkeypatch.setattr(
        modal_app, "deploy", lambda: done.append("deploy") or dict(DEPLOYED)
    )
    monkeypatch.setattr(
        modal_deploy, "stop_job", lambda storage, job_id: done.append(("stop", job_id))
    )
    return done


def test_deploy_with_jobs_not_ended_refuses_names_them_and_the_flag(
    storage: LocalFolderStorage,
    done: list[Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    jobs = {"0a1b2c3d4e5f": storage, "5f4e3d2c1b0a": storage}
    monkeypatch.setattr(modal_deploy, "jobs_on_the_app", lambda: NotEnded(jobs))

    status = main(["deploy"])

    captured = capsys.readouterr()
    assert status == 1
    assert captured.out == ""
    assert captured.err == (
        "bcloud deploy: 2 jobs have not ended on the app blendercloud on Modal: "
        "0a1b2c3d4e5f, 5f4e3d2c1b0a. A deploy stops every job on the app. Wait "
        "until they have ended, or stop them and deploy with "
        "`bcloud deploy --stop-jobs`.\n"
    )
    assert done == []


def test_deploy_told_to_stop_the_jobs_cancels_each_then_deploys_and_prints_them(
    storage: LocalFolderStorage,
    done: list[Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    jobs = {"0a1b2c3d4e5f": storage, "5f4e3d2c1b0a": storage}
    monkeypatch.setattr(modal_deploy, "jobs_on_the_app", lambda: NotEnded(jobs))

    status = main(["deploy", "--stop-jobs"])

    captured = capsys.readouterr()
    assert status == 0
    assert json.loads(captured.out) == {
        **DEPLOYED,
        "stopped_jobs": ["0a1b2c3d4e5f", "5f4e3d2c1b0a"],
    }
    assert done == [("stop", "0a1b2c3d4e5f"), ("stop", "5f4e3d2c1b0a"), "deploy"]


@pytest.mark.parametrize(
    ("arguments", "printed"),
    [
        (["deploy"], DEPLOYED),
        (["deploy", "--stop-jobs"], {**DEPLOYED, "stopped_jobs": []}),
    ],
    ids=["as before", "told to stop jobs"],
)
def test_deploy_with_no_job_on_the_app_deploys(
    done: list[Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    arguments: list[str],
    printed: dict[str, Any],
) -> None:
    monkeypatch.setattr(modal_deploy, "jobs_on_the_app", NotEnded)

    status = main(arguments)

    assert status == 0
    assert json.loads(capsys.readouterr().out) == printed
    assert done == ["deploy"]


def test_workspace_without_the_app_has_no_jobs_on_it_and_its_register_is_not_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def register_must_not_be_read() -> None:
        raise AssertionError("the register was read")

    monkeypatch.setattr(modal_deploy, "app_is_there", lambda: False)
    monkeypatch.setattr(modal_deploy, "register_named", register_must_not_be_read)

    assert modal_deploy.jobs_on_the_app() == NotEnded()


def test_jobs_on_the_app_are_those_of_the_register_that_have_not_ended(
    storage: LocalFolderStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    job_id = open_job(storage, SPEC)
    monkeypatch.setattr(modal_deploy, "app_is_there", lambda: True)
    monkeypatch.setattr(modal_deploy, "register_named", lambda: {job_id: storage})

    assert modal_deploy.jobs_on_the_app() == NotEnded({job_id: storage})


def test_job_is_stopped_through_the_backend_of_its_own_storage(
    storage: LocalFolderStorage,
) -> None:
    job_id = open_job(storage, SPEC)

    modal_deploy.stop_job(storage, job_id)

    assert job_status(storage, job_id).state is JobState.CANCELLED


@pytest.fixture
def never_answers(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    answers_after_all = threading.Event()
    monkeypatch.setattr(modal_deploy, "ANSWER_SECONDS", 0.2)
    monkeypatch.setattr(
        modal_deploy,
        "jobs_on_the_app",
        lambda: answers_after_all.wait(HANG_SECONDS) and NotEnded(),
    )
    yield
    answers_after_all.set()


@pytest.mark.usefixtures("never_answers")
def test_deploy_that_gets_no_answer_about_the_jobs_deploys_nothing_and_says_so(
    done: list[Any], capsys: pytest.CaptureFixture[str]
) -> None:
    status = main(["deploy"])

    captured = capsys.readouterr()
    assert status == 1
    assert captured.err == (
        "bcloud deploy: Modal did not answer in time about the jobs on the app "
        "blendercloud: no answer within 0.2 seconds. Nothing was deployed. "
        "Try again.\n"
    )
    assert done == []


@pytest.fixture
def answers_after_all() -> Iterator[threading.Event]:
    answers_after_all = threading.Event()
    yield answers_after_all
    answers_after_all.set()


def test_deploy_whose_stop_of_a_job_modal_never_answers_deploys_nothing_and_names_the_jobs(
    storage: LocalFolderStorage,
    done: list[Any],
    answers_after_all: threading.Event,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def stop_job(storage: LocalFolderStorage, job_id: str) -> None:
        if job_id == "5f4e3d2c1b0a":
            answers_after_all.wait(HANG_SECONDS)
        done.append(("stop", job_id))

    jobs = {"0a1b2c3d4e5f": storage, "5f4e3d2c1b0a": storage, "ffffffffffff": storage}
    monkeypatch.setattr(modal_deploy, "jobs_on_the_app", lambda: NotEnded(jobs))
    monkeypatch.setattr(modal_deploy, "stop_job", stop_job)
    monkeypatch.setattr(modal_deploy, "ANSWER_SECONDS", 0.3)
    began = time.monotonic()

    status = main(["deploy", "--stop-jobs"])

    captured = capsys.readouterr()
    assert time.monotonic() - began < HANG_SECONDS / 2
    assert status == 1
    assert captured.out == ""
    assert captured.err == (
        "bcloud deploy: Modal did not answer within 0.3 seconds when job "
        "5f4e3d2c1b0a was to be stopped, so it may still render. Nothing was "
        "deployed. These jobs were stopped and stay cancelled: 0a1b2c3d4e5f. "
        "Run `bcloud deploy --stop-jobs` again.\n"
    )
    assert done == [("stop", "0a1b2c3d4e5f")]


def test_deploy_whose_stop_of_the_first_job_modal_never_answers_names_no_stopped_job(
    storage: LocalFolderStorage,
    done: list[Any],
    answers_after_all: threading.Event,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        modal_deploy, "jobs_on_the_app", lambda: NotEnded({"0a1b2c3d4e5f": storage})
    )
    monkeypatch.setattr(
        modal_deploy,
        "stop_job",
        lambda storage, job_id: answers_after_all.wait(HANG_SECONDS),
    )
    monkeypatch.setattr(modal_deploy, "ANSWER_SECONDS", 0.3)

    status = main(["deploy", "--stop-jobs"])

    assert status == 1
    assert capsys.readouterr().err == (
        "bcloud deploy: Modal did not answer within 0.3 seconds when job "
        "0a1b2c3d4e5f was to be stopped, so it may still render. Nothing was "
        "deployed. Run `bcloud deploy --stop-jobs` again.\n"
    )
    assert done == []


def test_deploy_that_modal_never_answers_after_the_jobs_were_stopped_names_them(
    storage: LocalFolderStorage,
    done: list[Any],
    answers_after_all: threading.Event,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    jobs = {"0a1b2c3d4e5f": storage, "5f4e3d2c1b0a": storage}
    monkeypatch.setattr(modal_deploy, "jobs_on_the_app", lambda: NotEnded(jobs))
    monkeypatch.setattr(
        modal_app, "deploy", lambda: answers_after_all.wait(HANG_SECONDS)
    )
    monkeypatch.setattr(modal_deploy, "DEPLOY_SECONDS", 0.3)
    began = time.monotonic()

    status = main(["deploy", "--stop-jobs"])

    captured = capsys.readouterr()
    assert time.monotonic() - began < HANG_SECONDS / 2
    assert status == 1
    assert captured.out == ""
    assert captured.err == (
        "bcloud deploy: Modal did not answer within 0.3 seconds when the app "
        "blendercloud was deployed. Until a deploy has ended, the app on Modal may "
        "be the one from before. These jobs were stopped and stay cancelled: "
        "0a1b2c3d4e5f, 5f4e3d2c1b0a. Run `bcloud deploy --stop-jobs` again.\n"
    )
    assert done == [("stop", "0a1b2c3d4e5f"), ("stop", "5f4e3d2c1b0a")]


def test_stop_of_a_job_that_modal_refuses_is_told_as_modal_said_it_and_deploys_nothing(
    storage: LocalFolderStorage,
    done: list[Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def refused(storage: LocalFolderStorage, job_id: str) -> None:
        raise OSError(f"Job {job_id} is cancelled, and its call was not stopped.")

    monkeypatch.setattr(
        modal_deploy, "jobs_on_the_app", lambda: NotEnded({"0a1b2c3d4e5f": storage})
    )
    monkeypatch.setattr(modal_deploy, "stop_job", refused)

    status = main(["deploy", "--stop-jobs"])

    assert status == 1
    assert capsys.readouterr().err == (
        "bcloud deploy: Job 0a1b2c3d4e5f is cancelled, and its call was not stopped.\n"
    )
    assert done == []


READ_REFUSED = "User sigge does not have read access to volume vo-1."


@pytest.fixture
def one_unreadable(
    storage: LocalFolderStorage, done: list[Any], monkeypatch: pytest.MonkeyPatch
) -> NotEnded:
    jobs = NotEnded(
        {"0a1b2c3d4e5f": storage},
        {"5f4e3d2c1b0a": Unreadable(ModalVolumeStorage("renders"), READ_REFUSED)},
    )
    monkeypatch.setattr(modal_deploy, "jobs_on_the_app", lambda: jobs)
    monkeypatch.setattr(
        modal_deploy,
        "stop_the_app",
        lambda job_ids: done.append(("stop the app", list(job_ids))),
    )
    return jobs


@pytest.mark.usefixtures("one_unreadable")
def test_deploy_names_a_job_whose_storage_cannot_be_read_with_its_storage_and_the_flag(
    done: list[Any], capsys: pytest.CaptureFixture[str]
) -> None:
    status = main(["deploy"])

    captured = capsys.readouterr()
    assert status == 1
    assert captured.out == ""
    assert captured.err == (
        "bcloud deploy: 1 job has not ended on the app blendercloud on Modal: "
        "0a1b2c3d4e5f. Job 5f4e3d2c1b0a is in the register of the app blendercloud "
        "on Modal, and its storage modal://renders cannot be read, so the job may "
        "still render: User sigge does not have read access to volume vo-1. A "
        "deploy stops every job on the app. Wait until they have ended, or stop "
        "them and deploy with `bcloud deploy --stop-jobs`, which stops the app to "
        "end a job whose storage it cannot read.\n"
    )
    assert done == []


@pytest.mark.usefixtures("one_unreadable")
def test_deploy_told_to_stop_jobs_stops_the_app_for_a_job_it_cannot_read(
    done: list[Any], capsys: pytest.CaptureFixture[str]
) -> None:
    status = main(["deploy", "--stop-jobs"])

    captured = capsys.readouterr()
    assert status == 0
    assert json.loads(captured.out) == {
        **DEPLOYED,
        "stopped_jobs": ["0a1b2c3d4e5f", "5f4e3d2c1b0a"],
    }
    assert done == [
        ("stop", "0a1b2c3d4e5f"),
        ("stop the app", ["5f4e3d2c1b0a"]),
        "deploy",
    ]


def test_app_is_not_stopped_when_every_job_on_it_can_be_read(
    storage: LocalFolderStorage,
    done: list[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    jobs = NotEnded({"0a1b2c3d4e5f": storage})
    monkeypatch.setattr(modal_deploy, "jobs_on_the_app", lambda: jobs)
    monkeypatch.setattr(
        modal_deploy, "stop_the_app", lambda job_ids: done.append("stop the app")
    )

    assert main(["deploy", "--stop-jobs"]) == 0

    assert done == [("stop", "0a1b2c3d4e5f"), "deploy"]


def test_stopping_the_app_takes_the_jobs_it_ended_out_of_the_register(
    storage: LocalFolderStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    stopped = []

    class App:
        def stop(self) -> None:
            stopped.append("the app")

    register = {"0a1b2c3d4e5f": storage, "5f4e3d2c1b0a": storage}
    monkeypatch.setattr(modal_deploy.modal.App, "lookup", lambda name: App())
    monkeypatch.setattr(modal_deploy, "register_named", lambda: register)

    modal_deploy.stop_the_app(["5f4e3d2c1b0a", "not-in-the-register"])

    assert stopped == ["the app"]
    assert register == {"0a1b2c3d4e5f": storage}


@pytest.mark.usefixtures("one_unreadable")
def test_stop_of_the_app_that_modal_never_answers_deploys_nothing_and_says_so(
    done: list[Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    answers_after_all = threading.Event()
    monkeypatch.setattr(modal_deploy, "ANSWER_SECONDS", 0.2)
    monkeypatch.setattr(
        modal_deploy,
        "stop_the_app",
        lambda job_ids: answers_after_all.wait(HANG_SECONDS),
    )

    try:
        status = main(["deploy", "--stop-jobs"])
    finally:
        answers_after_all.set()

    captured = capsys.readouterr()
    assert status == 1
    assert captured.err == (
        "bcloud deploy: Modal did not answer within 0.2 seconds when the app "
        "blendercloud was to be stopped to end 5f4e3d2c1b0a, so they may still "
        "render. Nothing was deployed. These jobs were stopped and stay cancelled: "
        "0a1b2c3d4e5f. Run `bcloud deploy --stop-jobs` again.\n"
    )
    assert done == [("stop", "0a1b2c3d4e5f")]
