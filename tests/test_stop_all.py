import io
import json
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from modal.exception import AuthError, InternalError

from berd import stop_all, what_runs
from berd.backends.job_process import RESULT, claim, open_job
from berd.backends.modal_backend import ModalBackendError
from berd.backends.modal_jobs import NotEnded, Unreadable
from berd.cli import main
from berd.core.job import JobSpec, video_key
from berd.core.local_storage import LocalFolderStorage
from berd.core.modal_sign_in import not_signed_in
from berd.core.storage import Storage

SPEC = JobSpec(
    snapshot_id="3f9a1c0b77e2",
    blender_version="5.2.5",
    frame_start=1,
    frame_end=4,
    frame_rate=24,
)
SESSION = {"ends_at": 1795810517, "name": "ws-3f9a1c0b"}
UNREADABLE = "77e2ab015c07"
PATIENCE = 0.3
HANG_SECONDS = 20

Berd = Callable[..., tuple[int, str, str]]


@dataclass
class SandboxStandIn:
    object_id: str = "sb-1"
    name: str | None = "ws-3f9a1c0b"
    refusal: Exception | None = None
    never_stops: threading.Event | None = None
    terminated: list[bool] = field(default_factory=list)

    def exec(self, *command: str) -> SimpleNamespace:
        session = SESSION | {"name": self.name}
        return SimpleNamespace(
            stdout=io.StringIO(json.dumps(session)),
            stderr=io.StringIO(""),
            wait=lambda: 0,
        )

    def terminate(self, *, wait: bool = False) -> int | None:
        if self.never_stops is not None:
            self.never_stops.wait(HANG_SECONDS)
        if self.refusal is not None:
            raise self.refusal
        self.terminated.append(wait)
        return 137


@pytest.fixture
def storage(tmp_path: Path) -> LocalFolderStorage:
    return LocalFolderStorage(tmp_path / "storage")


