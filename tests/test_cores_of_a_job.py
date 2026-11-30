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
from berd.backends.worker_cores import (
    CORES_NOT_READ,
    SETTLED_SECONDS,
    Cores,
    MeasuredCores,
    Minute,
)

__all__ = ["clock", "looks_every_round", "storage"]

NOW = 1_796_061_600.0
EIGHT_CORES = Cores(asked_for=400.0, used=400.0)
FOUR_USED = 4.0
SHARE_AT_EIGHT_CORES = worker_second(None, cores=8.0) / worker_second(None)


class ModalMeasures:
    """Stands in for Modal's measure of the worker functions of a job.

    It has seen `containers` containers since the job process began, each
    asking for 4 cores and using `used` cores, and is `behind` seconds behind.
    Before `from_second` it tells of none. It answers minute by minute. The
    containers lived `lived_before` seconds before this job process began.
    """

    def __init__(
        self,
        used: float | Exception,
        clock: Clock,
        containers: int = 4,
        behind: float = 0.0,
        from_second: float = 0.0,
        lived_before: float = 0.0,
    ) -> None:
        self.used = used
        self.clock = clock
        self.containers = containers
        self.behind = behind
        self.from_second = from_second
        self.lived_before = lived_before
        self.asked: list[tuple[str, float, float]] = []
        self.asked_at: list[float] = []

    def used_in(self, minute: Minute, lived: float) -> float:
        """The core-seconds the containers used in a minute they lived so many seconds of."""
        assert not isinstance(self.used, Exception)
        return self.used * lived

    def __call__(
        self, function: str, since: float, until: float
    ) -> dict[Minute, Cores]:
        self.asked.append((function, since, until))
        self.asked_at.append(self.clock.now)
        if isinstance(self.used, Exception):
            raise self.used
        if self.clock.now < self.from_second:
            return {}
        began = until - self.clock.now - self.lived_before
        seen_until = until - self.behind
        told = {}
        for start in range(int(since - since % 60), int(until) + 1, 60):
            minute = Minute(float(start), start + 60.0)
            lived = self.containers * max(
                0.0, min(minute.ended, seen_until) - max(minute.began, began)
            )
            told[minute] = Cores(4.0 * lived, self.used_in(minute, lived))
        return told


def on_the_day(clock: Clock, second: float = 0.0) -> CountOfAJob:
    """The count of a job whose process began so many seconds into a minute of the day."""
    return CountOfAJob({}, JOB_ID, now=lambda: NOW + second + clock.now)


def at_full_price(given: Cores) -> float:
    """The seconds of containers an answer tells of, at the price a worker is counted at."""
    return given.asked_for / 4.0 * worker_second(None)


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
def given(monkeypatch: pytest.MonkeyPatch) -> list[Cores]:
    """What the job process was given of Modal's measure, answer by answer."""
    answers: list[Cores] = []

    class Seen(MeasuredCores):
        def look(self, functions: Any) -> Cores | None:
            answer = super().look(functions)
            if answer is not None:
                answers.append(answer)
            return answer

    monkeypatch.setattr(modal_app, "MeasuredCores", Seen)
    return answers


@pytest.fixture
def in_a_volume(monkeypatch: pytest.MonkeyPatch) -> None:
    """The workers of the job are a function of its own, as in a Modal Volume."""
    monkeypatch.setattr(modal_app, "volume_to_hand_on", lambda storage: "the Volume")


def light_frames(storage: LocalFolderStorage, clock: Clock) -> PacedWorkers:
    return PacedWorkers(storage, clock, seconds_a_frame=2.0)


def ten_minutes(storage: LocalFolderStorage, clock: Clock) -> PacedWorkers:
    """Workers that take about ten minutes for the job, four at a time."""
    return PacedWorkers(storage, clock, seconds_a_frame=14.0)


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


