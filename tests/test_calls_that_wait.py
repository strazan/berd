"""A call that is out and has no container holds the start and the stay of one against the cost limit."""

from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest
from tests import test_next_card as cards
from tests.test_next_card import FAST, NEVER, SLOW, KeepsEveryCount, WorkersWithCards
from tests.test_starts_by_modal import (
    AGAIN,
    FOUR_WORKERS,
    HONEST,
    NO_MARK,
    PRICE,
    Call,
    Clock,
    Mark,
    Workers,
    rendered,
    stopped_at,
    storage,
)

from berd.backends import chunk_calls, chunk_start, modal_app, modal_containers
from berd.backends.cost_limit import (
    LEFT_ALONE_SECONDS,
    STOPPED_SECONDS,
    CostMeter,
    of_its_own_container,
    outside_chunks,
)
from berd.backends.job_count import CountOfAJob, Kept
from berd.backends.job_process import JobCancelledError, JobFailedError
from berd.backends.modal_app import JOB_SECOND, worker_second
from berd.backends.modal_starts import LATER_LOOK_SECONDS, ListedStart
from berd.core.job import Chunk
from berd.core.local_storage import LocalFolderStorage
from berd.core.storage import LinkInTheWayError

__all__ = ["storage"]

OF_A_CONTAINER = LEFT_ALONE_SECONDS * PRICE
ITS_OWN_CONTAINER = of_its_own_container(JOB_SECOND)
NOW = 1_796_126_400.0


@dataclass(frozen=True)
class Round:
    """What the cost meter of a job had counted and held after a round of its job process."""

    at: float
    spent: float
    held: float
    waiting: int
    waiting_a_second: float
    containers: int

    @property
    def counted_and_held(self) -> float:
        return self.spent + self.held


@dataclass
class Watched:
    """The cost meter of each job that is rendered, and what the last one said round by round."""

    meters: list[CostMeter] = field(default_factory=list)
    rounds: list[Round] = field(default_factory=list)

    @property
    def meter(self) -> CostMeter:
        return self.meters[-1]

    def between(self, after: float, before: float) -> list[Round]:
        found = [told for told in self.rounds if after < told.at < before]
        assert found
        return found

    @property
    def seconds_counted(self) -> float:
        return self.rounds[-1].at - self.rounds[0].at


@pytest.fixture
def watched(monkeypatch: pytest.MonkeyPatch) -> Watched:
    seen = Watched()

    class IsWatched(CostMeter):
        def __init__(self, *given: Any, **named: Any) -> None:
            super().__init__(*given, **named)
            seen.meters.append(self)
            seen.rounds = []

        def count(self, workers: int, workers_a_second: float | None = None) -> None:
            try:
                super().count(workers, workers_a_second)
            finally:
                seen.rounds.append(
                    Round(
                        self.clock(),
                        self.spent,
                        self.held,
                        self.waiting,
                        self.waiting_a_second,
                        self.containers,
                    )
                )

    monkeypatch.setattr(modal_app, "CostMeter", IsWatched)
    return seen


@pytest.fixture(autouse=True)
def rounds_without_a_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chunk_calls, "POLL_SECONDS", 0)


def test_call_that_is_out_holds_the_start_and_stay_of_a_container_until_modal_names_one_for_it(
    storage: LocalFolderStorage, watched: Watched
) -> None:
    workers = Workers(Clock(), come_after=20.0, mark=NO_MARK, list_lags=5.0)

    rendered(storage, workers)

    for told in watched.between(0, 20):
        assert (told.waiting, told.containers) == (4, 0)
        assert told.held == pytest.approx(4 * OF_A_CONTAINER)
        counted = told.at - watched.rounds[0].at
        assert told.spent == pytest.approx(ITS_OWN_CONTAINER + counted * JOB_SECOND)
    for told in watched.between(32, 139):
        assert (told.waiting, told.held, told.containers) == (0, 0.0, 4)
    for told in watched.between(0, 139):
        assert told.waiting + told.containers == 4
    for sooner, later in zip(watched.rounds, watched.rounds[1:], strict=False):
        assert later.counted_and_held >= sooner.counted_and_held
    assert (watched.meter.waiting, watched.meter.containers) == (0, 4)


