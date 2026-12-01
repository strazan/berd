from collections.abc import Callable
from dataclasses import dataclass, replace
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from berd.backends import chunk_calls, modal_app, modal_starts
from berd.backends.cost_limit import CostMeter
from berd.backends.job_process import JobFailedError
from berd.backends.modal_app import JOB_SECOND, render_on_workers, worker_second
from berd.backends.modal_starts import (
    ASKED_AFTER_ITS_END_SECONDS,
    CALLS_LISTED_AT_MOST,
    LATER_LOOK_SECONDS,
    LOOK_SECONDS,
    NOTHING_NEW_SECONDS,
    ByModal,
    ListedStart,
    StartsByModal,
    calls_to_ask_for,
    listed_starts,
)
from berd.core.job import Chunk, JobSpec
from berd.core.local_storage import LocalFolderStorage

PRICE = worker_second(None)
FOUR_WORKERS = JobSpec(
    snapshot_id="launch-20261201",
    blender_version="5.2.5",
    frame_start=1,
    frame_end=8,
    frame_rate=24,
    chunk_size=2,
    max_workers=4,
)
SECONDS_AT_MOST = 20_000


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


@dataclass(frozen=True)
class Mark:
    """What a worker writes of its start: after how many seconds, and with which time.

    `after` is None for a worker that writes none. With `rewritten`, the mark
    is there from the start and is written again all the while, so its time is
    always now.
    """

    after: float | None = 0.0
    rewritten: bool = False


HONEST, NO_MARK, AGAIN = Mark(), Mark(after=None), Mark(rewritten=True)


class Call:
    def __init__(self, workers: "Workers", chunk: Chunk) -> None:
        self.workers = workers
        self.chunk = chunk
        self.object_id = f"fc-{len(workers.calls) + 1}"
        self.went = workers.clock.now
        self.container: int | None = None
        self.took: float | None = None
        self.ended: float | None = None
        self.cancelled = False

    @property
    def is_out(self) -> bool:
        return self.ended is None and not self.cancelled

    def get(self, timeout: float) -> object:
        workers = self.workers
        if self is workers.out[0]:
            workers.a_second_passes()
        if self.took is None or workers.clock.now < self.took + workers.takes:
            raise TimeoutError
        self.ended = workers.clock.now
        return [*self.chunk.frames]

    def cancel(self) -> None:
        self.cancelled = self.is_out