def test_workers_without_a_gpu_are_counted_at_the_cores_modal_measured_for_the_minutes_that_are_settled(
    storage: LocalFolderStorage,
    clock: Clock,
    meters: list[CostMeter],
    given: list[Cores],
    in_a_volume: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Four containers that each use as many cores as they ask for: 8 cores, where they count at 20."""
    modal = ModalMeasures(FOUR_USED, clock)

    render(
        storage,
        ten_minutes(storage, clock),
        WITHOUT_A_GPU,
        cores_measured=modal,
        count=on_the_day(clock),
    )

    [meter] = meters
    told = at_full_price(given[-1])
    of_the_job_process = JOB_SECOND * clock.now
    assert 600 < clock.now < 660
    assert meter.share == pytest.approx(SHARE_AT_EIGHT_CORES)
    assert 0.7 * meter.for_workers < told < 0.8 * meter.for_workers
    assert meter.taken_off == pytest.approx((1 - SHARE_AT_EIGHT_CORES) * told)
    assert meter.spent == pytest.approx(
        of_the_job_process + meter.for_workers - meter.taken_off, rel=0.02
    )
    assert meter.spent < 0.65 * (of_the_job_process + meter.for_workers)
    assert lines_about(capsys.readouterr().out, CORES_MEASURED) == [
        "Modal measured a worker container of the job at 8.0 cores, the 4 it asks "
        "for and what its containers used, so a worker counts at that and not at "
        "20 cores, for the minutes that ended a minute ago or more"
    ]


def test_only_whole_minutes_that_ended_a_minute_ago_are_counted_at_the_measured_cores(
    storage: LocalFolderStorage,
    clock: Clock,
    meters: list[CostMeter],
    given: list[Cores],
    in_a_volume: None,
) -> None:
    """Every answer tells of the minutes that had ended 60 seconds before it was asked for, and no second more."""
    modal = ModalMeasures(FOUR_USED, clock)
    assert SETTLED_SECONDS == 60

    render(
        storage,
        ten_minutes(storage, clock),
        WITHOUT_A_GPU,
        cores_measured=modal,
        count=on_the_day(clock, second=20.0),
    )

    minutes_settled = [(20.0 + asked) // 60 - 1 for asked in modal.asked_at]
    container_seconds = [
        4 * max(0.0, 60 * minutes - 20.0) for minutes in minutes_settled
    ]
    assert [answer.asked_for / 4.0 for answer in given] == container_seconds[
        : len(given)
    ]
    assert len(given) >= len(modal.asked_at) - 1
    [meter] = meters
    not_at_the_measure = meter.for_workers - at_full_price(given[-1])
    assert not_at_the_measure > 4 * 60 * worker_second(None)


def test_job_of_a_minute_or_two_is_counted_at_twenty_cores_as_before(
    storage: LocalFolderStorage,
    clock: Clock,
    meters: list[CostMeter],
    given: list[Cores],
    in_a_volume: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The job ends before a minute of it is settled, so nothing comes off its count."""
    modal = ModalMeasures(FOUR_USED, clock)

    render(
        storage,
        light_frames(storage, clock),
        replace(WITHOUT_A_GPU, frame_end=48),
        cores_measured=modal,
        count=on_the_day(clock, second=1.0),
    )

    [meter] = meters
    assert 60 < clock.now < 119
    assert len(modal.asked) > 5
    assert set(given) == {Cores()}
    assert (meter.taken_off, meter.share) == (0.0, 1.0)
    assert lines_about(capsys.readouterr().out, CORES_MEASURED) == []


class ToldLate(ModalMeasures):
    """Modal tells the cores used in a minute only when the minute ended `late` seconds ago: before, half of them."""

    late = 0.0

    def __call__(
        self, function: str, since: float, until: float
    ) -> dict[Minute, Cores]:
        return {
            minute: cores
            if minute.ended + self.late <= until
            else Cores(cores.asked_for, cores.used / 2)
            for minute, cores in super().__call__(function, since, until).items()
        }


def test_job_that_ends_right_after_a_low_answer_ends_no_lower_than_its_bill(
    storage: LocalFolderStorage,
    clock: Clock,
    meters: list[CostMeter],
    given: list[Cores],
    in_a_volume: None,
) -> None:
    """Twelve cores busy in every container, and of a minute's last 50 seconds Modal tells half of them."""
    modal = ToldLate(12.0, clock)
    modal.late = 50.0

    render(
        storage,
        ten_minutes(storage, clock),
        WITHOUT_A_GPU,
        cores_measured=modal,
        count=on_the_day(clock, second=45.0),
    )

    [meter] = meters
    billed_at_twelve_cores = worker_second(None, cores=12.0) / worker_second(None)
    assert given[-1].asked_for > 0
    assert meter.share == pytest.approx(
        worker_second(None, cores=16.0) / worker_second(None)
    )
    assert all(
        answer.used == 3.0 * answer.asked_for for answer in given if answer.asked_for
    )
    assert (
        meter.for_workers - meter.taken_off > billed_at_twelve_cores * meter.for_workers
    )


def test_count_does_not_fall_when_an_answer_is_lower_than_the_one_before_or_has_nothing(
    storage: LocalFolderStorage,
    clock: Clock,
    meters: list[CostMeter],
    given: list[Cores],
    in_a_volume: None,
) -> None:
    """Every third answer of Modal has nothing, and every third tells half of every minute."""

    class Unsteady(ModalMeasures):
        def __call__(
            self, function: str, since: float, until: float
        ) -> dict[Minute, Cores]:
            told = super().__call__(function, since, until)
            if len(self.asked) % 3 == 1:
                return {}
            if len(self.asked) % 3 == 2:
                return {
                    minute: Cores(cores.asked_for / 2, cores.used / 2)
                    for minute, cores in told.items()
                }
            return told

    steady_clock = Clock()
    steady = ModalMeasures(FOUR_USED, steady_clock)
    elsewhere = LocalFolderStorage(storage.root.parent / "another job")
    render(
        elsewhere,
        ten_minutes(elsewhere, steady_clock),
        WITHOUT_A_GPU,
        cores_measured=steady,
        count=on_the_day(steady_clock),
    )
    as_told_steadily = list(given)
    del given[:]

    render(
        storage,
        ten_minutes(storage, clock),
        WITHOUT_A_GPU,
        cores_measured=Unsteady(FOUR_USED, clock),
        count=on_the_day(clock),
    )

    assert all(
        later.asked_for >= sooner.asked_for and later.used >= sooner.used
        for sooner, later in pairwise(given)
    )
    a_minute_of_four_containers = Cores(4 * 4 * 60.0, 4 * 4 * 60.0)
    assert set(given) <= set(as_told_steadily)
    assert as_told_steadily[-1] in (
        given[-1],
        given[-1] + a_minute_of_four_containers,
    )
    steadily, unsteadily = meters
    assert 0.85 * steadily.taken_off < unsteadily.taken_off <= steadily.taken_off


def test_minute_whose_cores_used_rise_long_after_it_ended_is_counted_at_what_they_rose_to(
    storage: LocalFolderStorage,
    clock: Clock,
    meters: list[CostMeter],
    given: list[Cores],
    in_a_volume: None,
) -> None:
    """Modal tells half of a minute's cores used until it ended five minutes ago, then all of them."""
    modal = ToldLate(8.0, clock)
    modal.late = 300.0

    render(
        storage,
        ten_minutes(storage, clock),
        WITHOUT_A_GPU,
        cores_measured=modal,
        count=on_the_day(clock),
    )

    [meter] = meters
    last = given[-1]
    told_by_half = 4 * 4 * 60.0
    told_whole = last.asked_for / 4.0 - told_by_half
    assert told_whole >= 4 * 4 * 60.0
    assert last.used == pytest.approx(8.0 * told_whole + 4.0 * told_by_half)
    assert meter.share == pytest.approx(measured_share(last))
    assert (
        worker_second(None, cores=8.0)
        < meter.share * worker_second(None)
        < worker_second(None, cores=12.0)
    )


def test_seconds_modal_has_not_told_of_yet_stay_counted_at_twenty_cores(
    storage: LocalFolderStorage,
    clock: Clock,
    meters: list[CostMeter],
    given: list[Cores],
    in_a_volume: None,
) -> None:
    """Modal is three minutes behind: the job ends with its last four minutes or so at 20 cores."""
    modal = ModalMeasures(FOUR_USED, clock, behind=180.0)

    render(
        storage,
        ten_minutes(storage, clock),
        WITHOUT_A_GPU,
        cores_measured=modal,
        count=on_the_day(clock),
    )

    [meter] = meters
    told = at_full_price(given[-1])
    not_told_of = meter.for_workers - told
    assert not_told_of > 4 * 180 * worker_second(None)
    assert told > 4 * 240 * worker_second(None)
    assert meter.taken_off == pytest.approx((1 - SHARE_AT_EIGHT_CORES) * told)


def test_containers_modal_saw_for_longer_than_the_job_process_counted_count_for_what_modal_saw(
    storage: LocalFolderStorage,
    clock: Clock,
    meters: list[CostMeter],
    given: list[Cores],
    in_a_volume: None,
) -> None:
    """Modal saw eight containers for the whole job, more seconds than the job process counted."""
    modal = ModalMeasures(FOUR_USED, clock, containers=8)

    render(
        storage,
        ten_minutes(storage, clock),
        WITHOUT_A_GPU,
        cores_measured=modal,
        count=on_the_day(clock),
    )

    [meter] = meters
    seen_by_modal = at_full_price(given[-1])
    counted = meter.for_workers - meter.taken_off
    after_the_last_answer = 4 * 12 * worker_second(None)
    assert seen_by_modal > 1.4 * meter.for_workers
    assert counted >= SHARE_AT_EIGHT_CORES * seen_by_modal
    assert counted < SHARE_AT_EIGHT_CORES * seen_by_modal + after_the_last_answer
    assert counted > 1.4 * SHARE_AT_EIGHT_CORES * meter.for_workers


def test_count_goes_above_twenty_cores_a_worker_where_modal_saw_that_much_more(
    storage: LocalFolderStorage,
    clock: Clock,
    meters: list[CostMeter],
    in_a_volume: None,
) -> None:
    """Twelve containers that keep every core busy, where four workers were counted."""
    modal = ModalMeasures(16.0, clock, containers=12)

    render(
        storage,
        ten_minutes(storage, clock),
        WITHOUT_A_GPU,
        cores_measured=modal,
        count=on_the_day(clock),
    )

    [meter] = meters
    assert meter.share == 1.0
    assert meter.taken_off < 0
    assert meter.spent > 2 * (JOB_SECOND * clock.now + meter.for_workers)


def test_workers_of_a_job_with_large_frames_are_counted_at_the_memory_they_ask_for(
    storage: LocalFolderStorage,
    clock: Clock,
    meters: list[CostMeter],
    in_a_volume: None,
) -> None:
    """More memory at the same cores: the cores are a smaller part of the price, so less is taken off."""
    modal = ModalMeasures(FOUR_USED, clock)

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
    class UsedMoreEachMinute(ModalMeasures):
        def used_in(self, minute: Minute, lived: float) -> float:
            cores = {0: 0.4, 1: 1.2}.get(int(minute.began - NOW) // 60, 90.0)
            return cores * lived

    modal = UsedMoreEachMinute(FOUR_USED, clock)

    render(
        storage,
        ten_minutes(storage, clock),
        WITHOUT_A_GPU,
        cores_measured=modal,
        count=on_the_day(clock),
    )

    [meter] = meters
    assert (meter.share, meter.taken_off) == (1.0, 0.0)
    assert lines_about(capsys.readouterr().out, CORES_MEASURED) == [
        "Modal measured a worker container of the job at 4.4 cores, the 4 it asks "
        "for and what its containers used, so a worker counts at that and not at "
        "20 cores, for the minutes that ended a minute ago or more",
        "Modal measured a worker container of the job at 4.8 cores, the 4 it asks "
        "for and what its containers used, so a worker counts at that and not at "
        "20 cores, for the minutes that ended a minute ago or more",
        "Modal measured a worker container of the job at 20.0 cores, the 4 it asks "
        "for and what its containers used, which is all it may use, so a worker "
        "counts at 20 cores",
    ]


def test_estimate_of_a_job_without_a_gpu_takes_a_worker_at_twenty_cores_as_before(
    storage: LocalFolderStorage,
    clock: Clock,
    meters: list[CostMeter],
    in_a_volume: None,
    tmp_path: Any,
) -> None:
    """Blender takes three minutes to start, so two minutes are settled when the estimate is made."""
    heavier = replace(WITHOUT_A_GPU, frame_end=400)
    at_twenty_cores = PacedWorkers(
        storage, clock, seconds_a_frame=6.0, before_the_first_frame=180.0
    )
    [as_today] = render(storage, at_twenty_cores, heavier)
    other_clock = Clock()
    elsewhere = LocalFolderStorage(tmp_path / "another job")
    taken_off: list[float] = []

    class SeesTheMeter(ModalMeasures):
        def __call__(
            self, function: str, since: float, until: float
        ) -> dict[Minute, Cores]:
            taken_off.append(meters[1].taken_off)
            return super().__call__(function, since, until)

    modal = SeesTheMeter(FOUR_USED, other_clock)
    measured = PacedWorkers(
        elsewhere, other_clock, seconds_a_frame=6.0, before_the_first_frame=180.0
    )

    [estimate] = render(
        elsewhere,
        measured,
        heavier,
        cores_measured=modal,
        count=on_the_day(other_clock),
    )

    less = as_today.cost - estimate.cost
    assert estimate.seconds == as_today.seconds
    assert less > 4 * 100 * (1 - SHARE_AT_EIGHT_CORES) * worker_second(None)
    assert less < 0.1 * as_today.cost
    assert any(less == pytest.approx(so_much, abs=0.0001) for so_much in taken_off)


def test_limit_holds_in_the_first_minutes_of_a_job_as_before(
    storage: LocalFolderStorage,
    clock: Clock,
    in_a_volume: None,
    tmp_path: Any,
) -> None:
    """A job that reaches its limit before a minute is settled is stopped when it was before."""
    with_a_limit = replace(WITHOUT_A_GPU, max_cost=0.05)
    with pytest.raises(JobFailedError, match="reached its cost limit"):
        render(
            storage, PacedWorkers(storage, clock, seconds_a_frame=200.0), with_a_limit
        )
    other_clock = Clock()
    elsewhere = LocalFolderStorage(tmp_path / "another job")
    modal = ModalMeasures(0.0, other_clock)
    workers = PacedWorkers(elsewhere, other_clock, seconds_a_frame=200.0)

    with pytest.raises(JobFailedError, match="reached its cost limit"):
        render(
            elsewhere,
            workers,
            with_a_limit,
            cores_measured=modal,
            count=on_the_day(other_clock),
        )

    assert 20 < clock.now < 60
    assert len(modal.asked) >= 2
    assert other_clock.now == clock.now


def stopped_at_its_limit(folder: Any, used: float | None, max_cost: float) -> float:
    """When a job of slow frames is stopped at its limit; `used` are the cores Modal measured for it."""
    clock = Clock()
    storage = LocalFolderStorage(folder)
    workers = PacedWorkers(storage, clock, seconds_a_frame=2000.0)
    measured = (
        {
            "cores_measured": ModalMeasures(used, clock, containers=1),
            "count": on_the_day(clock),
        }
        if used is not None
        else {}
    )
    with pytest.raises(JobFailedError, match="reached its cost limit"):
        render(storage, workers, replace(WITHOUT_A_GPU, max_cost=max_cost), **measured)
    return clock.now


def test_job_of_many_minutes_is_stopped_at_its_limit_later_where_its_workers_use_few_cores(
    in_a_volume: None, meters: list[CostMeter], tmp_path: Any
) -> None:
    """No frame comes, so the job goes on with one worker; at 8 cores for its settled minutes the limit is reached later."""
    as_before = stopped_at_its_limit(tmp_path / "as before", None, max_cost=0.5)
    with_the_measure = stopped_at_its_limit(tmp_path / "measured", 4.0, 0.5)
    measured = meters[-1]

    assert 900 < as_before < 1100
    assert with_the_measure > 1.3 * as_before
    assert measured.spent >= 0.5
    assert measured.taken_off > 0.1


def test_job_is_stopped_at_its_limit_as_before_when_its_workers_use_every_core_they_may(
    in_a_volume: None, meters: list[CostMeter], tmp_path: Any
) -> None:
    as_before = stopped_at_its_limit(tmp_path / "as before", None, max_cost=0.5)
    with_the_measure = stopped_at_its_limit(tmp_path / "measured", 16.0, 0.5)

    assert with_the_measure == as_before
    assert (meters[-1].taken_off, meters[-1].share) == (0.0, 1.0)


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
    modal = ModalMeasures(FOUR_USED, clock)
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
    modal = ModalMeasures(FOUR_USED, clock)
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
    given: list[Cores],
    in_a_volume: None,
) -> None:
    """The second start takes nothing more off until Modal answers it, and asks from when the job first began."""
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
            "taken_off": 0.014,
            "share": 0.44,
        },
        calls=("fc-before-1", "fc-before-2"),
        calls_a_second=two_workers,
    )
    counts: dict[str, str] = {JOB_ID: before.to_json()}
    seen_at_the_first_ask: list[tuple[float, float, float, float]] = []
    seen_until_modal_told_of_a_minute: set[tuple[float, float]] = set()

    class AtItsStart(ModalMeasures):
        def __call__(
            self, function: str, since: float, until: float
        ) -> dict[Minute, Cores]:
            [meter] = meters
            if not self.asked:
                seen_at_the_first_ask.append(
                    (meter.taken_off, meter.share, meter.for_workers, meter.spent)
                )
            if not any(answer.asked_for for answer in given):
                seen_until_modal_told_of_a_minute.add((meter.taken_off, meter.share))
            return super().__call__(function, since, until)

    modal = AtItsStart(FOUR_USED, clock, lived_before=60.0)

    render(
        storage,
        ten_minutes(storage, clock),
        WITHOUT_A_GPU,
        cores_measured=modal,
        count=CountOfAJob(counts, JOB_ID, now=lambda: NOW + clock.now),
    )

    [(taken_off, share, for_workers, spent)] = seen_at_the_first_ask
    assert (taken_off, share) == (0.014, 0.44)
    assert for_workers == pytest.approx(0.03 + 10 * two_workers)
    assert spent == pytest.approx(0.02 + 10 * (JOB_SECOND + two_workers), rel=0.01)
    assert seen_until_modal_told_of_a_minute == {(0.014, 0.44)}
    assert {since for _, since, _ in modal.asked} == {NOW - 60.0}
    assert given[0] == Cores()
    assert Cores(4 * 4 * 60.0, 4 * 4 * 60.0) in given
    [meter] = meters
    told = at_full_price(given[-1])
    assert meter.share == pytest.approx(SHARE_AT_EIGHT_CORES)
    assert meter.taken_off == pytest.approx(
        (1 - SHARE_AT_EIGHT_CORES) * min(told, meter.for_workers)
    )


def test_job_process_hands_on_what_tells_the_cores_of_its_workers(
    storage: LocalFolderStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    given: list[dict[str, Any]] = []

    def rendered(*arguments: Any, **settings: Any) -> list[object]:
        given.append(settings)
        raise JobFailedError("seen")

    monkeypatch.setattr(modal_app, "render_on_workers", rendered)
    modal = ModalMeasures(FOUR_USED, Clock())
    storage.put(f"jobs/{JOB_ID}/job.json", WITHOUT_A_GPU.to_json().encode())
    storage.put(f"jobs/{JOB_ID}/open", b"")

    run_job_on_workers(storage, JOB_ID, None, cores_measured=modal)

    assert [settings["cores_measured"] for settings in given] == [modal]