@pytest.fixture
def on_modal(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    found = SimpleNamespace(jobs=NotEnded(), sandboxes=[])
    monkeypatch.setattr(stop_all, "jobs_on_the_app", lambda: found.jobs)
    monkeypatch.setattr(
        stop_all, "sandboxes_of_the_workstations", lambda: found.sandboxes
    )
    return found


@pytest.fixture
def berd(capsys: pytest.CaptureFixture[str]) -> Berd:
    def run(*arguments: object) -> tuple[int, str, str]:
        exit_status = main([str(argument) for argument in arguments])
        captured = capsys.readouterr()
        return exit_status, captured.out, captured.err

    return run


@pytest.fixture
def never_answers() -> Iterator[threading.Event]:
    over = threading.Event()
    yield over
    over.set()


def test_every_job_is_cancelled_and_every_workstation_is_stopped(
    storage: LocalFolderStorage, on_modal: SimpleNamespace
) -> None:
    first, second = open_job(storage, SPEC), open_job(storage, SPEC)
    on_modal.jobs = NotEnded({first: storage, second: storage})
    named, unnamed = SandboxStandIn("sb-1"), SandboxStandIn("sb-2", name=None)
    on_modal.sandboxes = [named, unnamed]

    stopped = stop_all.stop_all()

    assert stopped == {
        "jobs_stopped": [
            {"job_id": first, "storage": str(storage.root), "state": "cancelled"},
            {"job_id": second, "storage": str(storage.root), "state": "cancelled"},
        ],
        "workstations_stopped": [
            {"workstation": "ws-3f9a1c0b", "sandbox_id": "sb-1"},
            {"workstation": None, "sandbox_id": "sb-2"},
        ],
        "not_stopped": [],
    }
    assert (named.terminated, unnamed.terminated) == ([True], [True])
    assert what_runs.jobs_that_have_not_ended(on_modal.jobs)[0][0]["state"] == (
        "cancelled"
    )


def test_job_that_had_its_video_by_then_stays_done(
    storage: LocalFolderStorage, on_modal: SimpleNamespace
) -> None:
    job_id = open_job(storage, SPEC)
    assert claim(storage, job_id, RESULT)
    storage.put(video_key(job_id), b"the video")
    on_modal.jobs = NotEnded({job_id: storage})

    [stopped] = stop_all.stop_all()["jobs_stopped"]

    assert stopped["state"] == "done"


def test_nothing_is_stopped_where_nothing_runs(on_modal: SimpleNamespace) -> None:
    assert stop_all.stop_all() == {
        "jobs_stopped": [],
        "workstations_stopped": [],
        "not_stopped": [],
    }


def test_job_that_cannot_be_stopped_is_named_and_the_rest_is_stopped(
    storage: LocalFolderStorage,
    on_modal: SimpleNamespace,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    refused, cancelled = open_job(storage, SPEC), open_job(storage, SPEC)
    gone = LocalFolderStorage(tmp_path / "gone")
    on_modal.jobs = NotEnded(
        {refused: storage, cancelled: storage},
        {UNREADABLE: Unreadable(gone, "Modal did not answer.")},
    )
    sandbox = SandboxStandIn()
    on_modal.sandboxes = [sandbox]
    cancel = stop_all.stop_job

    def refuses_one(of: Storage, job_id: str) -> None:
        if job_id == refused:
            raise ModalBackendError(
                f"Job {job_id} is cancelled,\nand may still render."
            )
        cancel(of, job_id)

    monkeypatch.setattr(stop_all, "stop_job", refuses_one)

    stopped = stop_all.stop_all()

    assert [job["job_id"] for job in stopped["jobs_stopped"]] == [cancelled]
    assert stopped["not_stopped"] == [
        {
            "job_id": UNREADABLE,
            "storage": str(gone.root),
            "why": "Modal did not answer.",
        },
        {
            "job_id": refused,
            "storage": str(storage.root),
            "why": f"Job {refused} is cancelled, and may still render.",
        },
    ]
    assert sandbox.terminated == [True]


def test_job_whose_stop_gets_no_answer_is_named_and_the_rest_is_stopped(
    storage: LocalFolderStorage,
    on_modal: SimpleNamespace,
    never_answers: threading.Event,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    silent, cancelled = open_job(storage, SPEC), open_job(storage, SPEC)
    on_modal.jobs = NotEnded({silent: storage, cancelled: storage})
    cancel = stop_all.stop_job

    def silent_for_one(of: Storage, job_id: str) -> None:
        if job_id == silent:
            never_answers.wait(HANG_SECONDS)
        cancel(of, job_id)

    monkeypatch.setattr(stop_all, "ANSWER_SECONDS", PATIENCE)
    monkeypatch.setattr(stop_all, "stop_job", silent_for_one)

    stopped = stop_all.stop_all()

    assert [job["job_id"] for job in stopped["jobs_stopped"]] == [cancelled]
    assert stopped["not_stopped"] == [
        {
            "job_id": silent,
            "storage": str(storage.root),
            "why": f"Modal did not answer within 0.3 seconds when job {silent} was "
            "to be stopped.",
        }
    ]


def test_workstation_that_cannot_be_stopped_is_named_and_the_rest_is_stopped(
    on_modal: SimpleNamespace,
    never_answers: threading.Event,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(stop_all, "ANSWER_SECONDS", PATIENCE)
    refused = SandboxStandIn("sb-1", refusal=InternalError("Modal is\nbusy"))
    silent = SandboxStandIn("sb-2", name="bert", never_stops=never_answers)
    stops = SandboxStandIn("sb-3", name="ernie")
    on_modal.sandboxes = [refused, silent, stops]

    stopped = stop_all.stop_all()

    assert stopped["workstations_stopped"] == [
        {"workstation": "ernie", "sandbox_id": "sb-3"}
    ]
    assert stopped["not_stopped"] == [
        {"workstation": "ws-3f9a1c0b", "sandbox_id": "sb-1", "why": "Modal is busy"},
        {
            "workstation": "bert",
            "sandbox_id": "sb-2",
            "why": "Modal did not answer within 0.3 seconds when the workstation "
            "was to be stopped.",
        },
    ]


@pytest.mark.parametrize("silent", ["jobs_on_the_app", "sandboxes_of_the_workstations"])
def test_nothing_is_stopped_when_modal_does_not_say_what_runs(
    storage: LocalFolderStorage,
    on_modal: SimpleNamespace,
    berd: Berd,
    never_answers: threading.Event,
    monkeypatch: pytest.MonkeyPatch,
    silent: str,
) -> None:
    job_id = open_job(storage, SPEC)
    on_modal.jobs = NotEnded({job_id: storage})
    sandbox = SandboxStandIn()
    on_modal.sandboxes = [sandbox]
    monkeypatch.setattr(stop_all, "ANSWER_SECONDS", PATIENCE)
    monkeypatch.setattr(stop_all, silent, lambda: never_answers.wait(HANG_SECONDS))

    exit_status, out, error = berd("stop", "--all")

    what = {
        "jobs_on_the_app": "the jobs that have not ended",
        "sandboxes_of_the_workstations": "the workstations",
    }[silent]
    assert (exit_status, out) == (1, "")
    assert error == (
        f"berd stop: Modal did not answer within 0.3 seconds when {what} were "
        "looked for. Nothing was stopped. Try again.\n"
    )
    assert sandbox.terminated == []
    assert what_runs.jobs_that_have_not_ended(on_modal.jobs)[0][0]["state"] == (
        "rendering"
    )


def test_berd_stop_all_prints_what_it_stopped(
    storage: LocalFolderStorage, on_modal: SimpleNamespace, berd: Berd
) -> None:
    job_id = open_job(storage, SPEC)
    on_modal.jobs = NotEnded({job_id: storage})
    on_modal.sandboxes = [SandboxStandIn()]

    exit_status, out, error = berd("stop", "--all")

    assert (exit_status, error) == (0, "")
    assert json.loads(out) == {
        "jobs_stopped": [
            {"job_id": job_id, "storage": str(storage.root), "state": "cancelled"}
        ],
        "workstations_stopped": [{"workstation": "ws-3f9a1c0b", "sandbox_id": "sb-1"}],
        "not_stopped": [],
    }


@pytest.mark.parametrize(
    ("jobs_left", "workstations_left", "said"),
    [
        (1, 0, "1 job was not stopped"),
        (0, 1, "1 workstation was not stopped"),
        (2, 0, "2 jobs were not stopped"),
        (1, 2, "1 job and 2 workstations were not stopped"),
    ],
)
def test_berd_stop_all_prints_what_is_left_says_so_and_exits_1(
    on_modal: SimpleNamespace,
    berd: Berd,
    tmp_path: Path,
    jobs_left: int,
    workstations_left: int,
    said: str,
) -> None:
    gone = LocalFolderStorage(tmp_path / "gone")
    on_modal.jobs = NotEnded(
        {},
        {
            f"77e2ab015c0{number}": Unreadable(gone, "Modal did not answer.")
            for number in range(jobs_left)
        },
    )
    on_modal.sandboxes = [
        SandboxStandIn(f"sb-{number}", refusal=InternalError("Modal is busy"))
        for number in range(workstations_left)
    ]

    exit_status, out, error = berd("stop", "--all")

    assert exit_status == 1
    assert len(json.loads(out)["not_stopped"]) == jobs_left + workstations_left
    assert error == (
        f"berd stop: {said} and may still run and cost: not_stopped says why. "
        "Run `berd stop --all` again.\n"
    )


def test_berd_stop_does_nothing_without_the_word_all(
    storage: LocalFolderStorage,
    on_modal: SimpleNamespace,
    capsys: pytest.CaptureFixture[str],
) -> None:
    job_id = open_job(storage, SPEC)
    on_modal.jobs = NotEnded({job_id: storage})
    sandbox = SandboxStandIn()
    on_modal.sandboxes = [sandbox]

    with pytest.raises(SystemExit) as exit_:
        main(["stop"])

    assert exit_.value.code == 2
    assert "the following arguments are required: --all" in capsys.readouterr().err
    assert sandbox.terminated == []
    assert what_runs.jobs_that_have_not_ended(on_modal.jobs)[0][0]["state"] == (
        "rendering"
    )


def test_berd_stop_all_that_modal_refuses_says_how_to_sign_in(
    berd: Berd, monkeypatch: pytest.MonkeyPatch
) -> None:
    refusal = AuthError("Token missing.")

    def refused() -> Any:
        raise refusal

    monkeypatch.setattr(stop_all, "jobs_on_the_app", refused)

    exit_status, out, error = berd("stop", "--all")

    assert (exit_status, out) == (1, "")
    assert error == f"berd stop: {not_signed_in(refusal)}\n"