def test_call_that_a_container_already_counted_takes_holds_nothing_more_and_counts_none(
    storage: LocalFolderStorage, watched: Watched
) -> None:
    workers = Workers(Clock(), containers=2, mark=NO_MARK, list_lags=5.0)

    rendered(storage, workers)

    for told in watched.between(16, 124):
        assert (told.waiting, told.containers) == (2, 2)
        assert told.held == pytest.approx(2 * OF_A_CONTAINER)
    for told in watched.between(125 + 5 + LATER_LOOK_SECONDS, 240):
        assert (told.waiting, told.held, told.containers) == (0, 0.0, 2)
    meter = watched.meter
    assert meter.containers == 2
    assert meter.spent == pytest.approx(
        ITS_OWN_CONTAINER
        + 2 * OF_A_CONTAINER
        + meter.worker_seconds * PRICE
        + watched.seconds_counted * JOB_SECOND
    )


def test_call_whose_mark_has_put_a_new_container_into_the_count_holds_nothing_more(
    storage: LocalFolderStorage, watched: Watched
) -> None:
    workers = Workers(Clock(), mark=HONEST, list_lags=40.0)

    rendered(storage, workers)

    assert watched.between(0, 5)[-1].waiting == 4
    for told in watched.between(8, 44):
        assert (told.waiting, told.held, told.containers) == (0, 0.0, 4)
    for told in watched.between(0, 124):
        assert told.waiting + told.containers == 4
    assert watched.meter.containers == 4


def test_mark_that_names_a_container_already_counted_counts_nothing_and_leaves_the_hold(
    storage: LocalFolderStorage, watched: Watched
) -> None:
    workers = Workers(Clock(), mark=HONEST, list_lags=40.0)
    workers.all_name_the_first_container = True

    rendered(storage, workers)

    for told in watched.between(8, 44):
        assert (told.waiting, told.containers) == (3, 1)
        assert told.held == pytest.approx(3 * OF_A_CONTAINER)
    for told in watched.between(51, 124):
        assert (told.waiting, told.containers) == (0, 4)


class MarksCallsThatWait(Workers):
    """Workers of which one writes a start for every call of its job, also for those no container has.

    Each such start names the first container, or with `made_up` a container
    of its own that there is not.
    """

    made_up = False

    def marked(self) -> dict[Chunk, tuple[Call, float]]:
        marks = super().marked()
        if self.clock.now >= self.come_after:
            for call in self.calls:
                if call.took is None:
                    marks[call.chunk] = (call, 0.0)
        return marks

    def container_named(self, chunk: Chunk) -> str | None:
        if chunk not in self.marked():
            return None
        call = self.marked()[chunk][0]
        if call.took is not None:
            return f"container {call.container}"
        return f"made up for {call.object_id}" if self.made_up else "container 0"


def test_start_written_for_a_call_that_waits_leaves_its_hold_where_it_names_a_counted_container(
    storage: LocalFolderStorage, watched: Watched
) -> None:
    workers = MarksCallsThatWait(Clock(), containers=2, list_lags=9.0)

    rendered(storage, workers)

    for told in watched.between(20, 124):
        assert (told.waiting, told.containers) == (2, 2)


def test_start_written_for_a_call_that_waits_counts_the_container_it_makes_up_in_place_of_the_hold(
    storage: LocalFolderStorage, watched: Watched
) -> None:
    workers = MarksCallsThatWait(Clock(), containers=2, list_lags=9.0)
    workers.made_up = True

    rendered(storage, workers)

    for told in watched.between(20, 124):
        assert (told.waiting, told.containers) == (0, 4)
    assert watched.meter.containers == 4


def with_marks(kind: str, clock: Clock, **of_the_workers: Any) -> Workers:
    """Workers that write their starts in one of the ways a scene could make them."""
    if kind == "for calls that wait, naming a counted container":
        return MarksCallsThatWait(clock, **of_the_workers)
    if kind == "for calls that wait, naming containers that are not there":
        made_up = MarksCallsThatWait(clock, **of_the_workers)
        made_up.made_up = True
        return made_up
    marks = {
        "honest": HONEST,
        "late": Mark(after=7.0),
        "again and again": AGAIN,
        "all naming one container": HONEST,
    }
    workers = Workers(clock, mark=marks[kind], **of_the_workers)
    workers.all_name_the_first_container = kind == "all naming one container"
    return workers