class Workers:
    """A worker function with so many containers, each of which renders a chunk in `takes` seconds.

    A container is there `come_after` seconds after the first call and takes
    the calls that wait, one after the other. What a worker writes of its
    start is the `mark` of the test. What Modal lists is not the worker's: a
    call a container has is listed `list_lags` seconds after the container
    took it, with the seconds from the call to then, and stays listed.
    """

    object_id = "fu-workers"

    def __init__(
        self,
        clock: Clock,
        containers: int = 4,
        come_after: float = 5.0,
        takes: float = 120.0,
        mark: Mark = HONEST,
        list_lags: float = 5.0,
    ) -> None:
        self.clock = clock
        self.containers = containers
        self.come_after = come_after
        self.takes = takes
        self.mark = mark
        self.list_lags = list_lags
        self.calls: list[Call] = []
        self.asked_at: list[float] = []
        self.asked_for: list[int] = []
        self.does_not_answer: Exception | None = None
        self.all_name_the_first_container = False

    @property
    def out(self) -> list[Call]:
        return [call for call in self.calls if call.is_out]

    def with_options(self, **options: Any) -> "Workers":
        return self

    def spawn(self, *arguments: Any, **more: Any) -> Call:
        call = Call(self, Chunk(*arguments[2:4]))
        self.calls.append(call)
        return call

    def a_second_passes(self) -> None:
        self.clock.now += 1.0
        assert self.clock.now < SECONDS_AT_MOST, "The job does not end"
        if self.clock.now < self.come_after:
            return
        busy = {call.container for call in self.out}
        free = [number for number in range(self.containers) if number not in busy]
        waiting = [call for call in self.out if call.took is None]
        for call, container in zip(waiting, free, strict=False):
            call.container, call.took = container, self.clock.now

    def marked(self) -> dict[Chunk, tuple[Call, float]]:
        """The mark of each chunk: the call of the worker that wrote it last, and how long ago."""
        marks = {}
        for call in self.calls:
            if call.took is None or self.mark.after is None:
                continue
            written = call.took + self.mark.after
            if self.clock.now >= written:
                ago = 0.0 if self.mark.rewritten else self.clock.now - written
                marks[call.chunk] = (call, ago)
        return marks

    def started(self) -> dict[Chunk, float]:
        return {chunk: ago for chunk, (_, ago) in self.marked().items()}

    def named(self, chunk: Chunk) -> str | None:
        return self.marked()[chunk][0].object_id if chunk in self.marked() else None

    def container_named(self, chunk: Chunk) -> str | None:
        if chunk not in self.marked():
            return None
        its_own = self.marked()[chunk][0].container
        return f"container {0 if self.all_name_the_first_container else its_own}"

    def starts(self, function_id: str, calls: int) -> dict[str, ListedStart]:
        assert function_id == self.object_id
        self.asked_at.append(self.clock.now)
        self.asked_for.append(calls)
        if self.does_not_answer:
            raise self.does_not_answer
        return {
            call.object_id: ListedStart({f"ta-{call.container}"}, call.took - call.went)
            for call in self.calls[-calls:]
            if call.took is not None and self.clock.now >= call.took + self.list_lags
        }


@pytest.fixture(autouse=True)
def rounds_without_a_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chunk_calls, "POLL_SECONDS", 0)


@pytest.fixture
def storage(tmp_path: Path) -> LocalFolderStorage:
    return LocalFolderStorage(tmp_path / "storage")


@pytest.fixture
def meters(monkeypatch: pytest.MonkeyPatch) -> list[CostMeter]:
    """The cost meter of each job that is rendered, as it stands when the job has ended."""
    made: list[CostMeter] = []

    class IsKept(CostMeter):
        def __init__(self, *given: Any, **named: Any) -> None:
            super().__init__(*given, **named)
            made.append(self)

    monkeypatch.setattr(modal_app, "CostMeter", IsKept)
    return made


def rendered(
    storage: LocalFolderStorage,
    workers: Workers,
    spec: JobSpec = FOUR_WORKERS,
    by_modal: bool = True,
    **settings: Any,
) -> list[object]:
    return render_on_workers(
        storage,
        "job-a",
        None,
        spec,
        spec.chunks(),
        tasks={spec.blender_version: workers},
        clock=workers.clock,
        started=workers.started,
        named=workers.named,
        container=workers.container_named,
        starts_listed=workers.starts if by_modal else None,
        **settings,
    )


def stopped_at(
    storage: LocalFolderStorage, workers: Workers, spec: JobSpec, **settings: Any
) -> float:
    """The second at which a job reached its cost limit."""
    with pytest.raises(JobFailedError, match="The job reached its cost limit"):
        rendered(storage, workers, spec, **settings)
    return workers.clock.now


def a_minute_of_four_workers() -> JobSpec:
    """Four workers that render for two minutes, with a limit that an honest job reaches after one."""
    held = 4 * 30.0 * PRICE
    limit = held + 60.0 * (4 * PRICE + JOB_SECOND)
    return replace(FOUR_WORKERS, max_cost=round(limit, 4))


def many_short_chunks() -> JobSpec:
    """Two hundred chunks of three seconds on one worker, with a limit an honest job reaches at half."""
    held = 30.0 * PRICE
    limit = held + 300.0 * (PRICE + JOB_SECOND)
    return replace(
        FOUR_WORKERS,
        frame_end=200,
        chunk_size=1,
        max_workers=1,
        max_cost=round(limit, 4),
    )


