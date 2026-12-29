import io
import json
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import modal
import pytest
from modal.exception import AuthError, NotFoundError

from berd import what_runs, workstation
from berd.backends.modal_app import job_second, worker_second
from berd.backends.modal_jobs import NotEnded, Unreadable
from berd.backends.modal_memory import chunk_memory_mib, job_memory_mib
from berd.cli import main
from berd.core.job import (
    Estimate,
    JobSpec,
    called_key,
    error_key,
    estimate_key,
    frame_key,
    spec_key,
    started_key,
)
from berd.core.local_storage import LocalFolderStorage
from berd.core.modal_sign_in import not_signed_in
from berd.core.snapshot import Manifest, PackedFile, manifest_key
from berd.workstation import (
    SANDBOX,
    dollars_per_hour,
    dollars_per_hour_every_core_busy,
)

JOB_ID, OTHER_JOB = "5c07d2e9a1b4", "0a1b2c3d4e5f"
SPEC = JobSpec(
    snapshot_id="3f9a1c0b77e2",
    blender_version="5.2.5",
    frame_start=1,
    frame_end=16,
    frame_rate=24,
    chunk_size=4,
    max_workers=4,
    max_cost=2.5,
    gpu="L40S",
)
LARGE = (4096, 3072)
MANIFEST = Manifest(
    snapshot_id=SPEC.snapshot_id,
    created_at="2026-11-25T23:10:00+00:00",
    blender_version="5.2.5",
    source=None,
    scene="Scene",
    engine="CYCLES",
    frame_start=1,
    frame_end=16,
    frame_step=1,
    frame_rate=24,
    resolution=LARGE,
    size=5,
    sha256="ab" * 32,
    files=(PackedFile(path="scene.blend", size=5, sha256="cd" * 32),),
    findings=(),
)
SESSION = {
    "control": "c0ntRoL1",
    "watch": "wAtch0n2",
    "ends_at": 1795810517,
    "idle_seconds": 600,
    "volume": None,
    "cpu": 2.0,
    "memory_mib": 4096,
    "gpu": None,
    "name": "ws-3f9a1c0b",
}
WITH_A_GPU = SESSION | {"gpu": "RTX-PRO-6000", "name": "ws-77e2ab01"}
PATIENCE = 0.3
HANG_SECONDS = 20

Berd = Callable[..., tuple[int, str, str]]


@dataclass
class SandboxStandIn:
    object_id: str = "sb-1"
    session: str = field(default_factory=lambda: json.dumps(SESSION))
    cannot_read: bool = False
    never_answers: threading.Event | None = None
    commands: list[tuple[str, ...]] = field(default_factory=list)

    def exec(self, *command: str) -> SimpleNamespace:
        self.commands.append(command)
        if self.never_answers is not None:
            self.never_answers.wait(HANG_SECONDS)
        if self.cannot_read:
            return SimpleNamespace(
                stdout=io.StringIO(""),
                stderr=io.StringIO("cat: no such file\n"),
                wait=lambda: 1,
            )
        return SimpleNamespace(
            stdout=io.StringIO(f"{self.session}\n"),
            stderr=io.StringIO(""),
            wait=lambda: 0,
        )


def store_job(
    storage: LocalFolderStorage,
    job_id: str = JOB_ID,
    spec: JobSpec = SPEC,
    rendering: int = 0,
    frames: tuple[int, ...] = (),
) -> None:
    storage.put(spec_key(job_id), spec.to_json().encode())
    for chunk in spec.chunks()[:rendering]:
        storage.put(called_key(job_id, chunk), b"")
        storage.put(started_key(job_id, chunk), b"")
    for frame in frames:
        storage.put(frame_key(job_id, frame), b"a frame")


def a_minute(seconds: float) -> float:
    return round(60 * seconds, 4)


@pytest.fixture
def storage(tmp_path: Path) -> LocalFolderStorage:
    return LocalFolderStorage(tmp_path / "storage")