@pytest.mark.parametrize(
    "kind",
    [
        "honest",
        "late",
        "again and again",
        "all naming one container",
        "for calls that wait, naming a counted container",
        "for calls that wait, naming containers that are not there",
    ],
)
@pytest.mark.parametrize("list_lags", [0.0, 9.0, 40.0])
def test_what_is_counted_and_held_together_is_never_less_for_anything_a_worker_wrote(
    storage: LocalFolderStorage,
    tmp_path: Path,
    watched: Watched,
    kind: str,
    list_lags: float,
) -> None:
    of_the_workers = {"containers": 2, "list_lags": list_lags}
    rendered(storage, Workers(Clock(), mark=NO_MARK, **of_the_workers))
    by_modal_alone = watched.rounds
    elsewhere = LocalFolderStorage(tmp_path / "with marks")

    rendered(elsewhere, with_marks(kind, Clock(), **of_the_workers))

    assert len(by_modal_alone) > 200
    for without, with_them in zip(by_modal_alone, watched.rounds, strict=True):
        assert with_them.at == without.at
        assert with_them.counted_and_held >= without.counted_and_held - 1e-12


def test_job_that_is_ended_while_calls_wait_counts_a_container_for_each_of_them(
    storage: LocalFolderStorage, watched: Watched
) -> None:
    workers = Workers(Clock(), containers=2, mark=NO_MARK, list_lags=5.0)

    def is_cancelled_after_half_a_minute() -> None:
        if workers.clock.now >= 30:
            raise JobCancelledError

    with pytest.raises(JobCancelledError):
        rendered(storage, workers, look_for_the_end=is_cancelled_after_half_a_minute)

    at_the_end, meter = watched.rounds[-1], watched.meter
    assert (at_the_end.waiting, at_the_end.containers) == (2, 2)
    assert meter.spent == pytest.approx(at_the_end.spent + 2 * OF_A_CONTAINER)
    assert meter.spent + meter.held == pytest.approx(at_the_end.counted_and_held)
    assert (meter.containers, meter.waiting, meter.held) == (4, 0, 0.0)
    assert meter.containers_a_second == pytest.approx(4 * PRICE)
    assert all(call.cancelled for call in workers.calls)


def test_job_that_ends_before_its_first_count_counts_a_container_for_each_call_it_made(
    storage: LocalFolderStorage, watched: Watched
) -> None:
    workers = Workers(Clock(), mark=NO_MARK)

    def a_link_is_in_the_way(chunks: object) -> None:
        raise LinkInTheWayError("a link")

    with pytest.raises(JobFailedError, match="holds a link"):
        rendered(storage, workers, called=a_link_is_in_the_way)

    meter = watched.meter
    assert watched.rounds == []
    assert len(workers.calls) == 4
    assert (meter.containers, meter.waiting) == (4, 0)
    assert meter.spent == pytest.approx(ITS_OWN_CONTAINER + 4 * OF_A_CONTAINER)


def test_job_that_renders_to_its_end_has_no_call_left_to_count_a_container_for(
    storage: LocalFolderStorage, watched: Watched
) -> None:
    workers = Workers(Clock(), mark=HONEST)

    rendered(storage, workers)

    at_the_end, meter = watched.rounds[-1], watched.meter
    assert meter.spent == at_the_end.spent
    assert (meter.containers, meter.waiting, meter.held) == (4, 0, 0.0)
    assert meter.spent == pytest.approx(
        ITS_OWN_CONTAINER
        + 4 * OF_A_CONTAINER
        + meter.worker_seconds * PRICE
        + watched.seconds_counted * JOB_SECOND
    )


def test_job_reaches_its_limit_by_what_its_waiting_calls_hold_and_what_it_has_spent(
    storage: LocalFolderStorage, tmp_path: Path, watched: Watched
) -> None:
    ten_seconds = ITS_OWN_CONTAINER + 4 * OF_A_CONTAINER + 10 * JOB_SECOND
    low = replace(FOUR_WORKERS, max_cost=ten_seconds)
    late = {"come_after": 60.0, "mark": NO_MARK}

    reached_at = stopped_at(storage, Workers(Clock(), **late), low)

    assert 9 <= reached_at <= 11
    at_the_end, meter = watched.rounds[-1], watched.meter
    assert at_the_end.spent < ten_seconds - 4 * OF_A_CONTAINER + JOB_SECOND
    assert at_the_end.counted_and_held >= ten_seconds
    assert meter.containers == 4
    elsewhere = LocalFolderStorage(tmp_path / "without modal's list")
    without_the_list = Workers(Clock(), **late)
    rendered(elsewhere, without_the_list, low, by_modal=False)
    assert without_the_list.clock.now > 60


