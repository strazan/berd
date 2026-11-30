import re
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from berd.backends import chunk_calls, chunk_start, modal_app, modal_containers
from berd.backends.cost_limit import STOPPED_SECONDS, CostMeter
from berd.backends.job_gpus import NEXT_CARD_SECONDS
from berd.backends.job_process import JobFailedError
from berd.backends.modal_app import (
    JOB_SECOND,
    asks_of_a_job,
    render_on_workers,
    run_job_on_workers,
    worker_second,
)
from berd.backends.modal_regions import LIST_CATCHES_UP_SECONDS
from berd.core.job import Chunk, Estimate, JobSpec, spec_key
from berd.core.local_storage import LocalFolderStorage

FAST, SLOW, TO_BE_HAD = "RTX-PRO-6000", "L40S", "A10"
BOTH = f"{FAST},{SLOW}"
ALL_THREE = f"{FAST},{SLOW},{TO_BE_HAD}"
SPEC = JobSpec(
    snapshot_id="launch-20261130",
    blender_version="5.2.5",
    frame_start=1,
    frame_end=4,
    frame_rate=24,
    chunk_size=2,
    max_workers=2,
)
THREE_CHUNKS = replace(SPEC, frame_end=6)
FIRST, SECOND, THIRD = Chunk(1, 2), Chunk(3, 4), Chunk(5, 6)
NEVER = float("inf")
ROUNDS_AT_MOST = 20_000
LOOK_SECONDS = 2.0


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class CallOnACard:
    def __init__(self, workers: "WorkersWithCards", chunk: Chunk, card: str) -> None:
        self.workers = workers
        self.chunk = chunk
        self.start = chunk.start
        self.card = card
        self.object_id = f"fc-{len(workers.calls) + 1}"
        self.went = workers.clock.now
        self.rounds_left = workers.rounds
        self.cancelled = False

    def taken_for(self) -> float:
        return self.workers.clock.now - self.went - self.workers.comes(self)

    @property
    def taken(self) -> bool:
        return self.taken_for() >= 0 and not self.cancelled

    def get(self, timeout: float) -> object:
        self.workers.asked += 1
        assert self.workers.asked < ROUNDS_AT_MOST, "The job does not end"
        if self is self.workers.running()[0]:
            self.workers.clock.now += self.workers.seconds_a_round
        if not self.taken or self.rounds_left:
            self.rounds_left -= 1 if self.taken else 0
            raise TimeoutError
        self.workers.done.append(self)
        return [*self.chunk.frames]

    def cancel(self) -> None:
        self.cancelled = True


class WithACard:
    def __init__(self, workers: "WorkersWithCards", options: dict[str, Any]) -> None:
        self.workers = workers
        self.card = options["gpu"]
        self.object_id = f"fu-{self.card}"

    def spawn(self, *arguments: Any, **more: Any) -> CallOnACard:
        call = CallOnACard(self.workers, Chunk(*arguments[2:4]), self.card)
        self.workers.calls.append(call)
        self.workers.told_gpu_backends.append(more.get("gpu_backend"))
        self.workers.told_cards.append((call.start, more.get("card")))
        return call