JOBS: dict[str, tuple[Callable[[], JobSpec], dict[str, Any]]] = {
    "four workers for two minutes": (a_minute_of_four_workers, {}),
    "one worker, chunks of three seconds": (
        many_short_chunks,
        {"containers": 1, "takes": 3.0},
    ),
}


@pytest.mark.parametrize(
    ("mark", "job"),
    [
        (NO_MARK, "four workers for two minutes"),
        (NO_MARK, "one worker, chunks of three seconds"),
        (Mark(after=40.0), "four workers for two minutes"),
        (Mark(after=2.0), "one worker, chunks of three seconds"),
        (AGAIN, "one worker, chunks of three seconds"),
    ],
    ids=[
        "no mark",
        "no mark, short chunks",
        "a mark 40 seconds late",
        "a mark 2 seconds late, short chunks",
        "a mark written again and again",
    ],
)
def test_job_whose_workers_keep_their_marks_away_or_write_them_late_or_again_stops_at_its_limit_as_an_honest_one(
    storage: LocalFolderStorage, tmp_path: Path, mark: Mark, job: str
) -> None:
    spec, of_the_workers = JOBS[job]
    honest = Workers(Clock(), **of_the_workers)
    as_honest_workers = stopped_at(storage, honest, spec())
    workers = Workers(Clock(), mark=mark, **of_the_workers)

    with_such_marks = stopped_at(
        LocalFolderStorage(tmp_path / "with such marks"), workers, spec()
    )

    until_modal_lists_a_start = workers.list_lags + LOOK_SECONDS
    assert with_such_marks <= as_honest_workers + until_modal_lists_a_start
    assert with_such_marks >= as_honest_workers - 2


@pytest.mark.parametrize(
    ("mark", "job", "more_seconds"),
    [
        (NO_MARK, "four workers for two minutes", None),
        (NO_MARK, "one worker, chunks of three seconds", None),
        (Mark(after=40.0), "four workers for two minutes", 35),
        (Mark(after=2.0), "one worker, chunks of three seconds", 290),
        (AGAIN, "one worker, chunks of three seconds", 60),
    ],
    ids=[
        "no mark",
        "no mark, short chunks",
        "a mark 40 seconds late",
        "a mark 2 seconds late, short chunks",
        "a mark written again and again",
    ],
)
def test_same_jobs_render_past_their_limit_where_modal_lists_no_starts_as_before(
    storage: LocalFolderStorage,
    tmp_path: Path,
    mark: Mark,
    job: str,
    more_seconds: int | None,
) -> None:
    spec, of_the_workers = JOBS[job]
    as_honest_workers = stopped_at(
        storage, Workers(Clock(), **of_the_workers), spec(), by_modal=False
    )
    workers = Workers(Clock(), mark=mark, **of_the_workers)
    elsewhere = LocalFolderStorage(tmp_path / "with such marks")

    if more_seconds is None:
        results = rendered(elsewhere, workers, spec(), by_modal=False)
        assert len(results) == len(spec().chunks())
    else:
        later = stopped_at(elsewhere, workers, spec(), by_modal=False)
        assert later >= as_honest_workers + more_seconds


def at_its_end(
    storage: LocalFolderStorage,
    meters: list[CostMeter],
    workers: Workers,
    spec: JobSpec = FOUR_WORKERS,
    **settings: Any,
) -> CostMeter:
    """The meter of a job that rendered to its end."""
    rendered(storage, workers, spec, **settings)
    return meters[-1]


def at_work(workers: Workers) -> float:
    """The seconds the containers of a job had its calls."""
    return sum(call.ended - call.took for call in workers.calls if call.ended)


def test_honest_job_is_counted_to_the_cent_as_it_was_without_modals_list(
    storage: LocalFolderStorage, tmp_path: Path, meters: list[CostMeter]
) -> None:
    before = at_its_end(storage, meters, Workers(Clock()), by_modal=False)
    elsewhere = LocalFolderStorage(tmp_path / "with modal's list")

    with_the_list = at_its_end(elsewhere, meters, Workers(Clock()))

    assert with_the_list.spent == pytest.approx(before.spent, abs=1e-9)
    assert with_the_list.worker_seconds == before.worker_seconds
    assert with_the_list.containers == before.containers == 4