def test_smallest_limit_a_job_is_started_with_is_not_reached_by_its_first_count_alone(
    storage: LocalFolderStorage, tmp_path: Path, watched: Watched
) -> None:
    refused = outside_chunks(4, PRICE) + ITS_OWN_CONTAINER
    no_container_comes = {"come_after": 600.0, "mark": NO_MARK}
    not_started = Workers(Clock(), **no_container_comes)

    with pytest.raises(JobFailedError, match="so no worker was started"):
        rendered(storage, not_started, replace(FOUR_WORKERS, max_cost=refused))

    assert (not_started.calls, watched.rounds) == ([], [])
    started = Workers(Clock(), **no_container_comes)
    just_above = replace(FOUR_WORKERS, max_cost=refused + 1e-9)
    stopped_at(LocalFolderStorage(tmp_path / "just above"), started, just_above)
    at_its_first_count, a_second_later = watched.rounds
    assert len(started.calls) == 4
    assert (at_its_first_count.waiting, at_its_first_count.containers) == (4, 0)
    assert at_its_first_count.counted_and_held == pytest.approx(refused)
    assert at_its_first_count.counted_and_held < refused + 1e-9
    assert a_second_later.at == at_its_first_count.at + 1
    assert a_second_later.counted_and_held > refused + 1e-9


def test_calls_hold_no_more_however_long_they_wait(
    storage: LocalFolderStorage, watched: Watched
) -> None:
    workers = Workers(Clock(), come_after=600.0, mark=NO_MARK)

    rendered(storage, workers)

    while_they_wait = watched.between(0, 600)
    assert len(while_they_wait) > 500
    assert {round(told.held, 12) for told in while_they_wait} == {
        round(4 * OF_A_CONTAINER, 12)
    }


def test_calls_go_on_holding_while_modal_does_not_answer_and_no_job_fails_for_it(
    storage: LocalFolderStorage, watched: Watched
) -> None:
    workers = Workers(Clock(), mark=NO_MARK)
    workers.does_not_answer = OSError("Modal is away")

    results = rendered(storage, workers)

    assert len(results) == 4
    assert len(workers.asked_at) > 5
    for told in watched.between(0, 124):
        assert (told.waiting, told.containers) == (4, 0)
    meter = watched.meter
    assert (meter.containers, meter.waiting, meter.held) == (0, 0, 0.0)
    assert meter.spent == pytest.approx(
        ITS_OWN_CONTAINER + watched.seconds_counted * JOB_SECOND
    )


def test_marks_take_the_place_of_the_holds_where_modal_does_not_answer(
    storage: LocalFolderStorage, watched: Watched
) -> None:
    workers = Workers(Clock(), mark=HONEST)
    workers.does_not_answer = OSError("Modal is away")

    rendered(storage, workers)

    for told in watched.between(8, 124):
        assert (told.waiting, told.containers) == (0, 4)


def test_nothing_is_held_where_the_job_process_has_no_list_of_starts_from_modal(
    storage: LocalFolderStorage, watched: Watched
) -> None:
    workers = Workers(Clock(), containers=2, mark=HONEST)

    rendered(storage, workers, by_modal=False)

    assert len(watched.rounds) > 200
    assert {(told.waiting, told.held) for told in watched.rounds} == {(0, 0.0)}
    assert watched.meter.containers == 2


def test_count_that_is_kept_while_calls_wait_says_how_many_and_what_their_workers_cost(
    storage: LocalFolderStorage, watched: Watched
) -> None:
    workers = Workers(Clock(), containers=2, mark=NO_MARK, list_lags=5.0)
    counts = KeepsEveryCount()

    rendered(storage, workers, count=CountOfAJob(counts, "job-a", now=lambda: NOW))

    at_the_start, *while_it_renders, on_the_way_out = counts.written
    assert at_the_start.meter["waiting"] == 0
    while_two_wait = [kept for kept in while_it_renders if 20 < kept.seconds < 120]
    assert len(while_two_wait) > 15
    for kept in while_two_wait:
        assert kept.meter["waiting"] == 2
        assert kept.meter["waiting_a_second"] == pytest.approx(2 * PRICE)
        assert kept.meter["containers"] == 2
    assert (on_the_way_out.meter["waiting"], on_the_way_out.meter["containers"]) == (
        0,
        2,
    )