class WorkersWithCards:
    """A worker function of which a call with a card is taken after some seconds, or never.

    `comes_after` says, for each card, how many seconds after its call a
    container takes a chunk: one number for every chunk, or a number for the
    first frame of each chunk, where a chunk that is not named is never taken.

    With `withdrawn_calls_are_taken`, a container that comes for a call after
    the call was withdrawn takes it all the same, as containers on Modal were
    seen to: it writes that it started on the chunk, for that call, and is
    ended.
    """

    def __init__(
        self,
        clock: Clock,
        comes_after: Mapping[str, float | Mapping[int, float]],
        rounds: int = 2,
        seconds_a_round: float = 1.0,
        withdrawn_calls_are_taken: bool = False,
    ) -> None:
        self.clock = clock
        self.comes_after = comes_after
        self.withdrawn_calls_are_taken = withdrawn_calls_are_taken
        self.rounds = rounds
        self.seconds_a_round = seconds_a_round
        self.calls: list[CallOnACard] = []
        self.done: list[CallOnACard] = []
        self.asked = 0
        self.asked_for: list[dict[str, Any]] = []
        self.told_gpu_backends: list[str | None] = []
        self.told_cards: list[tuple[int, str | None]] = []

    def comes(self, call: CallOnACard) -> float:
        after = self.comes_after[call.card]
        return after.get(call.start, NEVER) if isinstance(after, Mapping) else after

    def with_options(self, **options: Any) -> WithACard:
        self.asked_for.append(options)
        return WithACard(self, options)

    def running(self) -> list[CallOnACard]:
        return [
            call for call in self.calls if call not in self.done and not call.cancelled
        ]

    def listed(self, function_id: str, calls: int) -> dict[str, set[str]]:
        return {
            call.object_id: {f"ta-of-{call.object_id}"}
            for call in self.calls
            if f"fu-{call.card}" == function_id and call.taken_for() >= 0
        }

    def wrote_a_start(self) -> dict[Chunk, CallOnACard]:
        """The start mark of each chunk: the call whose container wrote it last."""
        wrote = [
            call
            for call in self.calls
            if call.taken_for() >= 0
            and (self.withdrawn_calls_are_taken or not call.cancelled)
        ]
        wrote.sort(key=lambda call: call.went + self.comes(call))
        return {call.chunk: call for call in wrote}

    def started(self) -> dict[Chunk, float]:
        return {chunk: call.taken_for() for chunk, call in self.wrote_a_start().items()}

    def named(self, chunk: Chunk) -> str | None:
        wrote = self.wrote_a_start().get(chunk)
        return wrote.object_id if wrote else None

    def container(self, chunk: Chunk) -> str | None:
        took = [call for call in self.calls if call.chunk == chunk and call.taken]
        return f"ta-of-{took[-1].object_id}" if took else None

    def went(self, card: str) -> list[int]:
        return [call.start for call in self.calls if call.card == card]


@pytest.fixture
def storage(tmp_path: Path) -> LocalFolderStorage:
    return LocalFolderStorage(tmp_path / "storage")


@pytest.fixture(autouse=True)
def rounds_without_a_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chunk_calls, "POLL_SECONDS", 0)
    monkeypatch.setattr(modal_containers, "LOOK_SECONDS", 0)
    monkeypatch.setattr(chunk_start, "LOOK_SECONDS", 0)
    monkeypatch.setattr(modal_app, "FRAME_TIMES_LOOK_SECONDS", 0)


def rendered(
    storage: LocalFolderStorage,
    workers: WorkersWithCards,
    gpu: str | None = BOTH,
    spec: JobSpec = SPEC,
    **settings: Any,
) -> list[object]:
    return render_on_workers(
        storage,
        "job-a",
        gpu,
        spec,
        spec.chunks(),
        tasks={"5.2.5": workers},
        clock=workers.clock,
        containers_listed=workers.listed,
        stop_worker=lambda container: None,
        started=workers.started,
        container=workers.container,
        **settings,
    )


def lines_of(written: str) -> list[str]:
    start = re.compile(r"\S+ berd job job-a: ")
    return [start.sub("", line) for line in written.splitlines() if start.match(line)]


