import re
from collections.abc import Callable, Mapping
from dataclasses import replace
from functools import partial
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest

from berd.backends import chunk_calls, chunk_start, modal_app, modal_containers
from berd.backends.cost_limit import STOPPED_SECONDS, CostMeter
from berd.backends.job_count import CountOfAJob, Kept
from berd.backends.job_gpus import NEXT_CARD_SECONDS, NEXT_CARD_SOONER_SECONDS
from berd.backends.job_process import JobFailedError
from berd.backends.modal_app import (
    JOB_SECOND,
    asks_of_a_job,
    render_on_workers,
    run_job_on_workers,
    worker_second,
)
from berd.backends.modal_regions import LIST_CATCHES_UP_SECONDS
from berd.backends.modal_starts import ListedStart
from berd.core.job import (
    Chunk,
    Estimate,
    JobSpec,
    frame_key,
    spec_key,
    video_seconds,
)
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
        self.cancelled_at: float | None = None
        self.failed_at: float | None = None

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
            self.workers.rendering_at[self.workers.clock.now] = len(
                [call for call in self.workers.running() if call.taken]
            )
        ended_by_modal = self.workers.modal_fails.get((self.card, self.start))
        if ended_by_modal and self.workers.clock.now >= ended_by_modal[0]:
            self.fails()
            raise ended_by_modal[1]
        if not self.taken or self.rounds_left:
            self.rounds_left -= 1 if self.taken else 0
            raise TimeoutError
        failure = self.workers.failure_of(self)
        if failure:
            self.fails()
            raise failure
        self.workers.done.append(self)
        return [*self.chunk.frames]

    def fails(self) -> None:
        if self.failed_at is None:
            self.failed_at = self.workers.clock.now

    def cancel(self) -> None:
        if not self.cancelled:
            self.cancelled_at = self.workers.clock.now
        self.cancelled = True

    @property
    def took_it_at(self) -> float:
        return self.went + self.workers.comes(self)

    @property
    def wrote_its_start(self) -> bool:
        """A container took the call before it was cancelled, or all the same where they do."""
        in_time = self.cancelled_at is None or self.took_it_at <= self.cancelled_at
        return self.taken_for() >= 0 and (
            in_time or self.workers.withdrawn_calls_are_taken
        )

    def frames_stored(self) -> list[int]:
        """The frames its worker has stored: one after the other, evenly over its rounds.

        A worker whose call fails has stored none.
        """
        if not self.wrote_its_start or self.workers.failure_of(self):
            return []
        frames = [*self.chunk.frames]
        done = self.workers.rounds - self.rounds_left
        return frames[: len(frames) * done // max(1, self.workers.rounds)]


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

    `fails_with` has the failure of the calls with a card, or of the call of
    one chunk with a card, named by the card and the first frame of the chunk.
    Such a call fails when its worker has rendered for its rounds.
    `modal_fails` has, for the call of one chunk with a card, the second
    from which Modal answers with a failure for it, taken by a container or not.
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
        self.stopped: list[str] = []
        self.stopped_at: list[float] = []
        self.rendering_at: dict[float, int] = {}
        self.fails_with: dict[str | tuple[str, int], Exception] = {}
        self.modal_fails: dict[tuple[str, int], tuple[float, Exception]] = {}
        self.same_container: dict[str, str] = {}

    def failure_of(self, call: CallOnACard) -> Exception | None:
        of_its_chunk = self.fails_with.get((call.card, call.start))
        return of_its_chunk or self.fails_with.get(call.card)

    def comes(self, call: CallOnACard) -> float:
        after = self.comes_after[call.card]
        return after.get(call.start, NEVER) if isinstance(after, Mapping) else after

    def with_options(self, **options: Any) -> WithACard:
        self.asked_for.append(options)
        return WithACard(self, options)

    def running(self) -> list[CallOnACard]:
        return [
            call
            for call in self.calls
            if call not in self.done and not call.cancelled and call.failed_at is None
        ]

    def container_of(self, call: CallOnACard) -> str:
        """The container that took a call: one of its own, or the one `same_container` names for it."""
        return self.same_container.get(call.object_id, f"ta-of-{call.object_id}")

    def listed(self, function_id: str, calls: int) -> dict[str, set[str]]:
        return {
            call.object_id: {self.container_of(call)}
            for call in self.calls
            if f"fu-{call.card}" == function_id and call.taken_for() >= 0
        }

    def wrote_a_start(self) -> dict[Chunk, CallOnACard]:
        """The start mark of each chunk: the call whose container wrote it last."""
        wrote = [call for call in self.calls if call.wrote_its_start]
        wrote.sort(key=lambda call: call.took_it_at)
        return {call.chunk: call for call in wrote}

    def frame_keys(self) -> list[str]:
        return [
            frame_key("job-a", frame)
            for call in self.calls
            for frame in call.frames_stored()
        ]

    def started(self) -> dict[Chunk, float]:
        return {chunk: call.taken_for() for chunk, call in self.wrote_a_start().items()}

    def named(self, chunk: Chunk) -> str | None:
        wrote = self.wrote_a_start().get(chunk)
        return wrote.object_id if wrote else None

    def container(self, chunk: Chunk) -> str | None:
        wrote = self.wrote_a_start().get(chunk)
        return self.container_of(wrote) if wrote else None

    def went(self, card: str) -> list[int]:
        return [call.start for call in self.calls if call.card == card]

    def stops(self, container: str) -> None:
        self.stopped.append(container)
        self.stopped_at.append(self.clock.now)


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
        container=workers.container,
        **{
            "containers_listed": workers.listed,
            "started": workers.started,
            "named": workers.named,
            "frame_keys": workers.frame_keys,
            "stop_worker": workers.stops,
            **settings,
        },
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

        def took_a_cancelled_call(self, containers: int) -> None:
            told.append(("came late", containers))
            super().took_a_cancelled_call(containers)

    monkeypatch.setattr(modal_app, "CostMeter", Tells)
    return told


def came_late(counted: list[tuple[Any, ...]]) -> list[int]:
    """The containers the cost meter was told came late, each time it was told."""
    return [told[1] for told in counted if told[0] == "came late"]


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
    workers = WorkersWithCards(Clock(), {FAST: 15.0, SLOW: 0.0}, rounds=60)

    results = rendered(storage, workers)

    assert results == [[1, 2], [3, 4]]
    assert workers.asked_for == [{"gpu": FAST, "volumes": {}}]
    assert workers.went(FAST) == [1, 3]
    assert [call for call in workers.calls if call.cancelled] == []


def never_without_a_call(workers: WorkersWithCards, chunk: Chunk) -> bool:
    """Whether, whenever a call of the chunk was ended, another call of it was out."""
    of_the_chunk = [call for call in workers.calls if call.chunk == chunk]
    gave_the_result = [call for call in of_the_chunk if call in workers.done]
    for ended in of_the_chunk:
        if ended.cancelled_at is None or ended in gave_the_result:
            continue
        others = [
            call
            for call in of_the_chunk
            if call is not ended
            and call.went <= ended.cancelled_at
            and (call.cancelled_at is None or call.cancelled_at > ended.cancelled_at)
        ]
        ended_already = any(
            call.went <= ended.cancelled_at and call in gave_the_result
            for call in of_the_chunk
        )
        if not others and not ended_already:
            return False
    return len(gave_the_result) == 1


def test_chunk_whose_first_card_does_not_come_within_a_minute_is_called_with_the_second_as_well(
    storage: LocalFolderStorage, capsys: pytest.CaptureFixture[str]
) -> None:
    workers = WorkersWithCards(
        Clock(), {FAST: {1: 10.0, 3: NEVER}, SLOW: 5.0}, rounds=90
    )

    results = rendered(storage, workers)

    first, stays, beside = workers.calls
    assert NEXT_CARD_SECONDS == 60
    assert results == [[1, 2], [3, 4]]
    assert [(call.start, call.card) for call in workers.calls] == [
        (1, FAST),
        (3, FAST),
        (3, SLOW),
    ]
    since_its_call = beside.went - stays.went
    assert since_its_call >= 60 + LIST_CATCHES_UP_SECONDS
    assert since_its_call < 60 + 2 * LIST_CATCHES_UP_SECONDS
    assert (first.cancelled, beside.cancelled) == (False, False)
    assert stays.cancelled_at is not None
    assert stays.cancelled_at > beside.took_it_at
    assert never_without_a_call(workers, SECOND)
    assert workers.asked_for == [
        {"gpu": FAST, "volumes": {}},
        {"gpu": SLOW, "volumes": {}},
    ]
    assert workers.told_gpu_backends == ["OPTIX", "OPTIX", "OPTIX"]
    told = lines_of(capsys.readouterr().out)
    said = (
        "frames 3 to 4: no worker took the chunk within 60 seconds with the GPU "
        "RTX-PRO-6000, so it is called again with the GPU L40S, and it stays "
        "called with the GPU RTX-PRO-6000"
    )
    assert told.count(said) == 1
    assert told[told.index(said) + 1 :][:2] == [
        "frames 3 to 4: the job process starts the call of the chunk",
        "frames 3 to 4: the call of the chunk is started, fc-3",
    ]


def test_fast_card_that_comes_after_its_chunk_went_on_takes_the_chunk_from_the_slower_one(
    storage: LocalFolderStorage, capsys: pytest.CaptureFixture[str]
) -> None:
    workers = WorkersWithCards(
        Clock(), {FAST: {1: 10.0, 3: 200.0}, SLOW: 5.0}, rounds=300
    )

    results = rendered(storage, workers)

    _, fast, slow = workers.calls
    assert results == [[1, 2], [3, 4]]
    assert (fast.card, slow.card) == (FAST, SLOW)
    assert slow.took_it_at < fast.took_it_at == 200.0
    assert fast.cancelled_at is None
    assert 200.0 <= slow.cancelled_at <= 200.0 + 2 * LOOK_SECONDS
    assert [call.card for call in workers.done if call.chunk == SECOND] == [FAST]
    assert never_without_a_call(workers, SECOND)
    assert workers.stopped[0] == f"ta-of-{slow.object_id}"
    assert workers.stopped_at[0] <= slow.cancelled_at + LOOK_SECONDS
    told = lines_of(capsys.readouterr().out)
    assert not any("came for a call after it was ended" in line for line in told)
    assert (
        told.count(
            "frames 3 to 4: a worker with the GPU RTX-PRO-6000 has started on the "
            "chunk, so its call with the GPU L40S is ended"
        )
        == 1
    )


def test_slow_worker_that_modal_lists_late_is_stopped_then_and_is_no_container_that_took_an_ended_call(
    storage: LocalFolderStorage, capsys: pytest.CaptureFixture[str]
) -> None:
    workers = WorkersWithCards(
        Clock(), {FAST: {1: 10.0, 3: 200.0}, SLOW: 5.0}, rounds=300
    )

    def listed_behind(function_id: str, calls: int) -> dict[str, set[str]]:
        listed = workers.listed(function_id, calls)
        if 200 <= workers.clock.now < 215:
            listed.pop("fc-3", None)
        return listed

    rendered(storage, workers, containers_listed=listed_behind)

    _, _, slow = workers.calls
    told = lines_of(capsys.readouterr().out)
    stopped = workers.stopped.index(f"ta-of-{slow.object_id}")
    assert slow.object_id == "fc-3"
    assert workers.stopped_at[stopped] >= 215
    assert not any("came for a call after it was ended" in line for line in told)


def test_call_that_was_ended_while_it_waited_is_asked_about_no_more_for_the_next_card(
    storage: LocalFolderStorage,
) -> None:
    """Modal is asked for it again as for a withdrawn call, 20 and 40 seconds later, and then after 80."""
    asked_at: list[float] = []
    workers = WorkersWithCards(
        Clock(), {FAST: {1: 10.0, 3: 80.0}, SLOW: NEVER, TO_BE_HAD: NEVER}, rounds=300
    )

    def listed(function_id: str, calls: int) -> dict[str, set[str]]:
        asked_at.append(workers.clock.now)
        return workers.listed(function_id, calls)

    rendered(storage, workers, gpu=ALL_THREE, containers_listed=listed)

    _, fast, ended = workers.calls
    its_wait = ended.went + NEXT_CARD_SOONER_SECONDS
    assert ended.card == SLOW
    assert ended.cancelled_at < its_wait - LOOK_SECONDS
    assert [at for at in asked_at if ended.cancelled_at + 3 <= at <= its_wait + 4] == []
    assert fast.cancelled_at is None


def test_slow_worker_with_one_frame_left_keeps_its_chunk_and_the_call_for_the_fast_card_is_ended(
    storage: LocalFolderStorage, capsys: pytest.CaptureFixture[str]
) -> None:
    workers = WorkersWithCards(
        Clock(), {FAST: {1: 10.0, 3: 250.0}, SLOW: 5.0}, rounds=300
    )

    results = rendered(storage, workers)

    _, fast, slow = workers.calls
    has_one_frame_left = slow.took_it_at + 150
    assert results == [[1, 2], [3, 4]]
    assert slow.cancelled_at is None
    assert has_one_frame_left <= fast.cancelled_at <= has_one_frame_left + 4
    assert fast.cancelled_at < 250.0
    assert [call.card for call in workers.done if call.chunk == SECOND] == [SLOW]
    assert never_without_a_call(workers, SECOND)
    told = lines_of(capsys.readouterr().out)
    assert (
        told.count(
            "frames 3 to 4: a worker with the GPU L40S has one frame of the chunk "
            "left, so its call with the GPU RTX-PRO-6000 is ended"
        )
        == 1
    )


def test_fast_card_takes_a_chunk_while_its_slow_worker_has_two_frames_left(
    storage: LocalFolderStorage,
) -> None:
    three_frames = replace(SPEC, frame_end=6, chunk_size=3)
    workers = WorkersWithCards(
        Clock(), {FAST: {1: 10.0, 4: 200.0}, SLOW: 5.0}, rounds=300
    )

    results = rendered(storage, workers, spec=three_frames)

    _, fast, slow = workers.calls
    assert results == [[1, 2, 3], [4, 5, 6]]
    assert slow.took_it_at + 100 < fast.took_it_at < slow.took_it_at + 200
    assert slow.cancelled_at is not None
    assert fast.cancelled_at is None
    assert [call.card for call in workers.done if call.chunk == Chunk(4, 6)] == [FAST]


def test_chunk_goes_on_to_the_third_card_when_neither_of_the_first_two_comes(
    storage: LocalFolderStorage, capsys: pytest.CaptureFixture[str]
) -> None:
    workers = WorkersWithCards(
        Clock(), {FAST: NEVER, SLOW: NEVER, TO_BE_HAD: 3.0}, rounds=30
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
    assert NEXT_CARD_SOONER_SECONDS == 20
    assert 20 <= second.went - first.went < 20 + 2 * LOOK_SECONDS
    assert 20 <= third.went - second.went < 20 + 2 * LOOK_SECONDS
    assert first.cancelled_at > third.took_it_at
    assert second.cancelled_at > third.took_it_at
    assert never_without_a_call(workers, FIRST)
    assert never_without_a_call(workers, SECOND)
    assert [options["gpu"] for options in workers.asked_for] == [FAST, SLOW, TO_BE_HAD]
    told = lines_of(capsys.readouterr().out)
    assert (
        told.count(
            "frames 1 to 2: no worker took the chunk within 20 seconds with the GPU "
            "RTX-PRO-6000, so it is called again with the GPU L40S, and it stays "
            "called with the GPU RTX-PRO-6000"
        )
        == 1
    )
    assert (
        told.count(
            "frames 1 to 2: no worker took the chunk within 20 seconds with the GPU "
            "L40S, so it is called again with the GPU A10, and it stays called "
            "with the GPU L40S"
        )
        == 1
    )
    assert (
        told.count(
            "frames 1 to 2: a worker with the GPU A10 has one frame of the chunk "
            "left, so its call with the GPU RTX-PRO-6000 is ended"
        )
        == 1
    )
    assert (
        told.count(
            "frames 1 to 2: a worker with the GPU A10 has one frame of the chunk "
            "left, so its call with the GPU L40S is ended"
        )
        == 1
    )


def test_chunk_out_with_three_cards_goes_to_the_fastest_that_comes_and_then_to_a_faster_one(
    storage: LocalFolderStorage,
) -> None:
    workers = WorkersWithCards(
        Clock(),
        {FAST: {1: 10.0, 3: 400.0}, SLOW: {3: 200.0}, TO_BE_HAD: 5.0},
        rounds=900,
    )

    results = rendered(storage, workers, gpu=ALL_THREE)

    _, fast, slow, to_be_had = workers.calls
    assert results == [[1, 2], [3, 4]]
    assert [call.card for call in (fast, slow, to_be_had)] == [FAST, SLOW, TO_BE_HAD]
    assert to_be_had.took_it_at < slow.took_it_at < fast.took_it_at
    assert slow.took_it_at <= to_be_had.cancelled_at <= slow.took_it_at + 4
    assert fast.took_it_at <= slow.cancelled_at <= fast.took_it_at + 4
    assert fast.cancelled_at is None
    assert [call.card for call in workers.done if call.chunk == SECOND] == [FAST]
    assert never_without_a_call(workers, SECOND)
    assert workers.stopped[:2] == [
        f"ta-of-{to_be_had.object_id}",
        f"ta-of-{slow.object_id}",
    ]


def test_chunk_gets_its_next_card_a_minute_after_its_call_though_cards_still_come_to_the_job(
    storage: LocalFolderStorage,
) -> None:
    """Nothing is withdrawn for it, so a card that comes later still finds its call."""
    four_workers = replace(SPEC, frame_end=8, max_workers=4)
    workers = WorkersWithCards(
        Clock(),
        {FAST: {1: 10.0, 3: 10.0, 5: 50.0, 7: NEVER}, SLOW: 5.0},
        rounds=200,
    )

    rendered(storage, workers, spec=four_workers)

    *_, stays, beside = workers.calls
    assert [(call.start, call.card) for call in workers.calls] == [
        (1, FAST),
        (3, FAST),
        (5, FAST),
        (7, FAST),
        (7, SLOW),
    ]
    since_its_call = beside.went - stays.went
    assert since_its_call >= 60 + LIST_CATCHES_UP_SECONDS
    assert since_its_call < 60 + 2 * LIST_CATCHES_UP_SECONDS


FIFTY = replace(SPEC, frame_end=100, max_workers=50)
FIFTY_CHUNKS = FIFTY.chunks()
SOONER = (
    "{waiting} chunks wait for a worker with the GPU RTX-PRO-6000 and {came} such "
    "workers have come, so each is called with the GPU L40S after 20 seconds and "
    "not 60"
)


@pytest.fixture
def fifty_workers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fifty chunks are asked many more times than two before a job of them ends."""
    monkeypatch.setitem(globals(), "ROUNDS_AT_MOST", 2_000_000)


def first_card_comes(after: Mapping[int, float]) -> dict[int, float]:
    """For the chunks in their order, when the first card takes each; a chunk past the end, never."""
    return {
        chunk.start: after.get(place, NEVER) for place, chunk in enumerate(FIFTY_CHUNKS)
    }


def went_on_after(workers: WorkersWithCards) -> list[float]:
    """For each call with the second card, how long after the chunk's first call it was made."""
    first = {call.chunk: call.went for call in workers.calls if call.card == FAST}
    return [
        call.went - first[call.chunk] for call in workers.calls if call.card == SLOW
    ]


def one_call_a_card(workers: WorkersWithCards) -> bool:
    of_a_chunk = [(call.chunk, call.card) for call in workers.calls]
    return len(of_a_chunk) == len(set(of_a_chunk))


def seconds_with_more_at_work(workers: WorkersWithCards, than: int) -> list[float]:
    return sorted(at for at, at_work in workers.rendering_at.items() if at_work > than)


def test_fifty_chunks_whose_first_card_all_comes_within_eleven_seconds_stay_with_it(
    storage: LocalFolderStorage, fifty_workers: None, capsys: pytest.CaptureFixture[str]
) -> None:
    """The owner's scene on RTX PRO 6000 then A10, 30 November 2026: every card came 3 to 11 s after its call."""
    comes = first_card_comes({place: 3.0 + place % 9 for place in range(50)})
    workers = WorkersWithCards(Clock(), {FAST: comes, SLOW: 6.0}, rounds=100)

    results = rendered(storage, workers, spec=FIFTY)

    assert len(results) == 50
    assert workers.asked_for == [{"gpu": FAST, "volumes": {}}]
    assert [call.card for call in workers.calls] == [FAST] * 50
    assert "no worker took the chunk" not in capsys.readouterr().out


def test_fifty_chunks_of_which_one_has_its_card_after_twenty_seconds_get_the_next_card_then(
    storage: LocalFolderStorage, fifty_workers: None, capsys: pytest.CaptureFixture[str]
) -> None:
    """The scarce case, L40S then A10: one card 4 s after its call, one after 33 s, no other within minutes."""
    comes = first_card_comes({0: 4.0, 1: 33.0})
    workers = WorkersWithCards(Clock(), {FAST: comes, SLOW: 6.0}, rounds=100)

    results = rendered(storage, workers, spec=FIFTY)

    assert len(results) == 50
    after = went_on_after(workers)
    assert len(after) == 49
    assert all(20 <= seconds < 20 + 2 * LOOK_SECONDS for seconds in after)
    assert one_call_a_card(workers)
    assert all(never_without_a_call(workers, chunk) for chunk in FIFTY_CHUNKS)
    late, its_slow_call = (
        call for call in workers.calls if call.chunk == FIFTY_CHUNKS[1]
    )
    assert its_slow_call.took_it_at < late.took_it_at == 33.0
    assert 33.0 <= its_slow_call.cancelled_at <= 33.0 + 2 * LOOK_SECONDS
    assert f"ta-of-{its_slow_call.object_id}" in workers.stopped
    more_than_fifty = seconds_with_more_at_work(workers, than=50)
    assert max(workers.rendering_at.values()) <= 51
    assert all(33.0 <= at <= its_slow_call.cancelled_at for at in more_than_fifty)
    told = lines_of(capsys.readouterr().out)
    assert told.count(SOONER.format(waiting=49, came=1)) == 1
    assert (
        sum(
            "no worker took the chunk within 20 seconds with the GPU" in line
            for line in told
        )
        == 49
    )


def test_chunk_of_a_job_of_one_chunk_that_no_card_comes_for_is_out_on_both_after_twenty_seconds(
    storage: LocalFolderStorage, capsys: pytest.CaptureFixture[str]
) -> None:
    """Every GPU of the plan taken, 30 November 2026: no container for either call for 152 s."""
    one_chunk = replace(SPEC, frame_end=2, max_workers=1)
    workers = WorkersWithCards(Clock(), {FAST: NEVER, SLOW: 132.0}, rounds=40)

    results = rendered(storage, workers, spec=one_chunk)

    stays, beside = workers.calls
    assert results == [[1, 2]]
    assert (stays.card, beside.card) == (FAST, SLOW)
    assert 20 <= beside.went - stays.went < 20 + 2 * LOOK_SECONDS
    assert beside.took_it_at >= 152
    assert stays.cancelled_at > beside.took_it_at
    assert max(workers.rendering_at.values()) == 1
    assert never_without_a_call(workers, FIRST)
    told = lines_of(capsys.readouterr().out)
    assert told.count(SOONER.format(waiting=1, came=0)) == 1


def test_fifty_chunks_whose_first_card_comes_over_minutes_get_the_next_card_after_twenty_seconds(
    storage: LocalFolderStorage, fifty_workers: None, capsys: pytest.CaptureFixture[str]
) -> None:
    """RTX PRO 6000 at 18:23 UTC, 30 November 2026: one after 22 s, nine after 112 s, twelve after 172 s."""
    comes = first_card_comes(
        {0: 22.0}
        | dict.fromkeys(range(1, 10), 112.0)
        | dict.fromkeys(range(10, 22), 172.0)
    )
    workers = WorkersWithCards(Clock(), {FAST: comes, SLOW: 6.0}, rounds=400)

    results = rendered(storage, workers, spec=FIFTY)

    assert len(results) == 50
    after = went_on_after(workers)
    assert len(after) == 50
    assert all(20 <= seconds < 20 + 2 * LOOK_SECONDS for seconds in after)
    assert one_call_a_card(workers)
    assert all(never_without_a_call(workers, chunk) for chunk in FIFTY_CHUNKS)
    done_on = {call.chunk: call.card for call in workers.done}
    assert [done_on[chunk] for chunk in FIFTY_CHUNKS] == [FAST] * 22 + [SLOW] * 28
    take_overs = [(came, came + 2 * LOOK_SECONDS + 1) for came in (22.0, 112.0, 172.0)]
    assert all(
        any(begins <= at <= ends for begins, ends in take_overs)
        for at in seconds_with_more_at_work(workers, than=50)
    )
    told = lines_of(capsys.readouterr().out)
    assert told.count(SOONER.format(waiting=50, came=0)) == 1


def test_fifty_chunks_of_which_forty_eight_have_their_card_wait_the_minute_for_the_other_two(
    storage: LocalFolderStorage, fifty_workers: None, capsys: pytest.CaptureFixture[str]
) -> None:
    """RTX PRO 6000 at 18:53 UTC, 30 November 2026: 48 cards 11 to 12 s after their call, two after 60 s."""
    comes = first_card_comes(
        {place: 11.0 + place % 2 for place in range(48)} | {48: 59.0, 49: 60.0}
    )
    workers = WorkersWithCards(Clock(), {FAST: comes, SLOW: 6.0}, rounds=100)

    results = rendered(storage, workers, spec=FIFTY)

    assert len(results) == 50
    assert workers.asked_for == [{"gpu": FAST, "volumes": {}}]
    assert [call.card for call in workers.calls] == [FAST] * 50
    assert max(workers.rendering_at.values()) == 50
    assert "no worker took the chunk" not in capsys.readouterr().out


@pytest.mark.parametrize(
    ("came", "wait", "sooner"),
    [(2, 2, False), (1, 3, True), (3, 1, False), (2, 3, True)],
    ids=["as many", "more wait", "more came", "one more waits"],
)
def test_chunks_get_the_next_card_after_twenty_seconds_only_where_more_wait_than_workers_came(
    storage: LocalFolderStorage, came: int, wait: int, sooner: bool
) -> None:
    spec = replace(SPEC, frame_end=2 * (came + wait), max_workers=came + wait)
    chunks = spec.chunks()
    comes = {
        chunk.start: 5.0 if place < came else NEVER
        for place, chunk in enumerate(chunks)
    }
    workers = WorkersWithCards(Clock(), {FAST: comes, SLOW: 5.0}, rounds=200)

    rendered(storage, workers, spec=spec)

    after = went_on_after(workers)
    assert len(after) == wait
    if sooner:
        assert all(20 <= seconds < 20 + 2 * LOOK_SECONDS for seconds in after)
    else:
        a_minute = 60 + LIST_CATCHES_UP_SECONDS
        assert all(a_minute <= seconds < a_minute + 8 for seconds in after)


def test_chunks_whose_first_card_comes_after_half_a_minute_get_the_next_card_meanwhile_and_end_on_the_first(
    storage: LocalFolderStorage, counted: list[tuple[Any, ...]]
) -> None:
    """A card of the second wave: its chunk has a slower worker for the seconds until it comes."""
    workers = WorkersWithCards(Clock(), {FAST: 33.0, SLOW: 5.0}, rounds=60)

    results = rendered(storage, workers)

    slow_calls = [call for call in workers.calls if call.card == SLOW]
    assert results == [[1, 2], [3, 4]]
    assert [call.card for call in workers.done] == [FAST, FAST]
    assert all(
        20 <= seconds < 20 + 2 * LOOK_SECONDS for seconds in went_on_after(workers)
    )
    assert all(
        33.0 <= call.cancelled_at <= 33.0 + 2 * LOOK_SECONDS for call in slow_calls
    )
    assert sorted(workers.stopped[:2]) == sorted(
        f"ta-of-{call.object_id}" for call in slow_calls
    )
    assert one_call_a_card(workers)
    assert never_without_a_call(workers, FIRST) and never_without_a_call(
        workers, SECOND
    )
    fast, slow = worker_second(FAST), worker_second(SLOW)
    assert sorted(told[1:] for told in counted if told[0] == "containers") == sorted(
        [(1, slow), (1, slow), (1, fast), (1, fast)]
    )


def test_later_chunk_waits_the_minute_for_the_card_of_the_workers_that_came(
    storage: LocalFolderStorage,
) -> None:
    """A job of several rounds: two workers came, and one later chunk waits for a third."""
    workers = WorkersWithCards(
        Clock(), {FAST: {1: 5.0, 3: 5.0, 5: NEVER}, SLOW: 5.0}, rounds=30
    )

    results = rendered(storage, workers, spec=THREE_CHUNKS)

    *_, later, beside = workers.calls
    assert results == [[1, 2], [3, 4], [5, 6]]
    assert [(call.start, call.card) for call in workers.calls] == [
        (1, FAST),
        (3, FAST),
        (5, FAST),
        (5, SLOW),
    ]
    assert later.went >= 30
    assert beside.went - later.went >= 60 + LIST_CATCHES_UP_SECONDS


def test_chunk_that_waited_the_minute_for_the_first_card_waits_twenty_seconds_for_a_second_that_does_not_come(
    storage: LocalFolderStorage, capsys: pytest.CaptureFixture[str]
) -> None:
    """Three cards: the wait for the second counts the chunks and workers of the second."""
    workers = WorkersWithCards(
        Clock(), {FAST: {1: 10.0, 3: NEVER}, SLOW: NEVER, TO_BE_HAD: 5.0}, rounds=60
    )

    results = rendered(storage, workers, gpu=ALL_THREE)

    _, first, second, third = workers.calls
    assert results == [[1, 2], [3, 4]]
    assert [call.card for call in (first, second, third)] == [FAST, SLOW, TO_BE_HAD]
    assert second.went - first.went >= 60 + LIST_CATCHES_UP_SECONDS
    assert 20 <= third.went - second.went < 20 + 2 * LOOK_SECONDS
    told = lines_of(capsys.readouterr().out)
    assert (
        "1 chunks wait for a worker with the GPU L40S and 0 such workers have come, "
        "so each is called with the GPU A10 after 20 seconds and not 60"
    ) in told
    assert not any("with the GPU RTX-PRO-6000 and" in line for line in told)


def test_workers_that_came_are_counted_by_modals_list_and_not_by_what_workers_wrote(
    storage: LocalFolderStorage, fifty_workers: None
) -> None:
    """No worker writes that it started, and Modal lists 48 containers: the two chunks wait the minute."""
    comes = first_card_comes(dict.fromkeys(range(48), 5.0))
    workers = WorkersWithCards(Clock(), {FAST: comes, SLOW: 5.0}, rounds=100)

    workers.container = lambda chunk: None

    rendered(
        storage,
        workers,
        spec=FIFTY,
        started=lambda: {},
        named=lambda chunk: None,
    )

    after = went_on_after(workers)
    assert len(after) == 2
    assert all(seconds >= 60 + LIST_CATCHES_UP_SECONDS for seconds in after)


def test_seconds_a_chunk_waits_where_its_card_is_not_coming_can_be_set(
    storage: LocalFolderStorage,
) -> None:
    workers = WorkersWithCards(Clock(), {FAST: NEVER, SLOW: 0.0}, rounds=3)

    rendered(storage, workers, next_card_sooner_seconds=33.0)

    assert all(
        33 <= seconds < 33 + 2 * LOOK_SECONDS for seconds in went_on_after(workers)
    )


def taken_late() -> WorkersWithCards:
    """The fast card takes its chunk after 75 s; the call for the slow card is ended and taken at 129 s.

    The call for the slow card is ended before it has waited 20 seconds, so
    the chunk is never called with the third card.
    """
    return WorkersWithCards(
        Clock(),
        {FAST: {1: 10.0, 3: 75.0}, SLOW: {3: 60.0}, TO_BE_HAD: 5.0},
        rounds=300,
        withdrawn_calls_are_taken=True,
    )


def test_card_that_takes_an_ended_call_late_takes_nothing_from_the_worker_that_has_the_chunk(
    storage: LocalFolderStorage,
) -> None:
    """The start it writes names the call that was ended, not a call that is out."""
    workers = taken_late()

    results = rendered(storage, workers, gpu=ALL_THREE)

    _, fast, ended = workers.calls
    assert results == [[1, 2], [3, 4]]
    assert [(call.start, call.card) for call in workers.calls] == [
        (1, FAST),
        (3, FAST),
        (3, SLOW),
    ]
    assert fast.took_it_at <= ended.cancelled_at < ended.took_it_at
    assert workers.named(SECOND) == ended.object_id
    assert fast.cancelled_at is None
    assert [call.card for call in workers.done if call.chunk == SECOND] == [FAST]
    assert never_without_a_call(workers, SECOND)


def test_start_written_for_an_ended_call_is_counted_as_no_worker(
    storage: LocalFolderStorage, counted: list[tuple[Any, ...]]
) -> None:
    workers = taken_late()

    rendered(storage, workers, gpu=ALL_THREE)

    fast = worker_second(FAST)
    counts = {
        (told[1], round(told[2], 8))
        for told in counted
        if told[0] == "count" and told[1]
    }
    assert counts == {(1, round(fast, 8)), (2, round(2 * fast, 8))}
    assert [told[1:] for told in counted if told[0] == "containers"] == [
        (1, fast),
        (1, fast),
    ]


def test_container_that_takes_a_call_that_was_ended_for_a_faster_card_is_stopped_and_counted(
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
    workers = taken_late()

    rendered(storage, workers, gpu=ALL_THREE)

    _, fast, ended = workers.calls
    lines = lines_of(capsys.readouterr().out)
    assert (fast.card, ended.card) == (FAST, SLOW)
    assert (
        f"the worker container ta-of-{ended.object_id} has no chunk left and is stopped"
    ) in lines
    assert (
        "a container came for a call after it was ended, is stopped, and is "
        f"counted as one that rendered nothing: ta-of-{ended.object_id}"
    ) in lines
    assert not any(
        fast.object_id in line for line in lines if "came for a call" in line
    )
    assert took == [1]


def lines_of_a_late_container(written: str) -> list[str]:
    return [line for line in lines_of(written) if "came for a call" in line]


def test_worker_of_the_job_that_takes_an_ended_call_between_its_chunks_is_not_counted_again(
    storage: LocalFolderStorage,
    counted: list[tuple[Any, ...]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The slow worker has one frame left, so the call for the fast card is ended. The fast worker that rendered the first chunk takes it later, at 250 s."""
    workers = WorkersWithCards(
        Clock(),
        {FAST: {1: 10.0, 3: 250.0}, SLOW: 5.0},
        rounds=300,
        withdrawn_calls_are_taken=True,
    )
    workers.same_container = {"fc-2": "ta-of-fc-1"}

    rendered(storage, workers)

    first, ended, on_slow = workers.calls
    assert (ended.card, ended.chunk, on_slow.card) == (FAST, SECOND, SLOW)
    assert first.took_it_at < ended.cancelled_at < ended.took_it_at
    assert workers.listed(f"fu-{FAST}", 20) == {
        first.object_id: {"ta-of-fc-1"},
        ended.object_id: {"ta-of-fc-1"},
    }
    assert came_late(counted) == []
    assert lines_of_a_late_container(capsys.readouterr().out) == []
    assert [told[1:] for told in counted if told[0] == "containers"] == [
        (1, worker_second(FAST)),
        (1, worker_second(SLOW)),
    ]


def test_container_that_goes_through_several_ended_calls_and_renders_nothing_is_stopped_and_counted_once(
    storage: LocalFolderStorage,
    counted: list[tuple[Any, ...]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Two slow workers have one frame left, so their calls for the fast card are ended. A fast container comes at 250 s and takes the two ended calls."""
    workers = WorkersWithCards(
        Clock(),
        {FAST: {1: 10.0, 3: 250.0, 5: 250.0}, SLOW: 5.0},
        rounds=300,
        withdrawn_calls_are_taken=True,
    )
    workers.same_container = {"fc-2": "ta-late", "fc-3": "ta-late"}
    three_workers = replace(THREE_CHUNKS, max_workers=3)

    rendered(storage, workers, spec=three_workers)

    ended = [call for call in workers.calls if call.cancelled]
    assert [(call.card, call.chunk) for call in ended] == [
        (FAST, SECOND),
        (FAST, THIRD),
    ]
    assert all(call.cancelled_at < call.took_it_at for call in ended)
    assert workers.stopped.count("ta-late") == 1
    assert came_late(counted) == [1]
    assert lines_of_a_late_container(capsys.readouterr().out) == [
        "a container came for a call after it was ended, is stopped, and is counted "
        "as one that rendered nothing: ta-late"
    ]


def test_late_container_that_goes_through_an_ended_call_is_left_for_the_chunk_that_waits_for_its_card_and_takes_it_over(
    storage: LocalFolderStorage,
    counted: list[tuple[Any, ...]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A fast container comes at 250 s and takes the ended call of the second chunk. A slow worker has the third chunk by then, with two frames left, and the fast container takes it over at 290 s."""
    workers = WorkersWithCards(
        Clock(),
        {FAST: {1: 10.0, 3: 250.0, 5: 290.0}, SLOW: {3: 5.0, 5: 150.0}},
        rounds=300,
        withdrawn_calls_are_taken=True,
    )
    workers.same_container = {"fc-2": "ta-late", "fc-3": "ta-late"}
    three_workers = replace(THREE_CHUNKS, max_workers=3)

    results = rendered(storage, workers, spec=three_workers)

    _, ended, took_over, _, taken_from = workers.calls
    assert results == [[1, 2], [3, 4], [5, 6]]
    assert (ended.chunk, ended.card) == (SECOND, FAST)
    assert ended.cancelled_at < ended.took_it_at < took_over.took_it_at
    assert (took_over.chunk, took_over.card) == (THIRD, FAST)
    assert took_over in workers.done and taken_from.cancelled
    done_at = took_over.took_it_at + workers.rounds
    stopped_at = dict(zip(workers.stopped, workers.stopped_at, strict=True))
    assert stopped_at["ta-late"] >= done_at
    assert came_late(counted) == [1]
    assert lines_of_a_late_container(capsys.readouterr().out) == [
        "a container came for a call after it was ended, is left for a chunk that "
        "waits for its card, and is counted as one that rendered nothing: ta-late"
    ]
    assert [told[1:] for told in counted if told[0] == "containers"] == [
        (1, worker_second(FAST)),
        (1, worker_second(SLOW)),
        (1, worker_second(SLOW)),
        (1, worker_second(FAST)),
    ]


@pytest.mark.parametrize(
    "forged",
    ["fc-1", "fc-7-of-another-job", "an id nobody has", ""],
    ids=["of another chunk", "of another job", "unknown", "empty"],
)
def test_start_mark_that_names_no_call_of_its_own_chunk_ends_no_call(
    storage: LocalFolderStorage, forged: str
) -> None:
    """A worker can write every mark of its job. It knows no call of another chunk that waits."""
    workers = WorkersWithCards(
        Clock(), {FAST: {1: 10.0, 3: NEVER}, SLOW: 5.0}, rounds=300
    )

    def named(chunk: Chunk) -> str | None:
        written_over = chunk == SECOND and workers.clock.now >= 100
        return forged if written_over else workers.named(chunk)

    results = rendered(storage, workers, named=named)

    first, stays, beside = workers.calls
    assert first.object_id == "fc-1"
    assert results == [[1, 2], [3, 4]]
    assert beside.cancelled_at is None
    assert stays.cancelled_at >= beside.took_it_at + 150
    assert [call.card for call in workers.done if call.chunk == SECOND] == [SLOW]
    assert workers.stopped.index(f"ta-of-{beside.object_id}") >= 0
    assert never_without_a_call(workers, SECOND)


def test_start_mark_that_names_no_call_ends_and_withdraws_nothing_of_a_chunk_out_on_two_cards(
    storage: LocalFolderStorage,
) -> None:
    """A scene writes it for a chunk of its job that no worker has, with frames it did not render.

    The mark counts as a start, as a mark without a call does, and says
    nothing of which call a worker has. So the chunk stays called with both
    cards, and the fast card that comes takes it.
    """
    workers = WorkersWithCards(
        Clock(), {FAST: {1: 10.0, 3: 200.0}, SLOW: NEVER}, rounds=300
    )

    def forged() -> bool:
        return workers.clock.now >= 100 and SECOND not in workers.wrote_a_start()

    def started() -> dict[Chunk, float]:
        return {**({SECOND: 1.0} if forged() else {}), **workers.started()}

    def frame_keys() -> list[str]:
        return [*workers.frame_keys(), *([frame_key("job-a", 3)] if forged() else [])]

    results = rendered(storage, workers, started=started, frame_keys=frame_keys)

    _, fast, slow = workers.calls
    assert results == [[1, 2], [3, 4]]
    assert (fast.card, slow.card) == (FAST, SLOW)
    assert fast.cancelled_at is None
    assert slow.cancelled_at >= fast.took_it_at
    assert [call.card for call in workers.done if call.chunk == SECOND] == [FAST]
    assert never_without_a_call(workers, SECOND)


def test_frames_a_worker_did_not_render_end_the_call_for_the_fast_card_and_leave_the_chunk_its_worker(
    storage: LocalFolderStorage,
) -> None:
    """Frames in the folder of the job say one thing: that a chunk has one frame left."""
    workers = WorkersWithCards(
        Clock(), {FAST: {1: 10.0, 3: NEVER}, SLOW: 5.0}, rounds=300
    )

    def frame_keys() -> list[str]:
        forged = [frame_key("job-a", frame) for frame in (3, 4, 5, 6, 99)]
        return [*workers.frame_keys(), *(forged if workers.clock.now >= 100 else [])]

    results = rendered(storage, workers, frame_keys=frame_keys)

    _, stays, beside = workers.calls
    assert results == [[1, 2], [3, 4]]
    assert 100 <= stays.cancelled_at <= 100 + 2 * LOOK_SECONDS
    assert beside.cancelled_at is None
    assert [call.card for call in workers.done if call.chunk == SECOND] == [SLOW]
    assert never_without_a_call(workers, SECOND)


def test_frames_are_read_every_two_seconds_and_only_while_a_call_waits_for_a_faster_card(
    storage: LocalFolderStorage,
) -> None:
    read: list[float] = []

    def frame_keys_of(workers: WorkersWithCards) -> list[str]:
        read.append(workers.clock.now)
        return workers.frame_keys()

    first_card_comes = WorkersWithCards(Clock(), {FAST: 15.0, SLOW: 0.0}, rounds=60)
    rendered(
        storage, first_card_comes, frame_keys=lambda: frame_keys_of(first_card_comes)
    )
    never_read = list(read)

    workers = WorkersWithCards(
        Clock(), {FAST: {1: 10.0, 3: NEVER}, SLOW: 5.0}, rounds=90
    )
    rendered(storage, workers, frame_keys=lambda: frame_keys_of(workers))

    _, stays, beside = workers.calls
    assert never_read == []
    assert beside.took_it_at <= read[0] <= beside.took_it_at + 2 * LOOK_SECONDS
    assert read[-1] <= stays.cancelled_at
    assert all(later - sooner >= 2 for sooner, later in pairwise(read))
    assert len(read) >= (stays.cancelled_at - beside.took_it_at) / 2 - 2

    for fast_card_comes_after in (201.0, 202.0):
        read.clear()
        taken_over = WorkersWithCards(
            Clock(), {FAST: {1: 10.0, 3: fast_card_comes_after}, SLOW: 5.0}, rounds=300
        )
        rendered(storage, taken_over, frame_keys=partial(frame_keys_of, taken_over))

        assert max(read) < fast_card_comes_after


def test_frames_that_cannot_be_read_leave_the_calls_of_a_chunk_as_they_are(
    storage: LocalFolderStorage, capsys: pytest.CaptureFixture[str]
) -> None:
    workers = WorkersWithCards(
        Clock(), {FAST: {1: 10.0, 3: NEVER}, SLOW: 5.0}, rounds=30
    )

    def not_read() -> list[str]:
        raise OSError("the Volume did not answer")

    results = rendered(storage, workers, frame_keys=not_read)

    _, stays, beside = workers.calls
    assert results == [[1, 2], [3, 4]]
    assert stays.cancelled_at >= beside.took_it_at + 30
    assert (
        "the job process could not read which frames are stored, so it leaves the "
        "calls of the chunks as they are for now: OSError('the Volume did not answer')"
    ) in lines_of(capsys.readouterr().out)


def test_chunk_taken_back_for_the_estimate_has_all_its_calls_ended_and_is_called_again(
    storage: LocalFolderStorage,
) -> None:
    """Also with the card whose call was ended, and with no call left from before."""
    heavy = replace(THREE_CHUNKS, max_workers=3, max_cost=0.6)
    workers = WorkersWithCards(Clock(), {FAST: {1: 10.0}, SLOW: 5.0}, rounds=150)

    def frame_times() -> list[float] | None:
        return [10.0, 12.0, 14.0] if workers.clock.now >= 120 else None

    results = rendered(
        storage, workers, spec=heavy, frame_times=frame_times, frame_keys=lambda: ()
    )

    kept, *taken_back, third_again, fifth_again = workers.calls
    assert results == [[1, 2], [3, 4], [5, 6]]
    assert [(call.start, call.card) for call in taken_back] == [
        (3, FAST),
        (5, FAST),
        (3, SLOW),
        (5, SLOW),
    ]
    went_on_alone = taken_back[0].cancelled_at
    assert {call.cancelled_at for call in taken_back} == {went_on_alone}
    assert kept.cancelled_at is None
    assert [(call.start, call.card) for call in (third_again, fifth_again)] == [
        (3, SLOW),
        (5, SLOW),
    ]
    assert third_again.went > went_on_alone
    assert workers.stopped[:2] == ["ta-of-fc-4", "ta-of-fc-5"]


def test_two_workers_render_one_chunk_only_between_the_start_of_the_faster_and_the_stop_of_the_slower(
    storage: LocalFolderStorage,
) -> None:
    workers = WorkersWithCards(
        Clock(), {FAST: {1: 10.0, 3: 200.0}, SLOW: 5.0}, rounds=300
    )

    rendered(storage, workers)

    _, fast, slow = workers.calls
    more_than_asked = [
        at for at, rendering in workers.rendering_at.items() if rendering > 2
    ]
    assert SPEC.max_workers == 2
    assert max(workers.rendering_at.values()) <= 3
    assert all(fast.took_it_at <= at <= slow.cancelled_at for at in more_than_asked)
    assert slow.cancelled_at - fast.took_it_at <= 2 * LOOK_SECONDS


def test_worker_that_is_ended_for_a_faster_card_was_counted_at_the_price_of_its_own_card(
    storage: LocalFolderStorage, counted: list[tuple[Any, ...]]
) -> None:
    workers = WorkersWithCards(
        Clock(), {FAST: {1: 10.0, 3: 200.0}, SLOW: 5.0}, rounds=300
    )

    rendered(storage, workers)

    fast, slow = worker_second(FAST), worker_second(SLOW)
    a_second = [told[1:] for told in counted if told[0] == "count"]
    in_turn = [(workers, round(price, 8)) for workers, price in dict.fromkeys(a_second)]
    assert in_turn[:4] == [
        (0, 0),
        (1, round(fast, 8)),
        (2, round(fast + slow, 8)),
        (2, round(2 * fast, 8)),
    ] or in_turn[:5] == [
        (0, 0),
        (1, round(fast, 8)),
        (2, round(fast + slow, 8)),
        (3, round(2 * fast + slow, 8)),
        (2, round(2 * fast, 8)),
    ]
    assert [told[1:] for told in counted if told[0] == "containers"] == [
        (1, fast),
        (1, slow),
        (1, fast),
    ]
    assert [told[1] for told in counted if told[0] == "add"] == [fast, slow, fast]


def test_workers_of_two_cards_whose_marks_are_never_found_are_counted_by_modals_list_each_at_its_price(
    storage: LocalFolderStorage, counted: list[tuple[Any, ...]]
) -> None:
    workers = WorkersWithCards(Clock(), {FAST: {1: 10.0}, SLOW: 5.0}, rounds=300)
    asked: list[str] = []

    def starts(function_id: str, calls: int) -> dict[str, ListedStart]:
        asked.append(function_id)
        return {
            call.object_id: ListedStart(
                {f"ta-of-{call.object_id}"}, workers.comes(call)
            )
            for call in workers.calls
            if f"fu-{call.card}" == function_id and call.taken_for() >= 0
        }

    rendered(storage, workers, started=dict, starts_listed=starts)

    fast, slow = worker_second(FAST), worker_second(SLOW)
    assert set(asked) == {f"fu-{FAST}", f"fu-{SLOW}"}
    assert [told[1] for told in counted if told[0] == "add"] == [fast, slow]
    assert [told[1:] for told in counted if told[0] == "containers"] == [
        (1, fast),
        (1, slow),
    ]
    a_second = {
        (workers, round(price, 8))
        for _, workers, price in (told for told in counted if told[0] == "count")
    }
    both = (2, round(fast + slow, 8))
    assert {(0, 0), (1, round(fast, 8)), both} <= a_second
    assert a_second <= {(0, 0), (1, round(fast, 8)), both, (1, round(slow, 8))}


def test_job_on_two_cards_is_stopped_at_its_cost_limit_while_both_render(
    storage: LocalFolderStorage,
) -> None:
    low = replace(SPEC, max_cost=0.25)
    workers = WorkersWithCards(
        Clock(), {FAST: {1: 10.0, 3: NEVER}, SLOW: 5.0}, rounds=100_000
    )

    with pytest.raises(JobFailedError, match=r"reached its cost limit of \$0\.25"):
        rendered(storage, workers, spec=low, frame_keys=lambda: ())

    a_second = worker_second(FAST) + worker_second(SLOW) + JOB_SECOND
    assert workers.clock.now == pytest.approx(0.25 / a_second + 40, abs=45)
    assert all(call.cancelled for call in workers.calls)


class KeepsEveryCount(dict):
    """The counts of an app, with every count that was kept there, in order."""

    def __init__(self) -> None:
        super().__init__()
        self.written: list[Kept] = []

    def __setitem__(self, key: str, value: str) -> None:
        self.written.append(Kept.from_json(value))
        super().__setitem__(key, value)


def test_count_kept_for_a_second_start_has_both_calls_of_a_chunk_that_is_out_on_two_cards(
    storage: LocalFolderStorage,
) -> None:
    workers = WorkersWithCards(
        Clock(), {FAST: {1: 10.0, 3: NEVER}, SLOW: 5.0}, rounds=40
    )
    counts = KeepsEveryCount()

    rendered(
        storage,
        workers,
        frame_keys=lambda: (),
        count=CountOfAJob(counts, "job-a", now=lambda: 0.0),
    )

    first_on_fast, second_on_fast, second_on_slow = workers.calls
    at_first = counts.written[1]
    assert at_first.calls == (first_on_fast.object_id, second_on_fast.object_id)
    assert at_first.calls_a_second == pytest.approx(2 * worker_second(FAST))
    on_both_cards = [
        kept for kept in counts.written if second_on_slow.object_id in kept.calls
    ]
    assert len(on_both_cards) > 3
    for kept in on_both_cards:
        assert kept.calls == (second_on_fast.object_id, second_on_slow.object_id)
        assert kept.calls_a_second == pytest.approx(
            worker_second(FAST) + worker_second(SLOW)
        )


class NotDoneFrom:
    """What is asked beside the rounds from some second on waits: Modal answers none of it by the end."""

    def __init__(self, clock: Clock, second: float) -> None:
        self.clock = clock
        self.second = second
        self.waits: list[Callable[[], object]] = []

    def __call__(self, work: Callable[[], object]) -> None:
        if self.clock.now < self.second:
            work()
        else:
            self.waits.append(work)


def test_container_of_a_call_that_was_ended_for_a_faster_card_is_stopped_before_the_chunks_are_given_back(
    storage: LocalFolderStorage,
) -> None:
    """So before the video is made, and without a wait for what else was asked beside the rounds."""
    workers = WorkersWithCards(
        Clock(), {FAST: {1: 10.0, 3: 200.0}, SLOW: 5.0}, rounds=300
    )
    beside = NotDoneFrom(workers.clock, 190.0)

    results = rendered(storage, workers, beside=beside)

    on_fast, _, on_slow = workers.calls
    assert results == [[1, 2], [3, 4]]
    assert on_slow.cancelled_at is not None
    assert workers.stopped == [f"ta-of-{on_slow.object_id}"]
    assert f"ta-of-{on_fast.object_id}" not in workers.stopped
    assert beside.waits


def test_container_that_took_a_call_which_was_ended_while_it_waited_is_stopped_before_the_chunks_are_given_back(
    storage: LocalFolderStorage,
) -> None:
    workers = taken_late()
    beside = NotDoneFrom(workers.clock, 80.0)

    rendered(storage, workers, gpu=ALL_THREE, beside=beside)

    _, _, ended = workers.calls
    assert ended.cancelled_at < ended.took_it_at
    assert workers.stopped == [f"ta-of-{ended.object_id}"]


def asked_of_modal_for_the_containers(
    storage: LocalFolderStorage, gpu: str, comes_after: Mapping[str, float]
) -> list[str]:
    """Each list and each stop the job process asks Modal for, with the second and the calls then out."""
    asked: list[str] = []
    workers = WorkersWithCards(Clock(), comes_after, rounds=3)

    def at() -> str:
        return f"at {workers.clock.now:g} s with {len(workers.running())} calls out"

    def listed(function_id: str, calls: int) -> dict[str, set[str]]:
        asked.append(f"the list of {function_id} {at()}")
        return workers.listed(function_id, calls)

    def stops(container: str) -> None:
        of_call = [f"ta-of-{call.object_id}" for call in workers.calls].index(container)
        asked.append(f"the stop of the container of call {of_call} {at()}")

    rendered(storage, workers, gpu=gpu, containers_listed=listed, stop_worker=stops)
    assert [call.card for call in workers.calls] == [FAST, FAST]
    return asked


def test_job_on_two_cards_in_which_no_chunk_went_on_asks_modal_for_no_list_and_no_stop_that_a_job_on_one_card_does_not(
    tmp_path: Path,
) -> None:
    on_one_card = asked_of_modal_for_the_containers(
        LocalFolderStorage(tmp_path / "one"), FAST, {FAST: 5.0}
    )
    on_two_cards = asked_of_modal_for_the_containers(
        LocalFolderStorage(tmp_path / "two"), BOTH, {FAST: 5.0, SLOW: 5.0}
    )

    assert on_two_cards == on_one_card
    assert [line for line in on_one_card if line.endswith("with 0 calls out")] == [
        f"the list of fu-{FAST} at 9 s with 0 calls out",
        "the stop of the container of call 0 at 9 s with 0 calls out",
        "the stop of the container of call 1 at 9 s with 0 calls out",
    ]


OUT_OF_MEMORY = RuntimeError("the card ran out of memory")
NO_SCENE = RuntimeError("Blender exited with status 1")


def fails_on_the_slow_card(
    fast_comes_after: float = 200.0, **settings: Any
) -> WorkersWithCards:
    """The second chunk goes on to the slow card after a minute, and its worker there fails.

    The fast card renders the first chunk, and comes for the second after
    `fast_comes_after` seconds.
    """
    workers = WorkersWithCards(
        Clock(), {FAST: {1: 10.0, 3: fast_comes_after}, SLOW: 5.0}, **settings
    )
    workers.fails_with[SLOW] = OUT_OF_MEMORY
    return workers


def test_chunk_whose_call_fails_on_one_card_is_left_to_the_card_it_is_still_called_with(
    storage: LocalFolderStorage, capsys: pytest.CaptureFixture[str]
) -> None:
    workers = fails_on_the_slow_card(rounds=30)

    results = rendered(storage, workers)

    _, stays, failed = workers.calls
    assert results == [[1, 2], [3, 4]]
    assert [(call.start, call.card) for call in workers.calls] == [
        (1, FAST),
        (3, FAST),
        (3, SLOW),
    ]
    assert failed.failed_at is not None
    assert failed.failed_at < stays.took_it_at == 200.0
    assert (stays.cancelled, failed.cancelled) == (False, False)
    assert [call.card for call in workers.done if call.chunk == SECOND] == [FAST]
    told = lines_of(capsys.readouterr().out)
    assert (
        told.count(
            "frames 3 to 4: the call with the GPU L40S failed: the card ran out of "
            "memory. The chunk stays called with the GPU RTX-PRO-6000 and is left to it"
        )
        == 1
    )
    assert not any("took a call after it was cancelled" in line for line in told)
    assert not any("is ended" in line for line in told)


def test_containers_of_a_call_that_failed_are_stopped_within_seconds_of_its_failure(
    storage: LocalFolderStorage,
) -> None:
    workers = fails_on_the_slow_card(rounds=30)

    rendered(storage, workers)

    _, stays, failed = workers.calls
    assert workers.stopped[0] == f"ta-of-{failed.object_id}"
    assert failed.failed_at <= workers.stopped_at[0] <= failed.failed_at + LOOK_SECONDS
    assert workers.stopped_at[0] < stays.took_it_at
    assert workers.stopped.count(f"ta-of-{failed.object_id}") == 1


def test_chunk_whose_call_failed_is_not_called_with_that_card_again(
    storage: LocalFolderStorage,
) -> None:
    workers = fails_on_the_slow_card(fast_comes_after=900.0, rounds=30)

    rendered(storage, workers)

    assert workers.went(SLOW) == [3]
    assert workers.went(FAST) == [1, 3]


def test_chunk_that_failed_on_every_card_it_was_called_with_has_failed_and_names_each_card(
    storage: LocalFolderStorage,
) -> None:
    workers = fails_on_the_slow_card(rounds=30)
    workers.fails_with[FAST, 3] = NO_SCENE

    results = rendered(storage, workers)

    _, on_fast, on_slow = workers.calls
    assert results[0] == [1, 2]
    assert isinstance(results[1], modal_app.FailedOnItsCardsError)
    assert str(results[1]) == (
        "with the GPU L40S: the card ran out of memory; then with the GPU "
        "RTX-PRO-6000: Blender exited with status 1"
    )
    assert results[1].__cause__ is NO_SCENE
    assert on_slow.failed_at < on_fast.took_it_at < on_fast.failed_at
    assert workers.went(SLOW) == [3]


def test_status_of_a_job_whose_chunk_failed_on_each_card_names_each_card_and_why(
    storage: LocalFolderStorage,
) -> None:
    workers = fails_on_the_slow_card(rounds=30)
    workers.fails_with[FAST, 3] = NO_SCENE
    storage.put(spec_key("job-a"), SPEC.to_json().encode())

    with pytest.raises(JobFailedError) as failed:
        modal_app.render_and_stitch(
            storage, "job-a", lambda spec, chunks: rendered(storage, workers)
        )

    assert str(failed.value) == (
        "Rendering frames 3 to 4 failed, attempt 3 of 3: with the GPU L40S: the card "
        "ran out of memory; then with the GPU RTX-PRO-6000: Blender exited with "
        "status 1"
    )


def test_chunk_out_with_one_call_that_fails_has_failed_and_is_not_called_with_the_next_card(
    storage: LocalFolderStorage, capsys: pytest.CaptureFixture[str]
) -> None:
    """As the same job on its first card alone: the first card came within the minute."""
    workers = WorkersWithCards(Clock(), {FAST: 10.0, SLOW: 0.0}, rounds=30)
    workers.fails_with[FAST, 3] = OUT_OF_MEMORY

    results = rendered(storage, workers)

    assert results[1] is OUT_OF_MEMORY
    assert workers.went(SLOW) == []
    assert workers.went(FAST) == [1, 3]
    assert not any("failed" in line for line in lines_of(capsys.readouterr().out))


def test_slow_worker_that_kept_its_chunk_with_one_frame_left_fails_the_job_when_it_fails(
    storage: LocalFolderStorage,
) -> None:
    """The call for the fast card was ended then, so the chunk has one call."""
    workers = fails_on_the_slow_card(fast_comes_after=400.0, rounds=300)

    results = rendered(
        storage,
        workers,
        frame_keys=lambda: [frame_key("job-a", 1), frame_key("job-a", 3)],
    )

    _, fast, slow = workers.calls
    assert results[1] is OUT_OF_MEMORY
    assert fast.cancelled_at < slow.failed_at < 400.0
    assert len(workers.calls) == 3


def test_chunk_that_failed_on_the_second_card_while_it_waits_for_the_first_is_not_called_with_the_third(
    storage: LocalFolderStorage,
) -> None:
    workers = WorkersWithCards(
        Clock(), {FAST: {1: 10.0, 3: 600.0}, SLOW: 5.0, TO_BE_HAD: 0.0}, rounds=30
    )
    workers.fails_with[SLOW] = OUT_OF_MEMORY

    results = rendered(storage, workers, gpu=ALL_THREE)

    assert results == [[1, 2], [3, 4]]
    assert workers.went(TO_BE_HAD) == []
    assert workers.went(SLOW) == [3]
    assert [call.card for call in workers.done if call.chunk == SECOND] == [FAST]


def test_calls_of_other_chunks_with_the_card_a_chunk_failed_on_stay_out(
    storage: LocalFolderStorage,
) -> None:
    """Each chunk finds out for itself whether it renders on that card."""
    three_workers = replace(THREE_CHUNKS, max_workers=3)
    workers = WorkersWithCards(
        Clock(),
        {FAST: {1: 10.0, 3: 400.0, 5: 400.0}, SLOW: {3: 5.0, 5: 150.0}},
        rounds=30,
    )
    workers.fails_with[SLOW, 3] = OUT_OF_MEMORY

    results = rendered(storage, workers, spec=three_workers)

    third_on_slow, fifth_on_slow = (call for call in workers.calls if call.card == SLOW)
    assert results == [[1, 2], [3, 4], [5, 6]]
    assert third_on_slow.failed_at < fifth_on_slow.took_it_at
    assert fifth_on_slow in workers.done
    assert workers.went(SLOW) == [3, 5]
    assert [call.card for call in workers.done] == [FAST, SLOW, FAST]


def test_call_that_modal_ends_with_a_failure_before_a_worker_took_it_leaves_its_chunk_to_the_other_call(
    storage: LocalFolderStorage, capsys: pytest.CaptureFixture[str]
) -> None:
    workers = WorkersWithCards(
        Clock(), {FAST: {1: 10.0, 3: 200.0}, SLOW: NEVER}, rounds=30
    )
    workers.modal_fails[SLOW, 3] = (90.0, RuntimeError("Modal gave the call up"))

    results = rendered(storage, workers)

    _, stays, failed = workers.calls
    assert results == [[1, 2], [3, 4]]
    assert 90.0 <= failed.failed_at <= 91.0
    assert stays.cancelled_at is None
    assert (
        "frames 3 to 4: the call with the GPU L40S failed: Modal gave the call up. The "
        "chunk stays called with the GPU RTX-PRO-6000 and is left to it"
    ) in lines_of(capsys.readouterr().out)


def test_chunk_is_never_without_a_call_from_the_failure_of_one_to_the_result_of_another(
    storage: LocalFolderStorage,
) -> None:
    workers = fails_on_the_slow_card(rounds=30)

    rendered(storage, workers)

    _, stays, failed = workers.calls
    gave_the_result = [call for call in workers.done if call.chunk == SECOND]
    assert gave_the_result == [stays]
    assert stays.went < failed.went < failed.failed_at
    assert stays.cancelled_at is None


def test_no_more_workers_render_than_the_job_asked_for_while_a_chunk_is_left_to_its_other_card(
    storage: LocalFolderStorage,
) -> None:
    workers = fails_on_the_slow_card(rounds=30)

    rendered(storage, workers)

    _, fast, slow = workers.calls
    while_it_waits = [
        rendering
        for at, rendering in workers.rendering_at.items()
        if slow.failed_at < at < fast.took_it_at
    ]
    assert max(workers.rendering_at.values()) <= SPEC.max_workers
    assert len(while_it_waits) > 60
    assert set(while_it_waits) == {0}


def in_turn(counted: list[tuple[Any, ...]]) -> list[tuple[int, float]]:
    """How many workers the meter was told are at work and at what price together, each change once."""
    a_second = [(told[1], round(told[2], 8)) for told in counted if told[0] == "count"]
    return [now for before, now in pairwise([None, *a_second]) if now != before]


def test_worker_whose_call_failed_was_counted_at_the_price_of_its_card_until_it_failed_and_not_after(
    storage: LocalFolderStorage, counted: list[tuple[Any, ...]]
) -> None:
    workers = fails_on_the_slow_card(rounds=30)

    rendered(storage, workers)

    fast, slow = round(worker_second(FAST), 8), round(worker_second(SLOW), 8)
    assert in_turn(counted) == [
        (0, 0),
        (1, fast),
        (0, 0),
        (1, slow),
        (0, 0),
        (1, fast),
    ]
    assert [told[1:] for told in counted if told[0] == "containers"] == [
        (1, worker_second(FAST)),
        (1, worker_second(SLOW)),
        (1, worker_second(FAST)),
    ]
    assert [told[1] for told in counted if told[0] == "add"] == [
        worker_second(FAST),
        worker_second(SLOW),
        worker_second(FAST),
    ]


def test_job_whose_chunk_waits_for_its_other_card_after_a_failure_is_stopped_at_its_cost_limit(
    storage: LocalFolderStorage,
) -> None:
    low = replace(SPEC, max_cost=0.25)
    workers = fails_on_the_slow_card(fast_comes_after=NEVER, rounds=30)

    with pytest.raises(JobFailedError, match=r"reached its cost limit of \$0\.25"):
        rendered(storage, workers, spec=low)

    _, stays, failed = workers.calls
    assert failed.failed_at < 120
    assert failed.failed_at + 1200 < workers.clock.now < 0.25 / JOB_SECOND
    assert stays.cancelled


def test_job_that_stands_still_while_a_chunk_waits_for_its_other_card_says_what_the_chunk_failed_with(
    storage: LocalFolderStorage,
) -> None:
    workers = fails_on_the_slow_card(fast_comes_after=NEVER, rounds=30)

    with pytest.raises(JobFailedError) as stopped:
        rendered(storage, workers, start_minutes=10)

    _, _, failed = workers.calls
    assert str(stopped.value) == (
        "The worker for frames 3 to 4 never started: no worker took the chunk, and "
        "for 10 minutes no worker of the job rendered, so the job was stopped. "
        f"{chunk_start.WAIT_LONGER} Before the wait, frames 3 to 4 had failed with "
        "the GPU L40S: the card ran out of memory"
    )
    assert failed.failed_at + 600 <= workers.clock.now <= failed.failed_at + 600 + 4


def test_job_that_stands_still_with_no_failed_call_says_what_it_said_before(
    storage: LocalFolderStorage,
) -> None:
    workers = WorkersWithCards(Clock(), {FAST: {1: 10.0}, SLOW: NEVER}, rounds=30)

    with pytest.raises(JobFailedError) as stopped:
        rendered(storage, workers, start_minutes=10)

    assert str(stopped.value) == str(chunk_start.never_started(SECOND, 10))
    assert stopped.value.__cause__ is None


def test_count_kept_for_a_second_start_has_no_call_that_failed(
    storage: LocalFolderStorage,
) -> None:
    workers = fails_on_the_slow_card(rounds=30)
    counts = KeepsEveryCount()

    rendered(storage, workers, count=CountOfAJob(counts, "job-a", now=lambda: 0.0))

    _, stays, failed = workers.calls
    with_both = [kept for kept in counts.written if failed.object_id in kept.calls]
    after = counts.written[counts.written.index(with_both[-1]) + 1]
    assert len(with_both) > 3
    assert after.calls == (stays.object_id,)
    assert after.calls_a_second == pytest.approx(worker_second(FAST))


def test_call_that_fails_right_when_it_is_found_without_a_worker_is_not_called_with_any_card_again(
    storage: LocalFolderStorage,
) -> None:
    """The second try asks the chunk whether it has ended, and is the first to hear of the failure."""

    def went_on(modal_fails_at: float | None) -> WorkersWithCards:
        workers = WorkersWithCards(
            Clock(),
            {FAST: {1: 10.0, 3: 600.0}, SLOW: NEVER, TO_BE_HAD: NEVER},
            rounds=400,
        )
        if modal_fails_at is not None:
            workers.modal_fails[SLOW, 3] = (modal_fails_at, OUT_OF_MEMORY)

        def asked(calls: list[Any]) -> list[chunk_calls.Answer]:
            heard_by_the_second_try = (
                modal_fails_at is not None and workers.clock.now <= modal_fails_at + 1
            )
            return [
                chunk_calls.Answer()
                if heard_by_the_second_try and index
                else chunk_calls.answer_of(call)
                for index, call in enumerate(calls)
            ]

        rendered(storage, workers, gpu=ALL_THREE, asked=asked)
        return workers

    found_at = next(call.went for call in went_on(None).calls if call.card == TO_BE_HAD)

    workers = went_on(found_at)

    on_slow = next(call for call in workers.calls if call.card == SLOW)
    assert on_slow.failed_at == found_at
    assert workers.went(SLOW) == [3]
    assert workers.went(TO_BE_HAD) == []
    assert [call.card for call in workers.done if call.chunk == SECOND] == [FAST]


def test_chunk_out_on_two_cards_counts_once_for_the_containers_each_function_may_have(
    storage: LocalFolderStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both functions may have two containers, as they were made, and never three."""
    monkeypatch.setattr(modal_app, "volume_to_hand_on", lambda storage: "a Volume")
    caps: list[tuple[str, int, float]] = []
    workers = WorkersWithCards(
        Clock(), {FAST: {1: 10.0, 3: NEVER}, SLOW: 5.0}, rounds=300
    )

    def set_cap(function: Any, containers: int) -> None:
        caps.append((function.card, containers, workers.clock.now))

    rendered(storage, workers, set_cap=set_cap)

    _, stays, beside = workers.calls
    while_out_on_both = [
        (card, containers)
        for card, containers, at in caps
        if beside.went < at < stays.cancelled_at
    ]
    once_the_fast_call_is_ended = [
        (card, containers)
        for card, containers, at in caps
        if stays.cancelled_at <= at < stays.cancelled_at + 10
    ]
    assert all(containers <= 2 for _, containers, _ in caps)
    assert while_out_on_both == []
    assert once_the_fast_call_is_ended == [(FAST, 1)]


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
    workers = WorkersWithCards(Clock(), {FAST: 15.0, SLOW: 0.0}, rounds=3)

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
    waited = NEXT_CARD_SOONER_SECONDS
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


FAST_TOLD, SLOW_TOLD = [12.0, 22.0, 32.0], [350.0, 650.0, 950.0]
A_FAST_CHUNK, A_SLOW_CHUNK = 2.0 + 2 * 10.0, 50.0 + 2 * 300.0
TELLS_AFTER = 50.0
TOLD_ON = {FAST: FAST_TOLD, SLOW: SLOW_TOLD, TO_BE_HAD: SLOW_TOLD}


class AsksToTell(WithACard):
    def spawn(self, *arguments: Any, **more: Any) -> CallOnACard:
        call = super().spawn(*arguments, **more)
        self.workers.asked_to_tell.append(
            (call.start, call.card, more.get("frame_times"))
        )
        self.workers.asked_for_a_first_frame.append(
            (call.start, call.card, more.get("first_frame"))
        )
        return call


class TellsByCard(WorkersWithCards):
    """Workers of which each tells its chunk's first frames after fifty rounds, as its card renders.

    What a chunk has told is what the worker that told last wrote, with its
    call, as it is in storage. A worker with the fast card tells 10 seconds a
    frame, one with the slow card 300.
    """

    def __init__(self, *given: Any, **named: Any) -> None:
        super().__init__(*given, **named)
        self.asked_to_tell: list[tuple[int, str, object]] = []
        self.asked_for_a_first_frame: list[tuple[int, str, object]] = []
        self.read_at: list[float] = []
        self.read: list[set[Chunk]] = []
        self.fails_to_read: Exception | None = None
        self.names_its_call = True
        self.tells_after = TELLS_AFTER

    def with_options(self, **options: Any) -> WithACard:
        self.asked_for.append(options)
        return AsksToTell(self, options)

    def told(self) -> dict[Chunk, tuple[list[float], str | None]]:
        wrote = [
            call
            for call in self.calls
            if call.wrote_its_start
            and self.rounds - call.rounds_left >= self.tells_after
        ]
        wrote.sort(key=lambda call: call.took_it_at)
        return {
            call.chunk: (
                TOLD_ON[call.card],
                call.object_id if self.names_its_call else None,
            )
            for call in wrote
        }

    def frame_times(self) -> list[float] | None:
        return next((times for times, _ in self.told().values()), None)

    def frame_times_by_chunk(
        self, chunks: Any
    ) -> dict[Chunk, tuple[list[float], str | None]]:
        self.read_at.append(self.clock.now)
        self.read.append(set(chunks))
        if self.fails_to_read:
            raise self.fails_to_read
        return {chunk: told for chunk, told in self.told().items() if chunk in chunks}


def estimates_by_card(
    storage: LocalFolderStorage,
    monkeypatch: pytest.MonkeyPatch,
    workers: TellsByCard,
    gpu: str = BOTH,
    spec: JobSpec = SPEC,
    **settings: Any,
) -> tuple[list[Estimate], list[dict[str | None, Any]]]:
    """The estimates a job keeps, and what each card had told every time its seconds were made."""
    cards: list[dict[str | None, Any]] = []
    seconds_until_the_end = modal_app.seconds_until_the_end

    def until_the_end(*given: Any) -> float | None:
        cards.append(dict(given[7]))
        return seconds_until_the_end(*given)

    monkeypatch.setattr(modal_app, "seconds_until_the_end", until_the_end)
    kept: list[Estimate] = []
    rendered(
        storage,
        workers,
        gpu=gpu,
        spec=spec,
        **{
            "frame_times": workers.frame_times,
            "frame_times_by_chunk": workers.frame_times_by_chunk,
            "keep": kept.append,
            **settings,
        },
    )
    return kept, cards


def test_seconds_of_the_estimate_are_made_again_with_the_time_of_the_second_card_when_a_chunk_on_it_tells(
    storage: LocalFolderStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    workers = TellsByCard(Clock(), {FAST: {1: 0.0}, SLOW: 5.0}, rounds=300)

    kept, cards = estimates_by_card(storage, monkeypatch, workers)

    [slow_took_it] = [call.took_it_at for call in workers.calls if call.card == SLOW]
    video = video_seconds(4)
    from_the_fast_card, as_the_slow_one_starts, when_the_slow_one_told = kept
    assert from_the_fast_card.seconds == pytest.approx(
        TELLS_AFTER + (2 * 10.0) + video, abs=3
    )
    assert as_the_slow_one_starts.seconds == pytest.approx(
        slow_took_it + A_FAST_CHUNK + video, abs=3
    )
    assert when_the_slow_one_told.seconds == pytest.approx(
        slow_took_it + A_SLOW_CHUNK + video, abs=3
    )
    assert as_the_slow_one_starts.cost == from_the_fast_card.cost
    assert cards[0] == {}
    assert cards[-1] == {FAST: FAST_TOLD, SLOW: SLOW_TOLD}


def costs_by_card(
    monkeypatch: pytest.MonkeyPatch,
) -> list[tuple[tuple[Any, ...], float]]:
    """What the cost by card is worked out from, each time, and what it comes to."""
    made: list[tuple[tuple[Any, ...], float]] = []
    cost_by_card = modal_app.cost_by_card

    def records(*given: Any) -> float | None:
        cost = cost_by_card(*given)
        made.append((given, cost))
        return cost

    monkeypatch.setattr(modal_app, "cost_by_card", records)
    return made


def test_cost_of_the_estimate_is_made_again_by_card_when_a_chunk_on_the_second_card_tells(
    storage: LocalFolderStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = costs_by_card(monkeypatch)
    workers = TellsByCard(Clock(), {FAST: {1: 0.0}, SLOW: 5.0}, rounds=300)

    kept, _ = estimates_by_card(storage, monkeypatch, workers)

    from_the_fast_card, _, when_the_slow_one_told = kept
    [(given, cost)] = made
    spec, first_told, rendering, told, a_second, _, of_the_job, asked = given[:8]
    assert when_the_slow_one_told.cost == round(cost, 4)
    assert when_the_slow_one_told.cost > 3 * from_the_fast_card.cost
    assert (spec, first_told, asked) == (SPEC, FAST_TOLD, 2)
    assert told == {FAST: FAST_TOLD, SLOW: SLOW_TOLD}
    assert a_second == {FAST: worker_second(FAST), SLOW: worker_second(SLOW)}
    assert of_the_job == JOB_SECOND
    assert [
        (renders.chunk, [card for _, card in renders.workers]) for renders in rendering
    ] == [(FIRST, [FAST]), (SECOND, [SLOW])]
    [(since, _)] = rendering[1].workers
    left_of_the_slow_chunk = A_SLOW_CHUNK - since
    spent, containers = given[8:10]
    assert spent > 100 * worker_second(FAST)
    assert containers == 2
    assert given[14] == STOPPED_SECONDS
    assert cost == pytest.approx(
        spent
        + left_of_the_slow_chunk * worker_second(SLOW)
        + (left_of_the_slow_chunk + video_seconds(4)) * JOB_SECOND,
        rel=0.001,
    )


def test_job_whose_cost_by_card_is_above_its_limit_is_stopped_when_the_second_card_tells(
    storage: LocalFolderStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = costs_by_card(monkeypatch)
    limit = 0.25
    workers = TellsByCard(Clock(), {FAST: {1: 0.0}, SLOW: 5.0}, rounds=300)

    with pytest.raises(JobFailedError) as stopped:
        estimates_by_card(
            storage, monkeypatch, workers, spec=replace(SPEC, max_cost=limit)
        )

    [(_, cost)] = made
    assert cost > limit
    [slow] = [call for call in workers.calls if call.card == SLOW]
    assert workers.clock.now == pytest.approx(slow.took_it_at + TELLS_AFTER, abs=3)
    assert str(stopped.value) == (
        "A frame took 10 seconds on workers with the GPU RTX-PRO-6000 and 300 seconds "
        f"on workers with the GPU L40S. At that rate the whole job costs about ${cost:.2f}, "
        "which is above its cost limit of $0.25, so the job was stopped. "
        "To render the whole job, submit the snapshot again with a higher limit: "
        "`berd submit --max-cost`, or BERD_MAX_COST."
    )


def test_job_whose_cost_by_card_is_under_its_limit_renders_on(
    storage: LocalFolderStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = costs_by_card(monkeypatch)
    workers = TellsByCard(Clock(), {FAST: {1: 0.0}, SLOW: 5.0}, rounds=300)

    kept, _ = estimates_by_card(
        storage, monkeypatch, workers, spec=replace(SPEC, max_cost=5.0)
    )

    [(_, cost)] = made
    assert 0.25 < cost < 5.0
    assert kept[-1].cost == round(cost, 4)
    assert len(workers.done) == 2


def test_cost_by_card_that_is_under_the_first_estimate_is_kept_and_stops_nothing(
    storage: LocalFolderStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = costs_by_card(monkeypatch)
    workers = TellsByCard(Clock(), {FAST: {3: 100.0}, SLOW: 5.0}, rounds=300)

    kept, cards = estimates_by_card(
        storage, monkeypatch, workers, spec=replace(SPEC, max_cost=5.0)
    )

    [(_, cost)] = made
    assert list(cards[-1]) == [SLOW, FAST]
    assert kept[-1].cost == round(cost, 4) < kept[0].cost
    assert [call.card for call in workers.done] == [SLOW, FAST]


def test_cost_by_card_stops_no_job_whose_estimate_cannot_say_what_later_chunks_take(
    storage: LocalFolderStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = costs_by_card(monkeypatch)
    monkeypatch.setitem(TOLD_ON, FAST, [12.0])
    three_in_two_rounds = replace(THREE_CHUNKS, max_cost=0.25)
    workers = TellsByCard(Clock(), {FAST: {1: 0.0}, SLOW: 5.0}, rounds=300)

    kept: list[Estimate] = []

    with pytest.raises(JobFailedError) as stopped:
        estimates_by_card(
            storage,
            monkeypatch,
            workers,
            spec=three_in_two_rounds,
            keep=kept.append,
        )

    when_the_slow_one_told, at_the_limit = made
    assert when_the_slow_one_told[1] > 0.25 < at_the_limit[1]
    assert kept[-1].cost == round(at_the_limit[1], 4)
    assert kept[-1].first_frame is None
    [slow, *_] = [call for call in workers.calls if call.card == SLOW]
    assert workers.clock.now > slow.took_it_at + TELLS_AFTER + 30
    assert str(stopped.value) == (
        "The job reached its cost limit of $0.25, and its workers were stopped. "
        "A frame took 12 seconds on workers with the GPU RTX-PRO-6000 and 300 "
        "seconds on workers with the GPU L40S. At that rate the whole job costs "
        f"about ${at_the_limit[1]:.2f}. To render the whole job, submit the "
        "snapshot again with a higher limit: `berd submit --max-cost`, or "
        "BERD_MAX_COST."
    )


def test_job_on_two_cards_of_which_one_has_told_says_at_its_limit_what_its_first_frames_took(
    storage: LocalFolderStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    workers = TellsByCard(Clock(), {FAST: 0.0, SLOW: NEVER}, rounds=300)
    kept: list[Estimate] = []

    with pytest.raises(JobFailedError) as stopped:
        estimates_by_card(
            storage,
            monkeypatch,
            workers,
            spec=replace(SPEC, max_cost=0.2),
            keep=kept.append,
        )

    assert workers.clock.now > TELLS_AFTER + 10
    assert kept[0].cost < 0.2 < kept[-1].cost
    assert str(stopped.value) == (
        "The job reached its cost limit of $0.20, and its workers were stopped. "
        "The first 3 frames took 10 seconds each on workers with the GPU "
        f"RTX-PRO-6000. At that rate the whole job costs about ${kept[-1].cost:.2f}. "
        "To render the whole job, submit the snapshot again with a higher limit: "
        "`berd submit --max-cost`, or BERD_MAX_COST."
    )


def test_estimate_made_after_a_second_card_has_told_has_its_cost_by_card(
    storage: LocalFolderStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = costs_by_card(monkeypatch)
    workers = TellsByCard(Clock(), {FAST: {1: 0.0}, SLOW: 5.0}, rounds=300)

    def later_start(later: Any, first: Any) -> float | None:
        return 3.0 if workers.clock.now >= 200 else None

    kept, _ = estimates_by_card(
        storage,
        monkeypatch,
        workers,
        spec=THREE_CHUNKS,
        later_start=later_start,
        write_seconds=lambda: 2.5,
    )

    when_the_slow_one_told, with_a_later_start = made
    assert when_the_slow_one_told[0][11:14] == ([THIRD], 0.0, 2.5)
    assert with_a_later_start[0][11:14] == ([THIRD], 3.0, 2.5)
    assert kept[-1].cost == round(with_a_later_start[1], 4)


FIRST_FRAME_AFTER = 35.0
FIRST_FRAME_ON = {FAST: FAST_TOLD[0], SLOW: SLOW_TOLD[0], TO_BE_HAD: SLOW_TOLD[0]}
FROM_THE_FIRST_FRAME_OF_THE_SLOW = 2.0 + 2 * (SLOW_TOLD[0] - 2.0)


class TellsItsFirstFrame(TellsByCard):
    """Workers that also tell when their first frame was written, 35 rounds after they took a chunk.

    Only a worker that was asked for it tells, and it names its call.
    """

    def __init__(self, *given: Any, **named: Any) -> None:
        super().__init__(*given, **named)
        self.first_frames_read_at: list[float] = []
        self.first_frames_read: list[set[Chunk]] = []
        self.first_frame_on = dict(FIRST_FRAME_ON)

    def first_frames_by_chunk(self, chunks: Any) -> dict[Chunk, tuple[float, Any]]:
        self.first_frames_read_at.append(self.clock.now)
        self.first_frames_read.append(set(chunks))
        if self.fails_to_read:
            raise self.fails_to_read
        asked = {
            (start, card)
            for start, card, first_frame in self.asked_for_a_first_frame
            if first_frame
        }
        wrote = [
            call
            for call in self.calls
            if call.wrote_its_start
            and (call.start, call.card) in asked
            and self.rounds - call.rounds_left >= FIRST_FRAME_AFTER
        ]
        wrote.sort(key=lambda call: call.took_it_at)
        return {
            call.chunk: (self.first_frame_on[call.card], call.object_id)
            for call in wrote
            if call.chunk in chunks
        }


def at_their_first_frame(
    storage: LocalFolderStorage,
    monkeypatch: pytest.MonkeyPatch,
    workers: TellsItsFirstFrame,
    **settings: Any,
) -> tuple[list[Estimate], list[dict[str | None, Any]]]:
    return estimates_by_card(
        storage,
        monkeypatch,
        workers,
        **{"first_frames_by_chunk": workers.first_frames_by_chunk, **settings},
    )


def test_seconds_take_a_card_at_its_first_frame_until_a_chunk_on_it_has_told(
    storage: LocalFolderStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = costs_by_card(monkeypatch)
    workers = TellsItsFirstFrame(Clock(), {FAST: {1: 0.0}, SLOW: 5.0}, rounds=300)

    kept, cards = at_their_first_frame(storage, monkeypatch, workers)

    [slow_took_it] = [call.took_it_at for call in workers.calls if call.card == SLOW]
    video = video_seconds(4)
    *before, at_the_first_frame, when_the_slow_one_told = kept
    assert before[-1].seconds == pytest.approx(
        slow_took_it + A_FAST_CHUNK + video, abs=3
    )
    assert at_the_first_frame.seconds == pytest.approx(
        slow_took_it + FROM_THE_FIRST_FRAME_OF_THE_SLOW + video, abs=3
    )
    assert at_the_first_frame.seconds - at_the_first_frame.left == pytest.approx(
        slow_took_it + FIRST_FRAME_AFTER, abs=3
    )
    assert when_the_slow_one_told.seconds == pytest.approx(
        slow_took_it + A_SLOW_CHUNK + video, abs=3
    )
    from_the_fast_chunk = next(made for made in kept if not made.first_frame)
    assert at_the_first_frame.cost == from_the_fast_chunk.cost
    assert not at_the_first_frame.first_frame
    assert {FAST: FAST_TOLD, SLOW: [350.0, 698.0]} in cards
    assert cards[-1] == {FAST: FAST_TOLD, SLOW: SLOW_TOLD}
    [(given, _)] = made
    assert given[3] == {FAST: FAST_TOLD, SLOW: SLOW_TOLD}


def test_first_frame_of_a_card_stops_no_job_and_the_chunk_that_tells_does(
    storage: LocalFolderStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = costs_by_card(monkeypatch)
    workers = TellsItsFirstFrame(Clock(), {FAST: {1: 0.0}, SLOW: 5.0}, rounds=300)

    with pytest.raises(JobFailedError, match="A frame took 10 seconds on workers"):
        at_their_first_frame(
            storage, monkeypatch, workers, spec=replace(SPEC, max_cost=0.25)
        )

    [slow] = [call for call in workers.calls if call.card == SLOW]
    assert workers.clock.now == pytest.approx(slow.took_it_at + TELLS_AFTER, abs=3)
    assert workers.clock.now > slow.took_it_at + FIRST_FRAME_AFTER + 10
    assert len(made) == 1


def test_first_frames_are_read_only_until_each_card_has_one_or_has_told(
    storage: LocalFolderStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    workers = TellsItsFirstFrame(Clock(), {FAST: {1: 0.0}, SLOW: 5.0}, rounds=300)

    at_their_first_frame(storage, monkeypatch, workers)

    [slow_took_it] = [call.took_it_at for call in workers.calls if call.card == SLOW]
    assert workers.first_frames_read_at
    assert max(workers.first_frames_read_at) == pytest.approx(
        slow_took_it + FIRST_FRAME_AFTER, abs=3
    )
    for_the_first_estimate = [
        chunks for chunks in workers.first_frames_read if FIRST in chunks
    ]
    for_the_slow_card = workers.first_frames_read[len(for_the_first_estimate) :]
    assert for_the_slow_card
    assert all(chunks == {SECOND} for chunks in for_the_slow_card)
    assert max(workers.read_at) > max(workers.first_frames_read_at) + 10


def test_job_that_names_one_card_asks_for_no_first_frame_and_reads_none(
    storage: LocalFolderStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    chunks_of_four = replace(SPEC, frame_end=8, chunk_size=4)
    workers = TellsItsFirstFrame(Clock(), {FAST: 0.0}, rounds=300)

    at_their_first_frame(storage, monkeypatch, workers, gpu=FAST, spec=chunks_of_four)

    assert workers.asked_for_a_first_frame == [(1, FAST, None), (5, FAST, None)]
    assert workers.first_frames_read_at == []


def test_call_for_a_card_that_has_told_nothing_asks_for_its_first_frame(
    storage: LocalFolderStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    workers = TellsItsFirstFrame(Clock(), {FAST: 0.0, SLOW: NEVER}, rounds=300)

    at_their_first_frame(
        storage,
        monkeypatch,
        workers,
        spec=THREE_CHUNKS,
        later_start=lambda later, first: 3.0,
    )

    assert workers.asked_for_a_first_frame == [
        (1, FAST, True),
        (3, FAST, True),
        (5, FAST, None),
    ]


@pytest.mark.parametrize(
    "named",
    [None, "fc-of-another-job", "the call of the other chunk"],
    ids=["no call", "a call of another job", "the call of another chunk"],
)
def test_first_frame_that_names_no_call_the_job_process_made_for_its_chunk_tells_no_card(
    storage: LocalFolderStorage, monkeypatch: pytest.MonkeyPatch, named: str | None
) -> None:
    workers = TellsItsFirstFrame(Clock(), {FAST: {1: 0.0}, SLOW: 5.0}, rounds=300)
    read = workers.first_frames_by_chunk

    def first_frames_by_chunk(chunks: Any) -> dict[Chunk, tuple[float, Any]]:
        of_the_other = next(
            (call.object_id for call in workers.calls if call.chunk not in chunks), None
        )
        call = of_the_other if named == "the call of the other chunk" else named
        return {chunk: (after, call) for chunk, (after, _) in read(chunks).items()}

    _, cards = at_their_first_frame(
        storage, monkeypatch, workers, first_frames_by_chunk=first_frames_by_chunk
    )

    assert {FAST: FAST_TOLD, SLOW: [350.0, 698.0]} not in cards
    assert all(SLOW not in had or had[SLOW] == SLOW_TOLD for had in cards)
    assert cards[-1] == {FAST: FAST_TOLD, SLOW: SLOW_TOLD}


def test_first_frame_that_came_sooner_than_the_first_card_started_tells_nothing(
    storage: LocalFolderStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    workers = TellsItsFirstFrame(Clock(), {FAST: {1: 0.0}, SLOW: 5.0}, rounds=300)
    workers.first_frame_on[SLOW] = 1.5

    _, cards = at_their_first_frame(storage, monkeypatch, workers)

    assert all(SLOW not in had or had[SLOW] == SLOW_TOLD for had in cards)
    assert len(workers.first_frames_read_at) > 5


def test_first_frames_that_cannot_be_read_leave_the_seconds_as_they_were_and_the_job_ends(
    storage: LocalFolderStorage,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    workers = TellsItsFirstFrame(Clock(), {FAST: {1: 0.0}, SLOW: 5.0}, rounds=300)

    def not_read(chunks: Any) -> dict[Chunk, tuple[float, Any]]:
        raise OSError("the volume is away")

    _, cards = at_their_first_frame(
        storage, monkeypatch, workers, first_frames_by_chunk=not_read
    )

    assert len(workers.done) == 2
    assert all(SLOW not in had or had[SLOW] == SLOW_TOLD for had in cards)
    told = lines_of(capsys.readouterr().out)
    assert (
        told.count(
            "the job process could not make the seconds of the estimate again: "
            "OSError('the volume is away')"
        )
        == 1
    )


def test_first_frames_that_cannot_be_read_do_not_keep_a_job_above_its_cost_by_card_from_its_stop(
    storage: LocalFolderStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    three_at_once = replace(THREE_CHUNKS, max_workers=3, max_cost=0.25)
    workers = TellsItsFirstFrame(
        Clock(), {FAST: {1: 0.0}, SLOW: {3: 60.0}, TO_BE_HAD: {5: 0.0}}, rounds=300
    )

    def not_read(chunks: Any) -> dict[Chunk, tuple[float, Any]]:
        raise OSError("the volume is away")

    with pytest.raises(JobFailedError, match="A frame took 10 seconds on workers"):
        at_their_first_frame(
            storage,
            monkeypatch,
            workers,
            gpu=ALL_THREE,
            spec=three_at_once,
            first_frames_by_chunk=not_read,
        )

    [slow] = [call for call in workers.calls if (call.start, call.card) == (3, SLOW)]
    [third] = [
        call for call in workers.calls if (call.start, call.card) == (5, TO_BE_HAD)
    ]
    assert third.took_it_at < slow.took_it_at < third.took_it_at + TELLS_AFTER
    assert workers.clock.now == pytest.approx(third.took_it_at + TELLS_AFTER, abs=3)


def test_cost_by_card_takes_the_chunks_that_were_taken_from_their_workers_to_start_again(
    storage: LocalFolderStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = costs_by_card(monkeypatch)
    heavy = replace(THREE_CHUNKS, max_workers=3, max_cost=0.6)
    workers = TellsByCard(Clock(), {FAST: {1: 10.0}, SLOW: 5.0}, rounds=150)
    workers.tells_after = 20.0

    def frame_times() -> list[float] | None:
        return FAST_TOLD if workers.clock.now >= 120 else None

    estimates_by_card(
        storage,
        monkeypatch,
        workers,
        spec=heavy,
        frame_times=frame_times,
        frame_keys=lambda: (),
    )

    taken_back = [call for call in workers.calls if call.cancelled_at is not None]
    assert {(call.chunk, call.card) for call in taken_back} >= {
        (SECOND, SLOW),
        (THIRD, SLOW),
    }
    given, _ = made[0]
    rendering, told, again, waiting = given[2], given[3], given[10], given[11]
    assert told == {FAST: FAST_TOLD, SLOW: SLOW_TOLD}
    assert [renders.chunk for renders in rendering if renders.workers] == [FIRST]
    assert (again, waiting) == ([SECOND, THIRD], [])


def test_job_of_which_one_card_alone_tells_has_no_cost_by_card(
    storage: LocalFolderStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = costs_by_card(monkeypatch)
    workers = TellsByCard(Clock(), {FAST: 0.0, SLOW: NEVER}, rounds=300)

    def later_start(later: Any, first: Any) -> float | None:
        return 3.0 if workers.clock.now >= 200 else None

    kept, cards = estimates_by_card(
        storage, monkeypatch, workers, spec=THREE_CHUNKS, later_start=later_start
    )

    assert cards[-1] == {FAST: FAST_TOLD}
    assert len({estimate.cost for estimate in kept}) == 2
    assert made == []


def test_frame_times_of_chunks_are_read_only_while_a_card_that_has_not_told_renders(
    storage: LocalFolderStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    workers = TellsByCard(Clock(), {FAST: {1: 0.0}, SLOW: 5.0}, rounds=300)

    estimates_by_card(storage, monkeypatch, workers)

    [slow_took_it] = [call.took_it_at for call in workers.calls if call.card == SLOW]
    for_the_fast_card, *for_the_slow_card = workers.read_at
    assert for_the_fast_card == pytest.approx(TELLS_AFTER, abs=3)
    assert slow_took_it <= min(for_the_slow_card)
    assert max(for_the_slow_card) == pytest.approx(slow_took_it + TELLS_AFTER, abs=3)
    assert workers.read[0] == {FIRST}
    assert all(chunks == {SECOND} for chunks in workers.read[1:])
    assert workers.clock.now > slow_took_it + 2 * TELLS_AFTER


def test_frame_times_of_chunks_are_read_every_two_seconds_and_no_more_often(
    storage: LocalFolderStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(modal_app, "FRAME_TIMES_LOOK_SECONDS", 2.0)
    workers = TellsByCard(
        Clock(), {FAST: {1: 0.0}, SLOW: 5.0}, rounds=600, seconds_a_round=0.5
    )

    estimates_by_card(storage, monkeypatch, workers)

    assert len(workers.read_at) > 10
    assert all(later - earlier >= 2.0 for earlier, later in pairwise(workers.read_at))


def test_job_that_names_one_card_reads_no_frame_times_of_its_chunks(
    storage: LocalFolderStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    workers = TellsByCard(Clock(), {FAST: 0.0}, rounds=300)

    kept, cards = estimates_by_card(storage, monkeypatch, workers, gpu=FAST)

    assert len(kept) == 1
    assert workers.read_at == []
    assert cards == [{}]


def test_chunk_that_the_fast_card_took_over_tells_the_card_of_the_worker_that_wrote_its_frame_times(
    storage: LocalFolderStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    one_chunk = replace(SPEC, frame_end=2, max_workers=1)
    workers = TellsByCard(Clock(), {FAST: 60.0, SLOW: 5.0}, rounds=300)

    _, cards = estimates_by_card(storage, monkeypatch, workers, spec=one_chunk)

    fast, slow = workers.calls
    assert slow.took_it_at < fast.took_it_at <= slow.cancelled_at
    assert slow.cancelled_at < slow.took_it_at + TELLS_AFTER
    assert cards[-1] == {FAST: FAST_TOLD}


def test_frame_times_of_a_card_that_has_told_are_not_taken_again_while_another_card_renders_its_chunk(
    storage: LocalFolderStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    one_chunk = replace(SPEC, frame_end=2, max_workers=1)
    workers = TellsByCard(Clock(), {FAST: 100.0, SLOW: 5.0}, rounds=300)
    workers.tells_after = 20.0

    kept, cards = estimates_by_card(storage, monkeypatch, workers, spec=one_chunk)

    fast, slow = workers.calls
    assert slow.took_it_at + workers.tells_after < fast.took_it_at
    from_the_slow_card, when_the_fast_one_told = kept
    assert cards[-1] == {SLOW: SLOW_TOLD, FAST: FAST_TOLD}
    assert when_the_fast_one_told.seconds < from_the_slow_card.seconds
    assert len(workers.read_at) > len(kept)


def test_frame_times_that_name_no_call_the_job_process_made_for_their_chunk_tell_no_card(
    storage: LocalFolderStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    def cards_told(written_by: Any) -> dict[str | None, Any]:
        workers = TellsByCard(Clock(), {FAST: {1: 0.0}, SLOW: 5.0}, rounds=300)
        read = workers.frame_times_by_chunk

        def frame_times_by_chunk(chunks: Any) -> dict[Chunk, Any]:
            return {
                chunk: (times, written_by(workers, chunk, call))
                for chunk, (times, call) in read(chunks).items()
            }

        _, cards = estimates_by_card(
            storage, monkeypatch, workers, frame_times_by_chunk=frame_times_by_chunk
        )
        return cards[-1]

    def of_the_other_chunk(workers: TellsByCard, chunk: Chunk, call: str) -> str:
        return next(made.object_id for made in workers.calls if made.chunk != chunk)

    assert cards_told(lambda workers, chunk, call: call) == {
        FAST: FAST_TOLD,
        SLOW: SLOW_TOLD,
    }
    assert cards_told(lambda workers, chunk, call: None) == {}
    assert cards_told(lambda workers, chunk, call: "fc-of-another-job") == {}
    assert cards_told(of_the_other_chunk) == {}


def test_call_for_a_card_none_of_whose_chunks_has_told_asks_for_frame_times_when_the_job_has_its_estimate(
    storage: LocalFolderStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    three_at_once = replace(THREE_CHUNKS, max_workers=3)
    workers = TellsByCard(
        Clock(), {FAST: {1: 0.0}, SLOW: {3: 0.0}, TO_BE_HAD: {5: 0.0}}, rounds=300
    )

    kept, _ = estimates_by_card(
        storage, monkeypatch, workers, gpu=ALL_THREE, spec=three_at_once
    )

    assert kept[0].seconds - kept[0].left < NEXT_CARD_SECONDS
    assert workers.asked_to_tell == [
        (1, FAST, True),
        (3, FAST, True),
        (5, FAST, True),
        (3, SLOW, True),
        (5, SLOW, True),
        (5, TO_BE_HAD, True),
    ]


def test_call_for_a_card_that_has_told_asks_for_no_frame_times_when_the_job_has_its_estimate(
    storage: LocalFolderStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    workers = TellsByCard(Clock(), {FAST: 0.0, SLOW: NEVER}, rounds=300)

    estimates_by_card(
        storage,
        monkeypatch,
        workers,
        spec=THREE_CHUNKS,
        later_start=lambda later, first: 3.0,
    )

    assert workers.asked_to_tell == [
        (1, FAST, True),
        (3, FAST, True),
        (5, FAST, False),
    ]


def test_frame_times_that_cannot_be_read_leave_the_seconds_as_they_were_and_the_job_ends(
    storage: LocalFolderStorage,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    workers = TellsByCard(Clock(), {FAST: {1: 0.0}, SLOW: 5.0}, rounds=300)
    workers.fails_to_read = OSError("the volume is away")

    kept, cards = estimates_by_card(storage, monkeypatch, workers)

    assert len(workers.done) == 2
    assert len(kept) == 1
    assert cards == [{}]
    told = lines_of(capsys.readouterr().out)
    assert (
        told.count(
            "the job process could not make the seconds of the estimate again: "
            "OSError('the volume is away')"
        )
        == 1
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