def test_count_that_is_kept_on_the_way_out_has_a_container_for_each_call_that_waited(
    storage: LocalFolderStorage, watched: Watched
) -> None:
    workers = Workers(Clock(), containers=2, mark=NO_MARK, list_lags=5.0)
    counts = KeepsEveryCount()

    def is_cancelled_after_half_a_minute() -> None:
        if workers.clock.now >= 30:
            raise JobCancelledError

    with pytest.raises(JobCancelledError):
        rendered(
            storage,
            workers,
            count=CountOfAJob(counts, "job-a", now=lambda: NOW),
            look_for_the_end=is_cancelled_after_half_a_minute,
        )

    before, on_the_way_out = counts.written[-2:]
    assert (before.meter["waiting"], before.meter["containers"]) == (2, 2)
    assert (on_the_way_out.meter["waiting"], on_the_way_out.meter["containers"]) == (
        0,
        4,
    )
    assert on_the_way_out.meter["spent"] == pytest.approx(watched.meter.spent)
    assert len(on_the_way_out.calls) == 4


def test_job_process_that_is_started_again_counts_a_container_for_each_call_that_waited_before(
    storage: LocalFolderStorage, watched: Watched
) -> None:
    before = Kept(
        at=NOW - 10,
        seconds=50.0,
        meter={
            "spent": 0.01,
            "seconds_outside": LEFT_ALONE_SECONDS,
            "containers": 1,
            "containers_a_second": PRICE,
            "worker_seconds": 20.0,
            "for_workers": 0.008,
            "taken_off": 0.0,
            "share": 1.0,
            "waiting": 2,
            "waiting_a_second": 2 * PRICE,
        },
        calls=("fc-before-1", "fc-before-2", "fc-before-3"),
        calls_a_second=3 * PRICE,
    )
    counts = KeepsEveryCount()
    dict.__setitem__(counts, "job-a", before.to_json())
    cancelled: list[str] = []

    rendered(
        storage,
        Workers(Clock(), mark=NO_MARK),
        count=CountOfAJob(counts, "job-a", now=lambda: NOW),
        cancel_call=cancelled.append,
    )

    goes_on = counts.written[0].meter
    assert cancelled == ["fc-before-1", "fc-before-2", "fc-before-3"]
    assert (goes_on["containers"], goes_on["waiting"]) == (3, 0)
    assert goes_on["containers_a_second"] == pytest.approx(3 * PRICE)
    assert goes_on["spent"] == pytest.approx(
        0.01 + 2 * OF_A_CONTAINER + 10 * (JOB_SECOND + 3 * PRICE)
    )


@pytest.fixture
def looks_every_round(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(modal_containers, "LOOK_SECONDS", 0)
    monkeypatch.setattr(chunk_start, "LOOK_SECONDS", 0)
    monkeypatch.setattr(modal_app, "FRAME_TIMES_LOOK_SECONDS", 0)


def test_chunk_that_is_out_with_two_cards_holds_for_both_calls_each_at_the_price_of_its_card(
    storage: LocalFolderStorage, watched: Watched, looks_every_round: None
) -> None:
    workers = WorkersWithCards(
        cards.Clock(), {FAST: {1: 10.0, 3: NEVER}, SLOW: 5.0}, rounds=90
    )

    def starts(function_id: str, calls: int) -> dict[str, ListedStart]:
        return {
            call.object_id: ListedStart(
                {f"ta-of-{call.object_id}"}, workers.comes(call)
            )
            for call in workers.calls
            if f"fu-{call.card}" == function_id and call.taken_for() >= 0
        }

    results = cards.rendered(storage, workers, started=dict, starts_listed=starts)

    fast, slow = worker_second(FAST), worker_second(SLOW)
    assert results == [[1, 2], [3, 4]]
    assert [(call.start, call.card) for call in workers.calls] == [
        (1, FAST),
        (3, FAST),
        (3, SLOW),
    ]
    held_in_turn: list[tuple[int, float]] = []
    for told in watched.rounds:
        assert told.held == pytest.approx(STOPPED_SECONDS * told.waiting_a_second)
        waits = (told.waiting, round(told.waiting_a_second, 9))
        if held_in_turn[-1:] != [waits]:
            held_in_turn.append(waits)
    assert held_in_turn == [
        (2, round(2 * fast, 9)),
        (1, round(fast, 9)),
        (2, round(fast + slow, 9)),
        (1, round(fast, 9)),
    ]
    beside, on_the_slow_card = workers.calls[1:]
    while_it_renders_on_the_slow_card = watched.between(
        on_the_slow_card.took_it_at + 6, workers.clock.now
    )
    assert len(while_it_renders_on_the_slow_card) > 60
    for told in while_it_renders_on_the_slow_card:
        assert told.held == pytest.approx(STOPPED_SECONDS * fast)
    assert beside.cancelled
    assert (watched.meter.containers, watched.meter.waiting) == (2, 0)