@pytest.fixture
def counted(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    """What the cost meter of a job is told, in the order it is told."""
    told: list[tuple[Any, ...]] = []

    class Tells(CostMeter):
        def count(self, workers: int, workers_a_second: float | None = None) -> None:
            told.append(("count", workers, workers_a_second))
            super().count(workers, workers_a_second)

        def add(self, seconds: float, worker_second: float | None = None) -> None:
            told.append(("add", worker_second))
            super().add(seconds, worker_second)

        def add_containers(self, new: int, worker_second: float | None = None) -> None:
            told.append(("containers", new, worker_second))
            super().add_containers(new, worker_second)

    monkeypatch.setattr(modal_app, "CostMeter", Tells)
    return told


def test_job_that_names_two_cards_asks_for_each_worker_with_the_first() -> None:
    fast, slow = asks_of_a_job(BOTH)

    assert (fast.gpu, fast.words) == (FAST, "with the GPU RTX-PRO-6000")
    assert (slow.gpu, slow.words) == (SLOW, "with the GPU L40S")
    assert (fast.regions, slow.regions) == ((), ())
    assert (fast.second, slow.second) == (worker_second(FAST), worker_second(SLOW))
    assert fast.second == pytest.approx(0.00091216)
    assert slow.second == pytest.approx(0.00061216)


def test_job_that_names_one_card_has_one_way_to_ask_for_a_worker() -> None:
    (only,) = asks_of_a_job(SLOW)

    assert (only.gpu, only.second) == (SLOW, worker_second(SLOW))


def test_job_that_names_three_cards_asks_with_each_at_its_own_price() -> None:
    asks = asks_of_a_job(ALL_THREE, 12396)

    assert [ask.gpu for ask in asks] == [FAST, SLOW, TO_BE_HAD]
    assert [ask.second for ask in asks] == [
        worker_second(card, 12396) for card in (FAST, SLOW, TO_BE_HAD)
    ]
    assert asks[2].words == "with the GPU A10"
    assert worker_second(TO_BE_HAD) == pytest.approx(0.00037616)


def test_chunk_whose_first_card_comes_is_not_called_with_the_second(
    storage: LocalFolderStorage,
) -> None:
    workers = WorkersWithCards(Clock(), {FAST: 48.0, SLOW: 0.0}, rounds=60)

    results = rendered(storage, workers)

    assert results == [[1, 2], [3, 4]]
    assert workers.asked_for == [{"gpu": FAST, "volumes": {}}]
    assert workers.went(FAST) == [1, 3]
    assert [call for call in workers.calls if call.cancelled] == []


def test_chunk_whose_first_card_does_not_come_within_a_minute_is_called_with_the_second(
    storage: LocalFolderStorage, capsys: pytest.CaptureFixture[str]
) -> None:
    workers = WorkersWithCards(
        Clock(), {FAST: {1: 10.0, 3: NEVER}, SLOW: 5.0}, rounds=90
    )

    results = rendered(storage, workers)

    first, waited, again = workers.calls
    assert NEXT_CARD_SECONDS == 60
    assert results == [[1, 2], [3, 4]]
    assert [(call.start, call.card) for call in workers.calls] == [
        (1, FAST),
        (3, FAST),
        (3, SLOW),
    ]
    assert (first.cancelled, waited.cancelled, again.cancelled) == (False, True, False)
    a_card_last_came = 10.0
    since_then = again.went - a_card_last_came
    assert 60 + LIST_CATCHES_UP_SECONDS <= since_then < 60 + 2 * LIST_CATCHES_UP_SECONDS
    assert workers.asked_for == [
        {"gpu": FAST, "volumes": {}},
        {"gpu": SLOW, "volumes": {}},
    ]
    assert workers.told_gpu_backends == ["OPTIX", "OPTIX", "OPTIX"]
    told = lines_of(capsys.readouterr().out)
    said = (
        "frames 3 to 4: no worker took the chunk within 60 seconds with the GPU "
        "RTX-PRO-6000, so it is called again with the GPU L40S"
    )
    assert told.count(said) == 1
    assert told[told.index(said) + 1 :][:2] == [
        "frames 3 to 4: the job process starts the call of the chunk",
        "frames 3 to 4: the call of the chunk is started, fc-3",
    ]


def test_chunk_goes_on_to_the_third_card_when_neither_of_the_first_two_comes(
    storage: LocalFolderStorage, capsys: pytest.CaptureFixture[str]
) -> None:
    workers = WorkersWithCards(
        Clock(), {FAST: NEVER, SLOW: NEVER, TO_BE_HAD: 3.0}, rounds=3
    )

    results = rendered(storage, workers, gpu=ALL_THREE)

    assert results == [[1, 2], [3, 4]]
    assert [(call.start, call.card, call.cancelled) for call in workers.calls] == [
        (1, FAST, True),
        (3, FAST, True),
        (1, SLOW, True),
        (3, SLOW, True),
        (1, TO_BE_HAD, False),
        (3, TO_BE_HAD, False),
    ]
    first, _, second, _, third, _ = workers.calls
    a_wait = 60 + LIST_CATCHES_UP_SECONDS
    assert a_wait <= second.went - first.went < a_wait + LIST_CATCHES_UP_SECONDS
    assert a_wait <= third.went - second.went < a_wait + LIST_CATCHES_UP_SECONDS
    assert [options["gpu"] for options in workers.asked_for] == [FAST, SLOW, TO_BE_HAD]
    told = lines_of(capsys.readouterr().out)
    assert (
        told.count(
            "frames 1 to 2: no worker took the chunk within 60 seconds with the GPU "
            "RTX-PRO-6000, so it is called again with the GPU L40S"
        )
        == 1
    )
    assert (
        told.count(
            "frames 1 to 2: no worker took the chunk within 60 seconds with the GPU "
            "L40S, so it is called again with the GPU A10"
        )
        == 1
    )


def test_chunk_waits_a_minute_from_when_a_card_last_came_to_the_job(
    storage: LocalFolderStorage,
) -> None:
    three_workers = replace(THREE_CHUNKS, max_workers=3)
    workers = WorkersWithCards(
        Clock(), {FAST: {1: 10.0, 3: 50.0, 5: NEVER}, SLOW: 5.0}, rounds=200
    )

    rendered(storage, workers, spec=three_workers)

    *_, again = workers.calls
    assert [(call.start, call.card) for call in workers.calls] == [
        (1, FAST),
        (3, FAST),
        (5, FAST),
        (5, SLOW),
    ]
    since_the_last_card = again.went - 50.0
    assert since_the_last_card >= 60 + LIST_CATCHES_UP_SECONDS
    assert since_the_last_card < 60 + 2 * LIST_CATCHES_UP_SECONDS


def test_card_that_takes_a_withdrawn_call_late_does_not_keep_its_chunk_from_the_third_card(
    storage: LocalFolderStorage,
) -> None:
    """The start it writes names the call that was withdrawn, not the call that is out."""
    workers = WorkersWithCards(
        Clock(),
        {FAST: {1: 10.0, 3: 90.0}, SLOW: NEVER, TO_BE_HAD: 5.0},
        rounds=300,
        withdrawn_calls_are_taken=True,
    )

    results = rendered(storage, workers, gpu=ALL_THREE, named=workers.named)

    _, withdrawn, waited, rendered_on = workers.calls
    assert results == [[1, 2], [3, 4]]
    assert [(call.start, call.card) for call in workers.calls] == [
        (1, FAST),
        (3, FAST),
        (3, SLOW),
        (3, TO_BE_HAD),
    ]
    assert withdrawn.cancelled and waited.cancelled
    assert waited.went < 90.0 < rendered_on.went
    assert workers.named(SECOND) == rendered_on.object_id
    a_minute_with_the_second_card = rendered_on.went - waited.went
    assert a_minute_with_the_second_card >= 60 + LIST_CATCHES_UP_SECONDS
    assert a_minute_with_the_second_card < 60 + 2 * LIST_CATCHES_UP_SECONDS


def test_start_written_for_a_withdrawn_call_is_counted_as_no_worker(
    storage: LocalFolderStorage, counted: list[tuple[Any, ...]]
) -> None:
    workers = WorkersWithCards(
        Clock(),
        {FAST: {1: 10.0, 3: 90.0}, SLOW: NEVER, TO_BE_HAD: 5.0},
        rounds=300,
        withdrawn_calls_are_taken=True,
    )

    rendered(storage, workers, gpu=ALL_THREE, named=workers.named)

    fast, to_be_had = worker_second(FAST), worker_second(TO_BE_HAD)
    counts = {
        (told[1], round(told[2], 8))
        for told in counted
        if told[0] == "count" and told[1]
    }
    assert counts == {
        (1, round(fast, 8)),
        (1, round(to_be_had, 8)),
        (2, round(fast + to_be_had, 8)),
    }


def test_container_that_takes_a_call_withdrawn_for_the_next_card_is_stopped_and_counted(
    storage: LocalFolderStorage,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    took: list[int] = []

    class Tells(CostMeter):
        def took_a_cancelled_call(self, containers: int) -> None:
            took.append(containers)
            super().took_a_cancelled_call(containers)

    monkeypatch.setattr(modal_app, "CostMeter", Tells)
    workers = WorkersWithCards(
        Clock(),
        {FAST: {1: 10.0, 3: 90.0}, SLOW: NEVER, TO_BE_HAD: 5.0},
        rounds=300,
        withdrawn_calls_are_taken=True,
    )

    rendered(storage, workers, gpu=ALL_THREE, named=workers.named)

    _, withdrawn, waited, _ = workers.calls
    lines = lines_of(capsys.readouterr().out)
    assert (withdrawn.card, waited.card) == (FAST, SLOW)
    assert (
        f"the worker container ta-of-{withdrawn.object_id} has no chunk left and is "
        "stopped"
    ) in lines
    assert (
        "a container took a call after it was cancelled, is stopped, and is counted "
        f"as one that rendered nothing: the call {withdrawn.object_id}"
    ) in lines
    assert not any(waited.object_id in line for line in lines if "took a call" in line)
    assert took == [1]


def test_worker_is_told_the_card_it_was_asked_for_with_and_not_the_first_of_the_job(
    storage: LocalFolderStorage,
) -> None:
    workers = WorkersWithCards(
        Clock(), {FAST: {1: 10.0}, SLOW: NEVER, TO_BE_HAD: 5.0}, rounds=3
    )

    rendered(storage, workers, gpu=ALL_THREE)

    assert workers.told_cards == [
        (1, FAST),
        (3, FAST),
        (3, SLOW),
        (3, TO_BE_HAD),
    ]


def test_kernels_are_compiled_for_later_jobs_for_each_card_a_chunk_went_on_to(
    storage: LocalFolderStorage,
) -> None:
    asked_for: list[tuple[str, str, int]] = []

    def kernels_for_later(card: str, blender_version: str) -> None:
        asked_for.append((card, blender_version, len(workers.calls)))

    workers = WorkersWithCards(Clock(), {FAST: {1: 10.0}, SLOW: 5.0}, rounds=3)

    rendered(storage, workers, gpu=ALL_THREE, kernels_for_later=kernels_for_later)

    assert asked_for == [(FAST, "5.2.5", 0), (SLOW, "5.2.5", 2)]
    assert workers.went(TO_BE_HAD) == []


def test_no_kernels_are_compiled_for_a_job_whose_scene_needs_none(
    storage: LocalFolderStorage,
) -> None:
    asked_for: list[str] = []
    workers = WorkersWithCards(Clock(), {FAST: NEVER, SLOW: 5.0}, rounds=3)

    rendered(
        storage,
        workers,
        kernels_of_use=lambda: False,
        kernels_for_later=lambda card, blender_version: asked_for.append(card),
    )

    assert workers.went(SLOW) == [1, 3]
    assert asked_for == []


def test_cards_are_asked_for_in_the_order_the_job_names_them(
    storage: LocalFolderStorage,
) -> None:
    workers = WorkersWithCards(Clock(), {SLOW: NEVER, FAST: 5.0}, rounds=3)

    results = rendered(storage, workers, gpu=f"{SLOW},{FAST}")

    assert results == [[1, 2], [3, 4]]
    assert [(call.start, call.card) for call in workers.calls] == [
        (1, SLOW),
        (3, SLOW),
        (1, FAST),
        (3, FAST),
    ]


def test_chunk_of_a_job_with_one_card_waits_for_it_however_long(
    storage: LocalFolderStorage,
) -> None:
    workers = WorkersWithCards(Clock(), {FAST: 500.0}, rounds=3)

    results = rendered(storage, workers, gpu=FAST)

    assert results == [[1, 2], [3, 4]]
    assert workers.clock.now >= 500
    assert workers.asked_for == [{"gpu": FAST, "volumes": {}}]
    assert len(workers.calls) == 2


def test_chunk_whose_last_card_does_not_come_waits_for_it(
    storage: LocalFolderStorage,
) -> None:
    workers = WorkersWithCards(Clock(), {FAST: NEVER, SLOW: 400.0}, rounds=3)

    results = rendered(storage, workers)

    assert results == [[1, 2], [3, 4]]
    assert workers.went(SLOW) == [1, 3]
    assert len(workers.calls) == 4


def test_free_worker_takes_its_next_chunk_with_the_card_it_has(
    storage: LocalFolderStorage,
) -> None:
    workers = WorkersWithCards(
        Clock(), {FAST: {1: NEVER, 3: NEVER, 5: NEVER}, SLOW: 5.0}, rounds=3
    )

    results = rendered(storage, workers, spec=THREE_CHUNKS)

    assert results == [[1, 2], [3, 4], [5, 6]]
    assert workers.went(FAST) == [1, 3]
    assert workers.went(SLOW) == [1, 3, 5]


def test_seconds_a_chunk_waits_for_its_first_card_can_be_set(
    storage: LocalFolderStorage,
) -> None:
    workers = WorkersWithCards(Clock(), {FAST: NEVER, SLOW: 0.0}, rounds=3)

    rendered(storage, workers, next_card_seconds=5.0)

    waited, _, again, _ = workers.calls
    assert 5 + LIST_CATCHES_UP_SECONDS <= again.went - waited.went < 5 + 20


def test_seconds_of_the_second_try_in_regions_do_not_move_the_wait_for_a_card(
    storage: LocalFolderStorage,
) -> None:
    workers = WorkersWithCards(Clock(), {FAST: 30.0, SLOW: 0.0}, rounds=3)

    rendered(storage, workers, second_try_seconds=1.0)

    assert workers.went(SLOW) == []


def test_chunks_of_a_job_with_two_cards_are_called_once_where_modal_lists_no_calls(
    storage: LocalFolderStorage,
) -> None:
    workers = WorkersWithCards(Clock(), {FAST: 200.0, SLOW: 0.0}, rounds=3)

    results = render_on_workers(
        storage,
        "job-a",
        BOTH,
        SPEC,
        SPEC.chunks(),
        tasks={"5.2.5": workers},
        clock=workers.clock,
    )

    assert results == [[1, 2], [3, 4]]
    assert workers.went(SLOW) == []


def test_each_worker_is_counted_at_the_price_of_the_card_it_has(
    storage: LocalFolderStorage, counted: list[tuple[Any, ...]]
) -> None:
    workers = WorkersWithCards(
        Clock(), {FAST: {1: 10.0, 3: NEVER}, SLOW: 5.0}, rounds=200
    )

    rendered(storage, workers)

    fast, slow = worker_second(FAST), worker_second(SLOW)
    a_second = [told[1:] for told in counted if told[0] == "count"]
    assert list(dict.fromkeys(a_second)) == [
        (0, 0),
        (1, fast),
        (2, fast + slow),
        (1, slow),
    ]
    assert [told[1:] for told in counted if told[0] == "containers"] == [
        (1, fast),
        (1, slow),
    ]
    assert [told[1] for told in counted if told[0] == "add"] == [fast, slow]


def test_chunk_that_waits_for_a_card_costs_nothing_and_is_not_counted_at_either_price(
    storage: LocalFolderStorage, counted: list[tuple[Any, ...]]
) -> None:
    workers = WorkersWithCards(Clock(), {FAST: NEVER, SLOW: 100.0}, rounds=3)

    rendered(storage, workers)

    slow = worker_second(SLOW)
    a_second = [told[1:] for told in counted if told[0] == "count"]
    assert {(0, 0), (2, 2 * slow)} <= set(a_second)
    assert set(a_second) <= {(0, 0), (2, 2 * slow), (1, slow)}
    waited = [at for at in a_second if at == (0, 0)]
    assert len(waited) > 100


def test_job_reaches_its_cost_limit_later_on_the_cheaper_card(
    storage: LocalFolderStorage,
) -> None:
    def seconds_until_the_limit(comes_after: Mapping[str, float]) -> float:
        workers = WorkersWithCards(Clock(), comes_after, rounds=100_000)
        with pytest.raises(JobFailedError, match="reached its cost limit"):
            rendered(
                storage,
                workers,
                spec=replace(SPEC, max_cost=0.5),
                with_a_frame=lambda chunks: True,
            )
        return workers.clock.now

    held = 2 * STOPPED_SECONDS
    on_the_fast_card = seconds_until_the_limit({FAST: 0.0, SLOW: 0.0})
    on_the_slow_card = seconds_until_the_limit({FAST: NEVER, SLOW: 0.0})

    fast, slow = worker_second(FAST), worker_second(SLOW)
    assert on_the_fast_card == pytest.approx(
        (0.5 - held * fast) / (JOB_SECOND + 2 * fast), abs=2
    )
    waited = NEXT_CARD_SECONDS + LIST_CATCHES_UP_SECONDS
    assert on_the_slow_card - waited == pytest.approx(
        (0.5 - held * slow - waited * JOB_SECOND) / (JOB_SECOND + 2 * slow), abs=6
    )
    assert on_the_slow_card > 1.4 * on_the_fast_card


def test_limit_of_a_job_with_two_cards_must_be_above_what_the_dearer_one_holds(
    storage: LocalFolderStorage,
) -> None:
    between = 2 * STOPPED_SECONDS * (worker_second(FAST) + worker_second(SLOW)) / 2
    low = replace(SPEC, max_cost=between)

    for gpu in (BOTH, f"{SLOW},{FAST}", FAST):
        workers = WorkersWithCards(Clock(), {FAST: 0.0, SLOW: 0.0})
        with pytest.raises(JobFailedError, match="is not above what is held of it"):
            rendered(storage, workers, gpu=gpu, spec=low)
        assert workers.calls == []

    workers = WorkersWithCards(Clock(), {FAST: 0.0, SLOW: 0.0}, rounds=100_000)
    with pytest.raises(JobFailedError, match="reached its cost limit"):
        rendered(storage, workers, gpu=SLOW, spec=low)


class KeepsFrameTimes(WorkersWithCards):
    """Workers whose first chunk on the slow card has its three frames when it is asked."""

    def frame_times(self) -> list[float] | None:
        on_the_slow_card = [
            call for call in self.calls if call.card == SLOW and call.taken
        ]
        return [10.0, 12.0, 14.0] if on_the_slow_card else None


class TellsWhileAChunkWaits(WorkersWithCards):
    """Workers whose first chunk has its three frames once another waits for the slow card."""

    def frame_times(self) -> list[float] | None:
        waits_for_the_slow_card = [call for call in self.calls if call.card == SLOW]
        return [10.0, 12.0, 14.0] if waits_for_the_slow_card else None


def estimate_of(
    storage: LocalFolderStorage,
    monkeypatch: pytest.MonkeyPatch,
    comes_after: Mapping[str, float | Mapping[int, float]],
    spec: JobSpec = SPEC,
    workers_of: type[KeepsFrameTimes | TellsWhileAChunkWaits] = KeepsFrameTimes,
) -> tuple[list[Estimate], list[float]]:
    prices: list[float] = []
    estimate_from = modal_app.estimate_from

    def estimate(*given: Any, **named: Any) -> Estimate:
        prices.append(given[4])
        return estimate_from(*given, **named)

    monkeypatch.setattr(modal_app, "estimate_from", estimate)
    workers = workers_of(Clock(), comes_after, rounds=300)
    kept: list[Estimate] = []
    rendered(
        storage, workers, spec=spec, frame_times=workers.frame_times, keep=kept.append
    )
    return kept, prices


def test_estimate_takes_a_worker_at_the_mean_price_of_the_cards_at_work(
    storage: LocalFolderStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, prices = estimate_of(
        storage, monkeypatch, {FAST: {1: 10.0, 3: NEVER}, SLOW: 5.0}
    )

    assert prices == [pytest.approx((worker_second(FAST) + worker_second(SLOW)) / 2)]


def test_estimate_leaves_out_the_price_of_a_card_a_chunk_only_waits_for(
    storage: LocalFolderStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, prices = estimate_of(
        storage,
        monkeypatch,
        {FAST: {1: 10.0}, SLOW: 400.0},
        workers_of=TellsWhileAChunkWaits,
    )

    assert prices == [worker_second(FAST)]


def test_job_stopped_at_its_estimate_does_not_name_a_card_a_chunk_only_waits_for(
    storage: LocalFolderStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    many_frames = replace(SPEC, frame_end=4000, chunk_size=2000, max_cost=1.0)

    with pytest.raises(JobFailedError) as stopped:
        estimate_of(
            storage,
            monkeypatch,
            {FAST: {1: 10.0}, SLOW: NEVER},
            spec=many_frames,
            workers_of=TellsWhileAChunkWaits,
        )

    assert str(stopped.value).startswith(
        "The first 3 frames took 2 seconds each on workers with the GPU "
        "RTX-PRO-6000. At that rate the whole job costs about $"
    )


def test_estimate_of_a_job_whose_workers_all_have_the_second_card_takes_its_price(
    storage: LocalFolderStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, prices = estimate_of(storage, monkeypatch, {FAST: NEVER, SLOW: 5.0})

    assert prices == [worker_second(SLOW)]


@pytest.mark.parametrize(
    ("comes_after", "on_workers_with"),
    [
        ({FAST: {1: 10.0}, SLOW: 5.0}, "the GPUs RTX-PRO-6000 and L40S"),
        ({FAST: NEVER, SLOW: 5.0}, "the GPU L40S"),
    ],
    ids=["both cards at work", "the second card alone"],
)
def test_job_stopped_at_its_estimate_names_the_cards_its_workers_had(
    storage: LocalFolderStorage,
    monkeypatch: pytest.MonkeyPatch,
    comes_after: Mapping[str, float | Mapping[int, float]],
    on_workers_with: str,
) -> None:
    many_frames = replace(SPEC, frame_end=4000, chunk_size=2000, max_cost=1.0)

    with pytest.raises(JobFailedError) as stopped:
        estimate_of(storage, monkeypatch, comes_after, spec=many_frames)

    assert str(stopped.value).startswith(
        f"The first 3 frames took 2 seconds each on workers with {on_workers_with}. "
        "At that rate the whole job costs about $"
    )


def test_workers_of_both_cards_ask_for_the_memory_of_large_frames(
    storage: LocalFolderStorage,
) -> None:
    workers = WorkersWithCards(Clock(), {FAST: NEVER, SLOW: 5.0}, rounds=3)

    rendered(storage, workers, frame_size=lambda: (4096, 3072))

    assert workers.asked_for == [
        {"gpu": FAST, "volumes": {}, "memory": 12396},
        {"gpu": SLOW, "volumes": {}, "memory": 12396},
    ]


def test_job_process_takes_the_cards_of_the_job_from_its_job_json(
    storage: LocalFolderStorage,
) -> None:
    workers = WorkersWithCards(Clock(), {FAST: 0.0, SLOW: 0.0}, rounds=1)
    storage.put(spec_key("job-a"), replace(SPEC, gpu=BOTH).to_json().encode())

    run_job_on_workers(storage, "job-a", tasks={"5.2.5": workers})

    assert workers.asked_for == [{"gpu": FAST, "volumes": {}}]
    assert workers.went(FAST) == [1, 3]
    assert workers.told_gpu_backends == ["OPTIX", "OPTIX"]