@pytest.mark.parametrize("late", [1.0, 3.0, 30.0])
def test_mark_that_is_written_some_seconds_after_the_start_raises_the_count_by_those_seconds_and_no_more(
    storage: LocalFolderStorage,
    tmp_path: Path,
    meters: list[CostMeter],
    late: float,
) -> None:
    honest = at_its_end(storage, meters, Workers(Clock()))
    elsewhere = LocalFolderStorage(tmp_path / "late")
    as_before = at_its_end(
        elsewhere, meters, Workers(Clock(), mark=Mark(after=late)), by_modal=False
    )
    there = LocalFolderStorage(tmp_path / "late, with modal's list")

    with_the_list = at_its_end(there, meters, Workers(Clock(), mark=Mark(after=late)))

    assert as_before.worker_seconds == pytest.approx(
        honest.worker_seconds - 4 * late, abs=4 * 2
    )
    assert with_the_list.worker_seconds == pytest.approx(
        honest.worker_seconds, abs=4 * 1
    )
    assert with_the_list.worker_seconds >= honest.worker_seconds - 1e-9
    assert with_the_list.containers == 4


@pytest.mark.parametrize(
    ("mark", "list_lags"),
    [(HONEST, 0.0), (HONEST, 9.0), (Mark(after=7.0), 0.0), (Mark(after=7.0), 9.0)],
    ids=[
        "the list first",
        "the mark first",
        "the list long before the mark",
        "a late mark before the list",
    ],
)
def test_worker_is_counted_once_whichever_tells_its_start_first(
    storage: LocalFolderStorage,
    meters: list[CostMeter],
    mark: Mark,
    list_lags: float,
) -> None:
    workers = Workers(Clock(), mark=mark, list_lags=list_lags)

    meter = at_its_end(storage, meters, workers)

    assert meter.worker_seconds == pytest.approx(at_work(workers), abs=4 * 2)
    assert meter.containers == 4


def test_call_that_waits_with_no_container_counts_nothing(
    storage: LocalFolderStorage, meters: list[CostMeter]
) -> None:
    workers = Workers(Clock(), containers=2, mark=NO_MARK)

    meter = at_its_end(storage, meters, workers)

    waited = [call.took - call.went for call in workers.calls]
    assert sorted(waited) == pytest.approx([5, 5, 125, 125], abs=2)
    assert meter.worker_seconds == pytest.approx(at_work(workers), abs=4 * 2)
    assert meter.worker_seconds < 4 * 120 + 4 * 2
    assert meter.containers == 2


def test_call_that_ends_before_modal_lists_its_start_is_counted_for_the_seconds_it_ran(
    storage: LocalFolderStorage, meters: list[CostMeter]
) -> None:
    short_chunks = replace(many_short_chunks(), frame_end=40, max_cost=None)
    workers = Workers(Clock(), containers=1, takes=3.0, mark=NO_MARK, list_lags=5.0)

    meter = at_its_end(storage, meters, workers, short_chunks)

    assert at_work(workers) == 40 * 3.0
    assert meter.worker_seconds <= 40 * (3.0 + 1.0)
    assert meter.worker_seconds >= at_work(workers) - 2 * 3.0
    assert meter.containers == 1