@pytest.fixture
def on_modal(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    found = SimpleNamespace(jobs=NotEnded(), sandboxes=[])
    monkeypatch.setattr(what_runs, "jobs_on_the_app", lambda: found.jobs)
    monkeypatch.setattr(
        what_runs, "sandboxes_of_the_workstations", lambda: found.sandboxes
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


def test_nothing_runs_when_modal_has_no_job_and_no_workstation(
    on_modal: SimpleNamespace,
) -> None:
    assert what_runs.what_runs() == {
        "jobs": [],
        "jobs_not_read": [],
        "workstations": [],
        "dollars_per_minute_at_most": 0.0,
        "nothing_runs": True,
    }


def test_job_that_renders_is_shown_with_what_it_costs_a_minute_at_the_most(
    storage: LocalFolderStorage, on_modal: SimpleNamespace
) -> None:
    store_job(storage, rendering=2, frames=(1, 5))
    estimate = Estimate(seconds=100, cost=0.2113, frames=3, seconds_per_frame=2.7)
    storage.put(estimate_key(JOB_ID), estimate.to_json().encode())
    on_modal.jobs = NotEnded({JOB_ID: storage})

    found = what_runs.what_runs()

    a_minute_of_it = a_minute(job_second() + 2 * worker_second("L40S"))
    [job] = found["jobs"]
    assert job | {"seconds_left": None} == {
        "job_id": JOB_ID,
        "storage": str(storage.root),
        "state": "rendering",
        "frames_done": 2,
        "frames_total": 16,
        "seconds_left": None,
        "workers": {"rendering": 2, "asked": 4},
        "gpu": "L40S",
        "max_cost": 2.5,
        "estimated_cost": 0.2113,
        "counted_cost": None,
        "dollars_per_minute_at_most": a_minute_of_it,
    }
    assert found["dollars_per_minute_at_most"] == a_minute_of_it
    assert (found["nothing_runs"], found["jobs_not_read"]) == (False, [])
    assert json.loads(json.dumps(found)) == found


def test_worker_of_a_job_that_names_several_cards_counts_at_the_dearest(
    storage: LocalFolderStorage, on_modal: SimpleNamespace
) -> None:
    store_job(storage, spec=replace(SPEC, gpu="A10,RTX-PRO-6000,L40S"), rendering=3)
    on_modal.jobs = NotEnded({JOB_ID: storage})

    [job] = what_runs.what_runs()["jobs"]

    dearest = max(worker_second(card) for card in ("A10", "RTX-PRO-6000", "L40S"))
    assert job["dollars_per_minute_at_most"] == a_minute(job_second() + 3 * dearest)


def test_worker_without_a_gpu_counts_at_the_price_the_cost_limit_counts_it_at(
    storage: LocalFolderStorage, on_modal: SimpleNamespace
) -> None:
    store_job(storage, spec=replace(SPEC, gpu=None), rendering=1)
    on_modal.jobs = NotEnded({JOB_ID: storage})

    [job] = what_runs.what_runs()["jobs"]

    assert job["dollars_per_minute_at_most"] == a_minute(
        job_second() + worker_second(None)
    )


@pytest.mark.parametrize("named_by", ["the job", "the snapshot"])
def test_large_frames_count_with_the_memory_the_job_asks_for(
    storage: LocalFolderStorage, on_modal: SimpleNamespace, named_by: str
) -> None:
    if named_by == "the job":
        store_job(storage, spec=replace(SPEC, width=4096, height=3072), rendering=2)
    else:
        store_job(storage, rendering=2)
        storage.put(manifest_key(SPEC.snapshot_id), MANIFEST.to_json().encode())
    on_modal.jobs = NotEnded({JOB_ID: storage})

    [job] = what_runs.what_runs()["jobs"]

    of_a_worker = worker_second("L40S", chunk_memory_mib(LARGE))
    of_the_job_process = job_second(job_memory_mib(LARGE))
    assert of_a_worker > worker_second("L40S")
    assert job["dollars_per_minute_at_most"] == a_minute(
        of_the_job_process + 2 * of_a_worker
    )


def test_job_that_makes_its_video_costs_its_job_process_alone(
    storage: LocalFolderStorage, on_modal: SimpleNamespace
) -> None:
    store_job(storage, rendering=4, frames=tuple(SPEC.frames))
    on_modal.jobs = NotEnded({JOB_ID: storage})

    [job] = what_runs.what_runs()["jobs"]

    assert (job["state"], job["workers"]) == ("stitching", None)
    assert job["dollars_per_minute_at_most"] == a_minute(job_second())


def test_job_modal_has_not_closed_yet_is_shown_in_its_state_without_a_price(
    storage: LocalFolderStorage, on_modal: SimpleNamespace
) -> None:
    store_job(storage, rendering=2)
    storage.put(error_key(JOB_ID), b"The job reached its cost limit")
    on_modal.jobs = NotEnded({JOB_ID: storage})

    found = what_runs.what_runs()

    [job] = found["jobs"]
    assert (job["state"], job["dollars_per_minute_at_most"]) == ("failed", None)
    assert (found["dollars_per_minute_at_most"], found["nothing_runs"]) == (0.0, False)


def test_job_whose_files_cannot_be_read_is_named_with_the_reason(
    storage: LocalFolderStorage, on_modal: SimpleNamespace, tmp_path: Path
) -> None:
    store_job(storage, rendering=1)
    storage.put(spec_key(OTHER_JOB), b"{}")
    gone = LocalFolderStorage(tmp_path / "gone")
    on_modal.jobs = NotEnded(
        {JOB_ID: storage, OTHER_JOB: storage},
        {"77e2ab015c07": Unreadable(gone, "Modal did not answer.")},
    )

    found = what_runs.what_runs()

    assert [job["job_id"] for job in found["jobs"]] == [JOB_ID]
    from_the_register, from_the_read = found["jobs_not_read"]
    assert from_the_register == {
        "job_id": "77e2ab015c07",
        "storage": str(gone.root),
        "why": "Modal did not answer.",
    }
    assert (from_the_read["job_id"], from_the_read["storage"]) == (
        OTHER_JOB,
        str(storage.root),
    )
    assert from_the_read["why"].startswith("job.json does not match the job spec")
    assert found["nothing_runs"] is False


def test_workstations_are_shown_with_their_names_their_prices_and_how_to_stop_them(
    storage: LocalFolderStorage, on_modal: SimpleNamespace
) -> None:
    store_job(storage, rendering=2)
    on_modal.jobs = NotEnded({JOB_ID: storage})
    without = SandboxStandIn("sb-1")
    with_a_gpu = SandboxStandIn("sb-2", json.dumps(WITH_A_GPU))
    on_modal.sandboxes = [without, with_a_gpu]

    found = what_runs.what_runs()

    ends_at = datetime.fromtimestamp(SESSION["ends_at"], UTC).isoformat()
    assert found["workstations"] == [
        {
            "workstation": "ws-3f9a1c0b",
            "sandbox_id": "sb-1",
            "state": "running",
            "gpu": None,
            "ends_at": ends_at,
            "dollars_per_hour": dollars_per_hour(SESSION),
            "dollars_per_hour_every_core_busy": dollars_per_hour_every_core_busy(
                SESSION
            ),
            "stop": "berd down --name ws-3f9a1c0b",
        },
        {
            "workstation": "ws-77e2ab01",
            "sandbox_id": "sb-2",
            "state": "running",
            "gpu": "RTX-PRO-6000",
            "ends_at": ends_at,
            "dollars_per_hour": dollars_per_hour(WITH_A_GPU),
            "dollars_per_hour_every_core_busy": dollars_per_hour_every_core_busy(
                WITH_A_GPU
            ),
            "stop": "berd down --name ws-77e2ab01",
        },
    ]
    assert without.commands == [("cat", SANDBOX.session_file)]
    busy = [dollars_per_hour_every_core_busy(s) for s in (SESSION, WITH_A_GPU)]
    of_the_job = found["jobs"][0]["dollars_per_minute_at_most"]
    assert found["dollars_per_minute_at_most"] == round(of_the_job + sum(busy) / 60, 4)
    assert dollars_per_hour(WITH_A_GPU) > dollars_per_hour(SESSION) > 0


def test_workstation_of_a_berd_that_wrote_no_name_is_shown_without_one(
    on_modal: SimpleNamespace,
) -> None:
    before = {name: value for name, value in SESSION.items() if name != "name"}
    on_modal.sandboxes = [SandboxStandIn("sb-1", json.dumps(before))]

    [found] = what_runs.what_runs()["workstations"]

    assert (found["workstation"], found["stop"]) == (None, None)
    assert (found["state"], found["sandbox_id"]) == ("running", "sb-1")
    assert found["dollars_per_hour"] == dollars_per_hour(SESSION)


@pytest.mark.parametrize(
    "session", ["", "not JSON", "[]", json.dumps({"name": "ws-3f9a1c0b"})]
)
def test_workstation_whose_session_cannot_be_read_is_shown_as_starting(
    on_modal: SimpleNamespace, session: str
) -> None:
    sandbox = SandboxStandIn("sb-1", session, cannot_read=not session)
    on_modal.sandboxes = [sandbox]

    found = what_runs.what_runs()

    assert found["workstations"] == [
        {
            "workstation": None,
            "sandbox_id": "sb-1",
            "state": "starting",
            "gpu": None,
            "ends_at": None,
            "dollars_per_hour": None,
            "dollars_per_hour_every_core_busy": None,
            "stop": None,
        }
    ]
    assert (found["dollars_per_minute_at_most"], found["nothing_runs"]) == (0.0, False)


def test_workstation_that_does_not_answer_is_shown_as_starting_and_the_rest_is_told(
    on_modal: SimpleNamespace,
    never_answers: threading.Event,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(what_runs, "SESSION_SECONDS", PATIENCE)
    silent = SandboxStandIn("sb-1", never_answers=never_answers)
    on_modal.sandboxes = [silent, SandboxStandIn("sb-2")]

    states = [found["state"] for found in what_runs.what_runs()["workstations"]]

    assert states == ["starting", "running"]


def test_workstations_are_the_sandboxes_modal_lists_for_their_app(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[Any] = []
    sandboxes = [SandboxStandIn("sb-1"), SandboxStandIn("sb-2")]

    def lookup(name: str) -> SimpleNamespace:
        asked.append(name)
        return SimpleNamespace(app_id="ap-workstations")

    def listed(*, app_id: str) -> Iterator[SandboxStandIn]:
        asked.append(app_id)
        yield from sandboxes

    monkeypatch.setattr(modal.App, "lookup", lookup)
    monkeypatch.setattr(modal.Sandbox, "list", listed)

    assert what_runs.sandboxes_of_the_workstations() == sandboxes
    assert asked == [workstation.APP_NAME, "ap-workstations"]


def test_workspace_that_never_had_a_workstation_has_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_app(name: str) -> None:
        raise NotFoundError(f"App {name!r} not found")

    def must_not_list(**_: object) -> None:
        pytest.fail("No app was found, so there is nothing to list.")

    monkeypatch.setattr(modal.App, "lookup", no_app)
    monkeypatch.setattr(modal.Sandbox, "list", must_not_list)

    assert what_runs.sandboxes_of_the_workstations() == []


def test_berd_running_prints_what_runs(
    storage: LocalFolderStorage, on_modal: SimpleNamespace, berd: Berd
) -> None:
    store_job(storage, rendering=2)
    on_modal.jobs = NotEnded({JOB_ID: storage})
    on_modal.sandboxes = [SandboxStandIn("sb-1")]

    exit_status, out, error = berd("running")

    assert (exit_status, error) == (0, "")
    printed = json.loads(out)
    assert list(printed) == [
        "jobs",
        "jobs_not_read",
        "workstations",
        "dollars_per_minute_at_most",
        "nothing_runs",
    ]
    assert [job["job_id"] for job in printed["jobs"]] == [JOB_ID]
    assert [found["workstation"] for found in printed["workstations"]] == [
        "ws-3f9a1c0b"
    ]


def test_berd_running_that_modal_refuses_says_how_to_sign_in(
    berd: Berd, monkeypatch: pytest.MonkeyPatch
) -> None:
    refusal = AuthError("Token missing.")

    def refused() -> NotEnded:
        raise refusal

    monkeypatch.setattr(what_runs, "jobs_on_the_app", refused)

    exit_status, out, error = berd("running")

    assert (exit_status, out) == (1, "")
    assert error == f"berd running: {not_signed_in(refusal)}\n"


def test_berd_running_says_when_modal_does_not_answer(
    berd: Berd, never_answers: threading.Event, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(what_runs, "ANSWER_SECONDS", PATIENCE)
    monkeypatch.setattr(
        what_runs, "jobs_on_the_app", lambda: never_answers.wait(HANG_SECONDS)
    )

    exit_status, out, error = berd("running")

    assert (exit_status, out) == (1, "")
    assert error == (
        "berd running: Modal did not answer within 0.3 seconds when the jobs "
        "that have not ended were looked for. Try again.\n"
    )
