from collections.abc import Callable
from dataclasses import replace
from itertools import pairwise
from typing import Any

import pytest
from tests.test_heavy_job import (
    AT_THE_DEFAULTS,
    JOB_ID,
    WITHOUT_A_GPU,
    Clock,
    LocalFolderStorage,
    PacedWorkers,
    clock,
    looks_every_round,
    render,
    storage,
)

from berd.backends import modal_app
from berd.backends.cost_limit import CostMeter
from berd.backends.job_count import CountOfAJob, Kept
from berd.backends.job_process import JobFailedError
from berd.backends.modal_app import (
    CORES_MEASURED,
    JOB_SECOND,
    measured_share,
    run_job_on_workers,
    worker_second,
)
from berd.backends.modal_memory import chunk_memory_mib
from berd.backends.worker_cores import CORES_NOT_READ, Cores

__all__ = ["clock", "looks_every_round", "storage"]

NOW = 1_796_061_600.0
EIGHT_CORES = Cores(asked_for=400.0, used=400.0)
SHARE_AT_EIGHT_CORES = worker_second(None, cores=8.0) / worker_second(None)


class ModalMeasures:
    """Stands in for Modal's measure of a job's functions: the same cores at every ask, or a failure."""

    def __init__(
        self, cores: Cores | Exception, clock: Clock, from_second: float = 0.0
    ):
        self.cores = cores
        self.clock = clock
        self.from_second = from_second
        self.asked: list[tuple[str, float, float]] = []
        self.asked_at: list[float] = []

    def __call__(self, function: str, since: float, until: float) -> Cores:
        self.asked.append((function, since, until))
        self.asked_at.append(self.clock.now)
        if isinstance(self.cores, Exception):
            raise self.cores
        return self.cores if self.clock.now >= self.from_second else Cores()


@pytest.fixture
def meters(monkeypatch: pytest.MonkeyPatch) -> list[CostMeter]:
    """The cost meter of each job that is rendered."""
    made: list[CostMeter] = []

    class Seen(CostMeter):
        def __init__(self, *arguments: Any, **settings: Any) -> None:
            super().__init__(*arguments, **settings)
            made.append(self)

    monkeypatch.setattr(modal_app, "CostMeter", Seen)
    return made


@pytest.fixture
def in_a_volume(monkeypatch: pytest.MonkeyPatch) -> None:
    """The workers of the job are a function of its own, as in a Modal Volume."""
    monkeypatch.setattr(modal_app, "volume_to_hand_on", lambda storage: "the Volume")


def light_frames(storage: LocalFolderStorage, clock: Clock) -> PacedWorkers:
    return PacedWorkers(storage, clock, seconds_a_frame=2.0)


def lines_about(written: str, what: str) -> list[str]:
    return [
        line.split(f"{JOB_ID}: ")[1] for line in written.splitlines() if what in line
    ]


def test_share_of_a_worker_without_a_gpu_is_its_price_at_the_measured_cores() -> None:
    """Asked for 4 cores, used as many again: 8 cores, where it is counted at 20."""
    assert measured_share(EIGHT_CORES) == pytest.approx(SHARE_AT_EIGHT_CORES)
    assert measured_share(EIGHT_CORES) == pytest.approx(0.44, abs=0.01)
    assert measured_share(Cores(400.0, 5000.0)) == 1.0
    assert measured_share(Cores(400.0, 0.0)) == pytest.approx(
        worker_second(None, cores=4.0) / worker_second(None)
    )
    assert measured_share(Cores()) is None
    large = measured_share(EIGHT_CORES, 32768)
    assert large == pytest.approx(
        worker_second(None, 32768, 8.0) / worker_second(None, 32768)
    )
    assert large > SHARE_AT_EIGHT_CORES