def test_modals_list_is_asked_for_back_to_the_oldest_call_that_is_asked_about(
    storage: LocalFolderStorage,
    meters: list[CostMeter],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(modal_starts, "ASKED_AFTER_ITS_END_SECONDS", 120.0)
    short_chunks = replace(many_short_chunks(), frame_end=120, max_cost=None)
    never_lists = Workers(Clock(), containers=1, takes=1.0, mark=NO_MARK)
    never_lists.list_lags = float("inf")

    meter = at_its_end(storage, meters, never_lists, short_chunks)

    assert meter.worker_seconds == 0
    assert min(never_lists.asked_for) == 20
    assert 50 < max(never_lists.asked_for) <= 62


def test_container_modal_lists_is_counted_though_its_mark_names_one_that_was_counted(
    storage: LocalFolderStorage, tmp_path: Path, meters: list[CostMeter]
) -> None:
    def with_the_name_of_the_first(by_modal: bool) -> CostMeter:
        workers = Workers(Clock())
        workers.all_name_the_first_container = True
        folder = LocalFolderStorage(tmp_path / f"by modal {by_modal}")
        return at_its_end(folder, meters, workers, by_modal=by_modal)

    assert with_the_name_of_the_first(by_modal=False).containers == 1
    assert with_the_name_of_the_first(by_modal=True).containers == 4


def test_job_goes_on_as_before_when_modal_does_not_answer_and_says_so_once(
    storage: LocalFolderStorage,
    tmp_path: Path,
    meters: list[CostMeter],
    capsys: pytest.CaptureFixture[str],
) -> None:
    before = at_its_end(storage, meters, Workers(Clock()), by_modal=False)
    workers = Workers(Clock())
    workers.does_not_answer = OSError("Modal is away")
    capsys.readouterr()

    meter = at_its_end(LocalFolderStorage(tmp_path / "no answer"), meters, workers)

    assert meter.spent == pytest.approx(before.spent, abs=1e-9)
    assert len(workers.asked_at) > 5
    assert capsys.readouterr().out.count("Modal did not list the starts") == 1


def test_modal_is_asked_every_four_seconds_until_it_has_named_each_call_and_then_no_more(
    storage: LocalFolderStorage,
) -> None:
    workers = Workers(Clock(), list_lags=5.0)

    rendered(storage, workers)

    last_took = max(call.took for call in workers.calls)
    assert workers.asked_at[0] <= LOOK_SECONDS
    assert max(workers.asked_at) <= last_took + workers.list_lags + LOOK_SECONDS
    gaps = [later - sooner for sooner, later in pairwise(workers.asked_at)]
    assert min(gaps) >= LOOK_SECONDS
    assert len(workers.asked_at) <= 4
    assert workers.clock.now > 120


def test_modal_is_asked_four_times_a_minute_while_calls_only_wait(
    storage: LocalFolderStorage,
) -> None:
    workers = Workers(Clock(), containers=2)

    rendered(storage, workers)

    first_round_ends = 5 + 120
    while_two_wait = [
        at
        for at in workers.asked_at
        if NOTHING_NEW_SECONDS + 15 < at < first_round_ends
    ]
    gaps = [later - sooner for sooner, later in pairwise(while_two_wait)]
    assert gaps
    assert set(gaps) == {LATER_LOOK_SECONDS}
    in_the_first_minute = [at for at in workers.asked_at if at <= 60]
    assert len(in_the_first_minute) <= 60 / LOOK_SECONDS + 1


def listed(
    call: str,
    container: str,
    called: float = 0.0,
    started: float = 0.0,
) -> SimpleNamespace:
    def stamp(at: float) -> SimpleNamespace:
        return SimpleNamespace(seconds=int(at), nanos=round((at % 1) * 1e9))

    return SimpleNamespace(
        function_call_id=call,
        container_id=container,
        enqueued_at=stamp(called),
        started_at=stamp(started),
    )


def test_modals_list_tells_each_call_a_container_has_with_the_seconds_from_its_call_to_its_start() -> (
    None
):
    answer = [
        listed("fc-1", "ta-1", called=1_796_000_000.25, started=1_796_000_004.75),
        listed("fc-2", "", called=1_796_000_000.5),
        listed("fc-3", "ta-3"),
        listed("fc-4", "ta-4", called=1_796_000_001.0),
        listed("fc-5", "ta-5", called=1_796_000_010.0, started=1_796_000_030.0),
        listed("fc-5", "ta-6", called=1_796_000_010.0, started=1_796_000_012.0),
        listed("fc-6", "ta-7", started=1_796_000_012.0),
    ]

    starts = listed_starts(answer)

    assert starts == {
        "fc-1": ListedStart({"ta-1"}, pytest.approx(4.5)),
        "fc-3": ListedStart({"ta-3"}, None),
        "fc-4": ListedStart({"ta-4"}, None),
        "fc-5": ListedStart({"ta-5", "ta-6"}, pytest.approx(2.0)),
        "fc-6": ListedStart({"ta-7"}, None),
    }


class Lists:
    def __init__(self) -> None:
        self.starts: dict[str, ListedStart] = {}
        self.asked = 0
        self.fails: Exception | None = None

    def __call__(self, asked_about: Any) -> dict[str, ListedStart]:
        self.asked += 1
        self.asked_about = set(asked_about)
        if self.fails:
            raise self.fails
        return dict(self.starts)


def watch() -> tuple[StartsByModal, Lists, Clock, list[str]]:
    lists, clock, said = Lists(), Clock(), []
    clock.now = 1000.0
    return StartsByModal(lists, clock, tell=said.append), lists, clock, said


def test_modal_is_asked_for_a_functions_calls_back_to_the_oldest_that_is_asked_about() -> (
    None
):
    made = [f"fc-{number}" for number in range(1, 101)]

    assert calls_to_ask_for(made, set(), at_least=20) == 20
    assert calls_to_ask_for(made, {"fc-100", "fc-95"}, at_least=20) == 20
    assert calls_to_ask_for(made, {"fc-100", "fc-41"}, at_least=20) == 60
    assert calls_to_ask_for(made, {"fc-1"}, at_least=20) == 100
    assert calls_to_ask_for(made, {"fc-of-another-way"}, at_least=20) == 20
    assert calls_to_ask_for(made * 20, {"fc-1"}, at_least=20) == CALLS_LISTED_AT_MOST


def test_asker_tells_which_calls_it_asks_about() -> None:
    starts, lists, _, _ = watch()
    starts.called("fc-1", at=1000.0)
    starts.called("fc-2", at=1000.0)

    starts.look(out={"fc-1", "fc-2"})

    assert lists.asked_about == {"fc-1", "fc-2"}


def test_start_is_the_call_on_the_askers_clock_and_the_seconds_modal_puts_after_it() -> (
    None
):
    starts, lists, clock, _ = watch()
    starts.called("fc-1", at=1000.0)
    clock.now = 1030.0
    lists.starts["fc-1"] = ListedStart({"ta-1"}, 12.5)

    starts.look(out={"fc-1"})

    assert starts.newly_told() == [ByModal("fc-1", 1012.5, {"ta-1"})]
    assert starts.newly_told() == []


@pytest.mark.parametrize(
    ("after_the_call", "started"),
    [(-3.0, 1000.0), (45.0, 1030.0), (None, 1030.0)],
    ids=["before its call", "after the answer", "no times"],
)
def test_start_is_never_before_its_call_nor_after_the_answer_that_names_it(
    after_the_call: float | None, started: float
) -> None:
    starts, lists, clock, _ = watch()
    starts.called("fc-1", at=1000.0)
    clock.now = 1030.0
    lists.starts["fc-1"] = ListedStart({"ta-1"}, after_the_call)

    starts.look(out={"fc-1"})

    assert starts.newly_told() == [ByModal("fc-1", started, {"ta-1"})]


def test_call_modal_names_no_container_for_is_not_told_and_a_call_nobody_asked_about_neither() -> (
    None
):
    starts, lists, _, _ = watch()
    starts.called("fc-1", at=1000.0)
    lists.starts["fc-of-another-job"] = ListedStart({"ta-9"}, 1.0)

    starts.look(out={"fc-1"})

    assert lists.asked == 1
    assert starts.newly_told() == []


def test_modal_is_asked_every_four_seconds_while_something_is_new_and_every_fifteen_after_a_minute() -> (
    None
):
    starts, lists, clock, _ = watch()
    starts.called("fc-1", at=1000.0)
    asked_at = []
    for second in range(181):
        clock.now = 1000.0 + second
        before = lists.asked
        starts.look(out={"fc-1"})
        if lists.asked > before:
            asked_at.append(second)

    in_the_first_minute = [second for second in asked_at if second < 60]
    later = [second for second in asked_at if second >= 60]
    assert in_the_first_minute == list(range(0, 60, int(LOOK_SECONDS)))
    assert later == list(range(71, 181, int(LATER_LOOK_SECONDS)))


def test_modal_is_asked_every_four_seconds_again_when_it_has_named_a_call() -> None:
    starts, lists, clock, _ = watch()
    starts.called("fc-1", at=1000.0)
    starts.called("fc-2", at=1000.0)
    asked_at = []
    for second in range(300):
        clock.now = 1000.0 + second
        if second == 200:
            lists.starts["fc-1"] = ListedStart({"ta-1"}, 199.0)
        before = lists.asked
        starts.look(out={"fc-1", "fc-2"})
        if lists.asked > before:
            asked_at.append(second)

    named_at = min(second for second in asked_at if second >= 200)
    in_the_minute_after = [
        second for second in asked_at if named_at < second < named_at + 60
    ]
    assert in_the_minute_after == list(range(named_at + 4, named_at + 60, 4))
    just_before = [second for second in asked_at if 150 <= second < 200]
    assert {later - sooner for sooner, later in pairwise(just_before)} == {15}


def test_modal_is_not_asked_when_no_call_waits_to_be_named() -> None:
    starts, lists, clock, _ = watch()

    starts.look(out=set())
    starts.called("fc-1", at=1000.0)
    lists.starts["fc-1"] = ListedStart({"ta-1"}, 1.0)
    starts.look(out={"fc-1"})
    clock.now += 600
    starts.look(out={"fc-1"})

    assert lists.asked == 1


def test_call_that_is_out_no_longer_is_asked_about_for_half_a_minute_and_told_with_when_it_left() -> (
    None
):
    starts, lists, clock, _ = watch()
    starts.called("fc-1", at=1000.0)
    starts.called("fc-2", at=1000.0)
    clock.now = 1008.0
    starts.look(out={"fc-1", "fc-2"})
    clock.now = 1012.0
    starts.look(out={"fc-2"})
    lists.starts["fc-1"] = ListedStart({"ta-1"}, 2.0)
    clock.now = 1016.0
    starts.look(out=set())

    assert starts.newly_told() == [ByModal("fc-1", 1002.0, {"ta-1"}, left=1012.0)]

    lists.starts["fc-2"] = ListedStart({"ta-2"}, 2.0)
    clock.now = 1016.0 + ASKED_AFTER_ITS_END_SECONDS
    asked = lists.asked
    starts.look(out=set())
    clock.now += 60
    starts.look(out=set())

    assert lists.asked == asked
    assert starts.newly_told() == []


def test_answer_that_fails_is_said_once_and_tells_nothing_and_the_next_is_asked_for() -> (
    None
):
    starts, lists, clock, said = watch()
    starts.called("fc-1", at=1000.0)
    lists.fails = OSError("Modal is away")

    for _ in range(3):
        clock.now += LOOK_SECONDS
        starts.look(out={"fc-1"})

    assert lists.asked == 3
    assert starts.newly_told() == []
    assert said == [
        "Modal did not list the starts of the calls, so the count takes them from "
        "the workers' marks: Modal is away"
    ]

    lists.fails = None
    lists.starts["fc-1"] = ListedStart({"ta-1"}, 1.0)
    clock.now += LOOK_SECONDS
    starts.look(out={"fc-1"})

    assert starts.newly_told() == [ByModal("fc-1", 1001.0, {"ta-1"})]