def test_workers_without_a_gpu_are_counted_at_the_cores_modal_measured(
    storage: LocalFolderStorage,
    clock: Clock,
    meters: list[CostMeter],
    in_a_volume: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    modal = ModalMeasures(EIGHT_CORES, clock)

    render(storage, light_frames(storage, clock), WITHOUT_A_GPU, cores_measured=modal)

    [meter] = meters
    assert meter.share == pytest.approx(SHARE_AT_EIGHT_CORES)
    until_the_measure_before = meter.taken_off / (1 - SHARE_AT_EIGHT_CORES)
    a_measure_apart = 25 * 4 * worker_second(None)
    assert 0 <= meter.measured_until - until_the_measure_before <= a_measure_apart
    assert 0 <= meter.for_workers - meter.measured_until <= a_measure_apart
    of_the_job_process = JOB_SECOND * clock.now
    assert meter.spent == pytest.approx(
        of_the_job_process + meter.for_workers - meter.taken_off, rel=0.02
    )
    assert meter.spent < 0.55 * (of_the_job_process + meter.for_workers)
    assert lines_about(capsys.readouterr().out, CORES_MEASURED) == [
        "Modal measured a worker container of the job at 8.0 cores, the 4 it asks "
        "for and what its containers used, so a worker counts at that and not at "
        "20 cores"
    ]


def test_workers_of_a_job_with_large_frames_are_counted_at_the_memory_they_ask_for(
    storage: LocalFolderStorage,
    clock: Clock,
    meters: list[CostMeter],
    in_a_volume: None,
) -> None:
    """More memory at the same cores: the cores are a smaller part of the price, so less is taken off."""
    modal = ModalMeasures(EIGHT_CORES, clock)

    render(
        storage,
        light_frames(storage, clock),
        WITHOUT_A_GPU,
        cores_measured=modal,
        frame_size=lambda: (4096, 3072),
    )

    [meter] = meters
    asked_for = chunk_memory_mib((4096, 3072))
    assert asked_for > 12000
    assert meter.share == pytest.approx(measured_share(EIGHT_CORES, asked_for))
    assert meter.share > SHARE_AT_EIGHT_CORES + 0.01


def test_log_says_the_cores_modal_measured_each_time_their_whole_number_changes(
    storage: LocalFolderStorage,
    clock: Clock,
    meters: list[CostMeter],
    in_a_volume: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    class UsedMoreAndMore(ModalMeasures):
        def __call__(self, function: str, since: float, until: float) -> Cores:
            super().__call__(function, since, until)
            used = {1: 40.0, 2: 80.0, 3: 110.0, 4: 2600.0}
            return Cores(400.0, used.get(len(self.asked), 9000.0))

    modal = UsedMoreAndMore(EIGHT_CORES, clock)

    render(storage, light_frames(storage, clock), WITHOUT_A_GPU, cores_measured=modal)

    [meter] = meters
    assert (meter.share, meter.taken_off) == (1.0, 0.0)
    assert lines_about(capsys.readouterr().out, CORES_MEASURED) == [
        "Modal measured a worker container of the job at 4.4 cores, the 4 it asks "
        "for and what its containers used, so a worker counts at that and not at "
        "20 cores",
        "Modal measured a worker container of the job at 4.8 cores, the 4 it asks "
        "for and what its containers used, so a worker counts at that and not at "
        "20 cores",
        "Modal measured a worker container of the job at 20.0 cores, the 4 it asks "
        "for and what its containers used, which is all it may use, so a worker "
        "counts at 20 cores",
    ]


def test_estimate_of_a_job_without_a_gpu_takes_a_worker_at_the_measured_cores(
    storage: LocalFolderStorage,
    clock: Clock,
    in_a_volume: None,
    tmp_path: Any,
) -> None:
    heavier = replace(WITHOUT_A_GPU, frame_end=400)
    at_twenty_cores = PacedWorkers(storage, clock, seconds_a_frame=6.0)
    [as_today] = render(storage, at_twenty_cores, heavier)
    other_clock = Clock()
    elsewhere = LocalFolderStorage(tmp_path / "another job")
    modal = ModalMeasures(EIGHT_CORES, other_clock)
    measured = PacedWorkers(elsewhere, other_clock, seconds_a_frame=6.0)

    [estimate] = render(elsewhere, measured, heavier, cores_measured=modal)

    assert estimate.seconds == as_today.seconds
    of_the_job_process = JOB_SECOND * as_today.seconds
    assert estimate.cost - of_the_job_process == pytest.approx(
        SHARE_AT_EIGHT_CORES * (as_today.cost - of_the_job_process), rel=0.06
    )
    assert estimate.cost < 0.5 * as_today.cost


def test_limit_holds_as_before_until_modal_has_told_what_the_workers_used(
    storage: LocalFolderStorage,
    clock: Clock,
    in_a_volume: None,
    tmp_path: Any,
) -> None:
    """Modal tells nothing of the containers for a minute: the job is stopped when it was before."""
    with_a_limit = replace(WITHOUT_A_GPU, max_cost=0.05)
    with pytest.raises(JobFailedError, match="reached its cost limit"):
        render(
            storage, PacedWorkers(storage, clock, seconds_a_frame=200.0), with_a_limit
        )
    stopped_before_at = clock.now
    assert 20 < stopped_before_at < 60

    def stopped_at(told_from_second: float) -> float:
        other_clock = Clock()
        elsewhere = LocalFolderStorage(tmp_path / f"told from {told_from_second}")
        modal = ModalMeasures(EIGHT_CORES, other_clock, from_second=told_from_second)
        workers = PacedWorkers(elsewhere, other_clock, seconds_a_frame=200.0)
        with pytest.raises(JobFailedError, match="reached its cost limit"):
            render(elsewhere, workers, with_a_limit, cores_measured=modal)
        return other_clock.now

    assert stopped_at(told_from_second=60.0) == stopped_before_at
    assert stopped_at(told_from_second=0.0) > 1.5 * stopped_before_at


def test_job_is_stopped_at_its_limit_when_its_workers_use_every_core_they_may(
    storage: LocalFolderStorage,
    clock: Clock,
    in_a_volume: None,
    tmp_path: Any,
) -> None:
    with_a_limit = replace(WITHOUT_A_GPU, max_cost=0.05)
    with pytest.raises(JobFailedError, match="reached its cost limit"):
        render(
            storage, PacedWorkers(storage, clock, seconds_a_frame=200.0), with_a_limit
        )
    other_clock = Clock()
    elsewhere = LocalFolderStorage(tmp_path / "another job")
    modal = ModalMeasures(Cores(400.0, 1600.0), other_clock)
    workers = PacedWorkers(elsewhere, other_clock, seconds_a_frame=200.0)

    with pytest.raises(JobFailedError, match="reached its cost limit"):
        render(elsewhere, workers, with_a_limit, cores_measured=modal)

    assert other_clock.now == clock.now


@pytest.mark.parametrize(
    ("spec", "volume"),
    [(AT_THE_DEFAULTS, "the Volume"), (WITHOUT_A_GPU, None)],
    ids=["a job with a GPU", "a job whose storage is no Volume"],
)
def test_modal_is_not_asked_for_the_cores_of_workers_that_are_counted_as_before(
    storage: LocalFolderStorage,
    clock: Clock,
    meters: list[CostMeter],
    monkeypatch: pytest.MonkeyPatch,
    spec: Any,
    volume: str | None,
) -> None:
    monkeypatch.setattr(modal_app, "volume_to_hand_on", lambda storage: volume)
    modal = ModalMeasures(EIGHT_CORES, clock)
    job = replace(spec, max_cost=None, frame_end=32)

    render(storage, light_frames(storage, clock), job, cores_measured=modal)

    [meter] = meters
    assert modal.asked == []
    assert (meter.taken_off, meter.share) == (0.0, 1.0)


def test_job_counts_as_before_and_goes_on_when_modal_does_not_tell_the_cores(
    storage: LocalFolderStorage,
    clock: Clock,
    meters: list[CostMeter],
    in_a_volume: None,
    tmp_path: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    render(storage, light_frames(storage, clock), WITHOUT_A_GPU)
    other_clock = Clock()
    elsewhere = LocalFolderStorage(tmp_path / "another job")
    modal = ModalMeasures(PermissionError("not for this function"), other_clock)

    estimates = render(
        elsewhere,
        light_frames(elsewhere, other_clock),
        WITHOUT_A_GPU,
        cores_measured=modal,
    )

    as_today, not_told = meters
    assert len(estimates) == 1
    assert len(modal.asked) > 5
    assert not_told.spent == pytest.approx(as_today.spent, rel=1e-4)
    assert (not_told.taken_off, not_told.share) == (0.0, 1.0)
    assert lines_about(capsys.readouterr().out, CORES_NOT_READ) == [
        f"{CORES_NOT_READ} PermissionError('not for this function')"
    ]


def test_modal_is_asked_for_the_functions_the_job_made_since_it_began_beside_its_rounds(
    storage: LocalFolderStorage, clock: Clock, in_a_volume: None
) -> None:
    modal = ModalMeasures(EIGHT_CORES, clock)
    done_beside: list[int] = []

    def beside(work: Callable[[], object]) -> None:
        before = len(modal.asked)
        work()
        done_beside.append(len(modal.asked) - before)

    render(
        storage,
        light_frames(storage, clock),
        WITHOUT_A_GPU,
        cores_measured=modal,
        beside=beside,
        count=CountOfAJob({}, JOB_ID, now=lambda: NOW + clock.now),
    )

    assert {function for function, _, _ in modal.asked} == {"fu-in-regions"}
    assert {since for _, since, _ in modal.asked} == {NOW}
    assert [until for _, _, until in modal.asked] == [NOW + at for at in modal.asked_at]
    assert sum(done_beside) == len(modal.asked) > 5
    gaps = [later - sooner for sooner, later in pairwise(modal.asked_at)]
    assert all(10 <= gap <= 12 for gap in gaps)


def test_job_process_that_is_started_again_goes_on_with_what_modal_had_taken_off(
    storage: LocalFolderStorage,
    clock: Clock,
    meters: list[CostMeter],
    in_a_volume: None,
) -> None:
    """The second start asks Modal from when the job first began, and takes off no more at its start."""
    two_workers = 2 * worker_second(None)
    before = Kept(
        at=NOW - 10.0,
        seconds=50.0,
        meter={
            "spent": 0.02,
            "seconds_outside": 15.0,
            "containers": 2,
            "containers_a_second": two_workers,
            "worker_seconds": 80.0,
            "for_workers": 0.03,
            "measured_until": 0.025,
            "taken_off": 0.014,
            "share": 0.44,
        },
        calls=("fc-before-1", "fc-before-2"),
        calls_a_second=two_workers,
    )
    counts: dict[str, str] = {JOB_ID: before.to_json()}
    seen_at_the_first_ask: list[tuple[float, float, float, float]] = []

    class AtItsStart(ModalMeasures):
        def __call__(self, function: str, since: float, until: float) -> Cores:
            [meter] = meters
            if not self.asked:
                seen_at_the_first_ask.append(
                    (
                        meter.taken_off,
                        meter.measured_until,
                        meter.for_workers,
                        meter.spent,
                    )
                )
            return super().__call__(function, since, until)

    modal = AtItsStart(EIGHT_CORES, clock)

    render(
        storage,
        light_frames(storage, clock),
        replace(WITHOUT_A_GPU, frame_end=32),
        cores_measured=modal,
        count=CountOfAJob(counts, JOB_ID, now=lambda: NOW + clock.now),
    )

    [(taken_off, measured_until, for_workers, spent)] = seen_at_the_first_ask
    assert (taken_off, measured_until) == (0.014, 0.025)
    assert for_workers == pytest.approx(0.03 + 10 * two_workers)
    assert spent == pytest.approx(0.02 + 10 * (JOB_SECOND + two_workers), rel=0.01)
    assert {since for _, since, _ in modal.asked} == {NOW - 60.0}
    [meter] = meters
    until_the_measure_before = meter.taken_off / (1 - SHARE_AT_EIGHT_CORES)
    assert for_workers < until_the_measure_before < meter.measured_until


def test_job_process_hands_on_what_tells_the_cores_of_its_workers(
    storage: LocalFolderStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    given: list[dict[str, Any]] = []

    def rendered(*arguments: Any, **settings: Any) -> list[object]:
        given.append(settings)
        raise JobFailedError("seen")

    monkeypatch.setattr(modal_app, "render_on_workers", rendered)
    modal = ModalMeasures(EIGHT_CORES, Clock())
    storage.put(f"jobs/{JOB_ID}/job.json", WITHOUT_A_GPU.to_json().encode())
    storage.put(f"jobs/{JOB_ID}/open", b"")

    run_job_on_workers(storage, JOB_ID, None, cores_measured=modal)

    assert [settings["cores_measured"] for settings in given] == [modal]
