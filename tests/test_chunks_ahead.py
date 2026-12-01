import math
import re
from dataclasses import dataclass, field, replace
from itertools import pairwise
from typing import Any

import pytest

from berd.backends import chunk_calls, chunk_start, modal_app, modal_containers
from berd.backends.job_process import JobFailedError
from berd.backends.modal_app import render_on_workers, run_job_on_workers
from berd.core.job import Chunk, JobSpec, frame_key
from berd.core.local_storage import LocalFolderStorage

FAST, SLOW, SLOWEST = "RTX-PRO-6000", "L40S", "A10"
BOTH = f"{FAST},{SLOW}"
JOB_ID = "job-a"
BEFORE_THE_FIRST_FRAME = {FAST: 10.0, SLOW: 13.0, SLOWEST: 13.0}
HAND_OVER = 1.5
SLOW_COMES = 24.0
OWNERS_SCENE = {FAST: 24.0, SLOW: 100.0}
LIGHTER_SCENE = {FAST: 3.0, SLOW: 9.0}
TEN_WORKERS = JobSpec(
    snapshot_id="launch-20261130",
    blender_version="5.2.5",
    frame_start=1,
    frame_end=240,
    frame_rate=24,
    chunk_size=8,
    max_workers=10,
)
ROUNDS_AT_MOST = 400_000


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class TheTestEndsHereError(Exception):
    pass


@dataclass(eq=False)
class Container:
    id: str
    card: str
    came: float
    call: "Call | None" = None
    next_frame: float = 0.0
    frame_began: float = 0.0
    free_since: float = 0.0
    rendered: int = 0


@dataclass(eq=False)
class Call:
    modal: "ContainersWithCards"
    object_id: str
    chunk: Chunk
    card: str
    went: float
    cancelled_at: float | None = None
    taken_at: float | None = None
    taken_by: str | None = None
    done: bool = False
    again: bool = False

    def get(self, timeout: float) -> object:
        if self.modal.clock.now > self.modal.test_ends_after:
            raise TheTestEndsHereError
        self.modal.asked(self)
        if not self.done:
            raise TimeoutError
        return [*self.chunk.frames]

    def cancel(self) -> None:
        if self.cancelled_at is None and not self.done:
            self.cancelled_at = self.modal.clock.now
            self.modal.is_cancelled(self)

    @property
    def waits(self) -> bool:
        return self.taken_at is None and self.cancelled_at is None


@dataclass
class Function:
    modal: "ContainersWithCards"
    card: str

    @property
    def object_id(self) -> str:
        return f"fu-{self.card}"

    def spawn(self, *arguments: Any, **more: Any) -> Call:
        return self.modal.calls_a_chunk(Chunk(*arguments[2:4]), self.card)


@dataclass
class ContainersWithCards:
    """Containers of the cards of a job on a clock, as the clock of the design note has them.

    - A container of the first card comes when `first_card_comes` says, if a
      call waits for its card then. One of a later card comes `SLOW_COMES`
      seconds after a call asks for one and no container of that card is free.
    - A container that is free takes the call that waits longest for its
      card, `HAND_OVER` seconds after it got free, and is gone when none waits.
    - A worker renders the frames of its chunk that are not stored, one after
      the other. The frame it had begun when its call is cancelled is lost.
    - Each worker writes its start for its chunk: its call and its container.

    With `leaves_after_its_chunk`, a container of the first card is gone when
    it has ended a chunk, as one that Modal takes away. With
    `one_more_at_its_call`, one more container of the first card comes
    `comes_after_that` seconds after the first card was called so many times.

    With `takes_the_late_one_away_after`, Modal ends that one more container
    so many seconds after it took its first call, as when it preempts one.
    It runs the call again by itself: the call waits behind the others that
    wait for its card, and one more container of that card comes
    `comes_after_that` seconds later. The start the worker wrote stays, and
    Modal's list goes on naming the container that is gone for the call.
    Where no container of the card is left when the call is to run again,
    one comes for it.
    """

    clock: Clock
    frame_seconds: dict[str, float]
    first_card_comes: list[float]
    workers: int = 10
    step: float = 0.5
    leaves_after_its_chunk: bool = False
    test_ends_after: float = math.inf
    one_more_at_its_call: int | None = None
    comes_after_that: float = 10.0
    takes_the_late_one_away_after: float | None = None
    taken_away: list[Call] = field(default_factory=list)
    taken_away_at: list[float] = field(default_factory=list)
    taken_first: dict[Chunk, float] = field(default_factory=dict)
    asked_what_runs: list[tuple[str, int, frozenset[str]]] = field(default_factory=list)
    asked_what_runs_at: list[float] = field(default_factory=list)
    says_of_calls_nobody_asked_about: bool = False
    calls: list[Call] = field(default_factory=list)
    containers: list[Container] = field(default_factory=list)
    gone: list[Container] = field(default_factory=list)
    stored: dict[int, str] = field(default_factory=dict)
    marks: dict[Chunk, Call] = field(default_factory=dict)
    lost: float = 0.0
    most_at_work: int = 0
    over_since: dict[int, float] = field(default_factory=dict)
    longest_over: float = 0.0
    asks: int = 0
    stopped: list[str] = field(default_factory=list)
    taken_from_a_worker: list[Call] = field(default_factory=list)
    frames_left_at_400: dict[str, int] = field(default_factory=dict)

    def with_options(self, **options: Any) -> Function:
        return Function(self, options["gpu"])

    def calls_a_chunk(self, chunk: Chunk, card: str) -> Call:
        call = Call(self, f"fc-{len(self.calls) + 1}", chunk, card, self.clock.now)
        self.calls.append(call)
        of_the_first = [made for made in self.calls if made.card == card]
        if card == next(iter(self.frame_seconds)) and (
            len(of_the_first) == self.one_more_at_its_call
        ):
            self.first_card_comes.append(self.clock.now + self.comes_after_that)
        return call

    def running(self) -> list[Call]:
        return [call for call in self.calls if not call.done and not call.cancelled_at]

    def asked(self, call: Call) -> None:
        self.asks += 1
        assert self.asks < ROUNDS_AT_MOST, "The job does not end"
        running = self.running()
        if running and call is running[0]:
            self.clock.now += self.step
            self.goes_on()

    def at_work(self) -> list[Container]:
        return [container for container in self.containers if container.call]

    def waits_longest(self, card: str) -> Call | None:
        waits = [call for call in self.calls if call.card == card and call.waits]
        return next(iter(sorted(waits, key=lambda call: call.again)), None)

    def takes_away(self, container: Container) -> None:
        """Modal ends a container while it renders, and runs its call again when a container is free."""
        call = container.call
        self.lost += max(0.0, self.clock.now - container.frame_began)
        call.taken_at, call.again = None, True
        self.taken_away.append(call)
        self.taken_away_at.append(self.clock.now)
        self.containers.remove(container)
        self.gone.append(container)
        self.first_card_comes.append(self.clock.now + self.comes_after_that)

    def takes(self, container: Container, call: Call) -> None:
        now = self.clock.now
        call.taken_at, call.taken_by = now, container.id
        self.taken_first.setdefault(call.chunk, now)
        container.call = call
        container.frame_began = now + BEFORE_THE_FIRST_FRAME[container.card]
        container.next_frame = (
            container.frame_began + self.frame_seconds[container.card]
        )
        self.marks[call.chunk] = call

    def left_of(self, chunk: Chunk) -> list[int]:
        return [frame for frame in chunk.frames if frame not in self.stored]

    def is_cancelled(self, call: Call) -> None:
        """Modal cancels the call in its container: the worker stops, and its container is free."""
        for container in self.containers:
            if container.call is call:
                self.lost += max(0.0, self.clock.now - container.frame_began)
                self.taken_from_a_worker.append(call)
                container.call = None
                container.free_since = self.clock.now

    def stops(self, container_id: str) -> None:
        self.stopped.append(container_id)
        for container in list(self.containers):
            if container.id == container_id:
                assert container.call is None or container.call.done, (
                    f"{container_id} was stopped while it rendered"
                )
                self.containers.remove(container)
                self.gone.append(container)

    def comes(self, card: str) -> Container:
        container = Container(
            f"ta-{len(self.containers) + len(self.gone) + 1}", card, self.clock.now
        )
        self.containers.append(container)
        return container

    def goes_on(self) -> None:
        now = self.clock.now
        cards = list(self.frame_seconds)
        for container in self.at_work():
            call = container.call
            while container.call and now >= container.next_frame:
                left = self.left_of(call.chunk)
                if left:
                    self.stored[left[0]] = container.card
                    container.rendered += 1
                if len(left) <= 1:
                    call.done = True
                    container.call = None
                    container.free_since = container.next_frame
                    if self.leaves_after_its_chunk and container.card == cards[0]:
                        self.containers.remove(container)
                        self.gone.append(container)
                else:
                    container.frame_began = container.next_frame
                    container.next_frame += self.frame_seconds[container.card]
        late = [c for c in self.at_work() if c.card == cards[0]][1:]
        after = self.takes_the_late_one_away_after
        due = after is not None and not self.taken_away and bool(late)
        if due and now - late[0].call.taken_at >= after:
            self.takes_away(late[0])
        for container in list(self.containers):
            if container.call or now - container.free_since < HAND_OVER:
                continue
            waits = self.waits_longest(container.card)
            if waits:
                self.takes(container, waits)
            else:
                self.containers.remove(container)
                self.gone.append(container)
        runs_again = any(call.again and call.waits for call in self.calls)
        of_the_first = [c for c in self.containers if c.card == cards[0]]
        if runs_again and not of_the_first and not self.first_card_comes:
            self.first_card_comes.append(now + self.comes_after_that)
        while (
            self.first_card_comes
            and self.first_card_comes[0] <= now
            and self.waits_longest(cards[0])
        ):
            self.first_card_comes.pop(0)
            self.takes(self.comes(cards[0]), self.waits_longest(cards[0]))
        for card in cards[1:]:
            free = [c for c in self.containers if c.card == card and not c.call]
            for call in self.calls:
                asked_long_ago = now - call.went >= SLOW_COMES
                if call.card == card and call.waits and asked_long_ago and not free:
                    self.takes(self.comes(card), call)
        if now == 400.0 - self.step:
            self.frames_left_at_400 = {
                container.call.object_id: len(self.left_of(container.call.chunk))
                for container in self.at_work()
            }
        at_work = len(self.at_work())
        self.most_at_work = max(self.most_at_work, at_work)
        if at_work > self.workers:
            self.over_since.setdefault(0, now)
        elif self.over_since:
            since = self.over_since.pop(0)
            self.longest_over = max(self.longest_over, now - since)

    def listed(self, function_id: str, calls: int) -> dict[str, set[str]]:
        return {
            call.object_id: {call.taken_by}
            for call in self.calls
            if f"fu-{call.card}" == function_id and call.taken_by
        }

    def no_container_runs(self, function_id: str, listed: int, calls: Any) -> set[str]:
        """Of these calls, those whose container is gone: what Modal's list and its records of containers say."""
        self.asked_what_runs.append((function_id, listed, frozenset(calls)))
        self.asked_what_runs_at.append(self.clock.now)
        there = {container.id for container in self.containers}
        of_others = (
            {"fc-of-another-job"} if self.says_of_calls_nobody_asked_about else ()
        )
        return {
            call.object_id
            for call in self.calls
            if call.object_id in calls
            and f"fu-{call.card}" == function_id
            and not call.done
            and call.taken_by not in there
        }.union(of_others)

    def started(self) -> dict[Chunk, float]:
        return {
            chunk: self.clock.now - (call.taken_at or self.taken_first[chunk])
            for chunk, call in self.marks.items()
        }

    def named(self, chunk: Chunk) -> str | None:
        return self.marks[chunk].object_id if chunk in self.marks else None

    def container(self, chunk: Chunk) -> str | None:
        return self.marks[chunk].taken_by if chunk in self.marks else None

    def frame_keys(self) -> list[str]:
        return [frame_key(JOB_ID, frame) for frame in self.stored]

    def frames_of(self, card: str) -> int:
        return sum(of == card for of in self.stored.values())

    def came(self, card: str) -> int:
        return sum(c.card == card for c in [*self.containers, *self.gone])


@pytest.fixture(autouse=True)
def rounds_without_a_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chunk_calls, "POLL_SECONDS", 0)
    monkeypatch.setattr(modal_containers, "LOOK_SECONDS", 0)
    monkeypatch.setattr(chunk_start, "LOOK_SECONDS", 0)
    monkeypatch.setattr(modal_app, "FRAME_TIMES_LOOK_SECONDS", 0)


def rendered(
    tmp_path: Any,
    scene: dict[str, float],
    first_card_comes: list[float],
    spec: JobSpec = TEN_WORKERS,
    gpu: str = BOTH,
    chunks: list[Chunk] | None = None,
    **settings: Any,
) -> ContainersWithCards:
    modal = ContainersWithCards(
        Clock(), dict(scene), sorted(first_card_comes), spec.max_workers
    )
    knobs = (
        "leaves_after_its_chunk",
        "one_more_at_its_call",
        "takes_the_late_one_away_after",
        "says_of_calls_nobody_asked_about",
    )
    for knob in [name for name in settings if name in knobs]:
        setattr(modal, knob, settings.pop(knob))
    if settings.pop("modal_says_what_runs", False):
        settings["no_container_runs"] = modal.no_container_runs
    chunks = chunks or spec.chunks()
    results = render_on_workers(
        LocalFolderStorage(tmp_path / "storage"),
        JOB_ID,
        gpu,
        spec,
        chunks,
        tasks={"5.2.5": modal},
        clock=modal.clock,
        container=modal.container,
        **{
            "containers_listed": modal.listed,
            "started": modal.started,
            "named": modal.named,
            "frame_keys": modal.frame_keys,
            "stop_worker": modal.stops,
            **settings,
        },
    )
    assert results == [[*chunk.frames] for chunk in chunks]
    assert sorted(modal.stored) == [*spec.frames]
    return modal


def lines_of(written: str) -> list[str]:
    start = re.compile(rf"\S+ berd job {JOB_ID}: ")
    return [start.sub("", line) for line in written.splitlines() if start.match(line)]


AHEAD = "the chunk is called ahead of its turn with the GPU RTX-PRO-6000"


@dataclass(frozen=True)
class Ends:
    """How a job ended: the seconds to its last frame, the frames of each card, and what it cost in work and containers."""

    seconds: float
    frames_of_the_first: int
    frames_of_the_second: int
    taken_from_a_worker: int
    containers_of_the_second: int


def ended(modal: ContainersWithCards) -> Ends:
    return Ends(
        round(modal.clock.now),
        modal.frames_of(FAST),
        modal.frames_of(SLOW),
        len(modal.taken_from_a_worker),
        modal.came(SLOW),
    )


TODAY_STARTED_OF_THE_SECOND = {
    "ten after 40 s": 0,
    "three after two minutes": 30,
    "three after 13 minutes": 10,
    "ten after 13 minutes": 10,
    "never": 10,
}


@pytest.mark.parametrize(
    ("first_card_comes", "ends"),
    [
        ([40.0] * 10, Ends(649, 240, 0, 0, 0)),
        ([120.0] * 3, Ends(1578, 159, 81, 14, 18)),
        ([780.0] * 3, Ends(1796, 104, 136, 3, 10)),
        ([780.0] * 10, Ends(1221, 170, 70, 10, 10)),
        ([], Ends(2486, 0, 240, 0, 10)),
    ],
    ids=TODAY_STARTED_OF_THE_SECOND,
)
def test_job_of_three_rounds_on_two_cards_whose_first_card_comes_late_or_never(
    tmp_path: Any,
    request: pytest.FixtureRequest,
    first_card_comes: list[float],
    ends: Ends,
) -> None:
    """Ten workers, 240 frames in 30 chunks, 24 s a frame on the first card and 100 s on the second.

    Before chunks were called ahead, the job process ended these at 649,
    1,722, 2,486, 2,486 and 2,486 s, with 0, 30, 0, 0 and 0 chunks taken from
    a worker.
    """
    came = len(first_card_comes)

    modal = rendered(tmp_path, OWNERS_SCENE, first_card_comes)

    assert ended(modal) == ends
    case = request.node.callspec.id
    assert modal.came(SLOW) <= TODAY_STARTED_OF_THE_SECOND[case]
    assert modal.came(FAST) == came
    assert modal.most_at_work <= TEN_WORKERS.max_workers + came
    assert modal.longest_over <= 2 * modal.step


@pytest.mark.parametrize(
    ("first_card_comes", "ends"),
    [
        ([120.0] * 3, Ends(296, 102, 138, 7, 10)),
        ([180.0] * 10, Ends(238, 120, 120, 10, 10)),
    ],
    ids=["three after two minutes", "ten after 3 minutes"],
)
def test_job_of_a_lighter_scene_takes_the_first_card_that_comes_after_its_first_round(
    tmp_path: Any, first_card_comes: list[float], ends: Ends
) -> None:
    """3 s a frame on the first card and 9 s on the second. Before, 302 s both, and the ten rendered nothing."""
    modal = rendered(tmp_path, LIGHTER_SCENE, first_card_comes)

    assert ended(modal) == ends
    assert modal.longest_over <= 2 * modal.step


TWO_WORKERS = replace(TEN_WORKERS, frame_end=32, chunk_size=4, max_workers=2)


def chunk_of(first_frame: int, spec: JobSpec = TWO_WORKERS) -> Chunk:
    return next(chunk for chunk in spec.chunks() if chunk.start == first_frame)


def calls_of(modal: ContainersWithCards, first_frame: int) -> list[Call]:
    return [call for call in modal.calls if call.chunk.start == first_frame]


def test_chunk_is_called_ahead_with_the_first_card_alone_once_no_call_waits_for_it(
    tmp_path: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    """Two workers on the second card. Their own calls for the first are ended when each has one frame left."""
    modal = rendered(tmp_path, OWNERS_SCENE, [], spec=TWO_WORKERS)

    lines = lines_of(capsys.readouterr().out)
    one_frame_left = [n for n, line in enumerate(lines) if "has one frame" in line]
    first_ahead = next(n for n, line in enumerate(lines) if AHEAD in line)
    assert len(one_frame_left) >= 2 and one_frame_left[1] < first_ahead
    assert lines[first_ahead] == (
        f"frames 9 to 12: {AHEAD}, for a container with that card that comes"
    )
    (ahead,) = calls_of(modal, 9)[:1]
    assert ahead.card == FAST and ahead.taken_at is None
    waiting_at_once = [
        sum(
            call.card == FAST and call.went <= at and (call.cancelled_at or 1e9) > at
            for call in modal.calls
        )
        for at in range(0, round(modal.clock.now), 5)
    ]
    assert max(waiting_at_once) == 2


def test_container_of_the_first_card_that_comes_takes_a_chunk_called_ahead_and_the_slower_worker_that_started_last_is_ended(
    tmp_path: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    modal = rendered(tmp_path, OWNERS_SCENE, [500.0], spec=TWO_WORKERS)

    lines = lines_of(capsys.readouterr().out)
    came, on_slower = calls_of(modal, 9)[0], calls_of(modal, 17)[0]
    assert (came.card, came.taken_at, came.done) == (FAST, 500.0, True)
    assert (
        lines.count(
            "frames 9 to 12: a worker with the GPU RTX-PRO-6000 has started on the chunk, "
            "so 3 render, and the job may have 2"
        )
        == 1
    )
    assert (
        lines.count(
            "frames 17 to 20: the worker with the GPU L40S that started last is ended, "
            "and its chunk waits again"
        )
        == 1
    )
    assert (on_slower.card, on_slower.taken_at) == (SLOW, 459.0)
    assert 500.0 <= on_slower.cancelled_at <= 500.0 + 2 * modal.step
    assert on_slower.taken_by in modal.stopped
    assert modal.longest_over <= 2 * modal.step
    again = calls_of(modal, 17)[1]
    assert again.went > on_slower.cancelled_at and again.done


def test_worker_that_is_ended_for_a_card_that_came_is_one_whose_start_named_its_call(
    tmp_path: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    """The slower worker that started last was the second to take its chunk, by the job process's own look."""
    modal = rendered(tmp_path, OWNERS_SCENE, [500.0], spec=TWO_WORKERS)

    kept, ended_for_it = calls_of(modal, 21)[0], calls_of(modal, 17)[0]
    assert kept.taken_at == ended_for_it.taken_at
    assert kept.cancelled_at is None and kept.done
    assert [
        call.cancelled_at is None for call in calls_of(modal, 1) if call.card == SLOW
    ] == [True]


def test_chunk_of_a_worker_that_was_ended_for_a_card_that_came_keeps_the_frames_it_stored(
    tmp_path: Any,
) -> None:
    """The first card comes when the slower workers of the second round have stored two frames."""
    modal = rendered(tmp_path, OWNERS_SCENE, [700.0], spec=TWO_WORKERS)

    ended_for_it = next(call for call in modal.taken_from_a_worker if call.card == SLOW)
    of_the_chunk = [modal.stored[frame] for frame in ended_for_it.chunk.frames]
    assert of_the_chunk.count(SLOW) == 2
    assert of_the_chunk == [SLOW, SLOW, FAST, FAST] or of_the_chunk.count(SLOW) == 2
    assert len(calls_of(modal, ended_for_it.chunk.start)) >= 2


def test_worker_of_the_first_card_that_ends_its_chunk_takes_a_chunk_no_worker_has(
    tmp_path: Any,
) -> None:
    """After the card has joined, no chunk is taken from a worker until the last round."""
    modal = rendered(
        tmp_path, OWNERS_SCENE, [500.0], spec=replace(TWO_WORKERS, frame_end=64)
    )

    joined, *later = modal.taken_from_a_worker
    assert joined.cancelled_at <= 501.0
    in_the_last_round = [call for call in later if call.chunk.end > 56]
    assert later == in_the_last_round
    of_the_first = [call for call in modal.calls if call.taken_by == "ta-3"]
    assert len(of_the_first) >= 8
    assert all(call.done for call in of_the_first)


def test_place_of_a_slower_worker_that_ended_its_chunk_gets_a_chunk_with_its_card_alone(
    tmp_path: Any,
) -> None:
    modal = rendered(tmp_path, OWNERS_SCENE, [], spec=TWO_WORKERS)

    second_round = [*calls_of(modal, 17), *calls_of(modal, 21)]
    assert [call.card for call in second_round] == [SLOW, SLOW]
    assert all(call.taken_at - call.went <= 2 for call in second_round)
    assert modal.came(SLOW) == 2


def test_chunks_that_wait_ahead_get_the_places_when_no_chunk_is_left_to_hand_out(
    tmp_path: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    """The first card never comes: the two chunks that waited for it are rendered by the workers there are."""
    modal = rendered(tmp_path, OWNERS_SCENE, [], spec=TWO_WORKERS)

    lines = lines_of(capsys.readouterr().out)
    given_a_place = [
        line
        for line in lines
        if "no chunk is left to hand out, so the chunk that waited ahead is called "
        "with the GPU L40S as well" in line
    ]
    assert len(given_a_place) == 2
    assert modal.came(SLOW) == 2 and modal.came(FAST) == 0
    assert modal.frames_of(SLOW) == 32
    without_a_wait = 4 * (13 + 4 * 100.0) + 46.0
    assert modal.clock.now == pytest.approx(without_a_wait, abs=20)


def test_job_of_one_round_calls_no_chunk_ahead_and_makes_the_calls_it_made(
    tmp_path: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    """Ten chunks on ten workers: each is called with the first card, and with the second after 20 s."""
    one_round = replace(TEN_WORKERS, frame_end=80)

    modal = rendered(tmp_path, OWNERS_SCENE, [300.0] * 3, spec=one_round)

    lines = lines_of(capsys.readouterr().out)
    assert not any("ahead" in line for line in lines)
    assert [(call.chunk.start, call.card) for call in modal.calls[:10]] == [
        (chunk.start, FAST) for chunk in one_round.chunks()
    ]
    assert sorted((call.chunk.start, call.card) for call in modal.calls[10:]) == [
        (chunk.start, SLOW) for chunk in one_round.chunks()
    ]
    assert {call.went for call in modal.calls} == {0.0, 20.5}


def test_job_that_names_one_card_calls_no_chunk_ahead(
    tmp_path: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    modal = rendered(tmp_path, {FAST: 24.0}, [30.0] * 4 + [200.0] * 6, gpu=FAST)

    lines = lines_of(capsys.readouterr().out)
    assert not any("ahead" in line for line in lines)
    assert [call.chunk for call in modal.calls] == TEN_WORKERS.chunks()
    assert modal.most_at_work == 10


def test_job_whose_first_card_comes_for_every_chunk_calls_no_chunk_ahead(
    tmp_path: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    modal = rendered(tmp_path, OWNERS_SCENE, [10.0] * 10)

    lines = lines_of(capsys.readouterr().out)
    assert not any("ahead" in line for line in lines)
    assert [(call.chunk, call.card) for call in modal.calls] == [
        (chunk, FAST) for chunk in TEN_WORKERS.chunks()
    ]


def test_chunk_called_ahead_is_not_told_as_called_until_it_has_a_place(
    tmp_path: Any,
) -> None:
    """The status counts the chunks that were told as called and have no start as waiting for a worker."""
    told: list[tuple[float, Chunk]] = []
    clock: list[Clock] = []

    def called(chunks: list[Chunk]) -> None:
        told.extend((clock[0].now if clock else 0.0, chunk) for chunk in chunks)

    modal = ContainersWithCards(Clock(), dict(OWNERS_SCENE), [], 2)
    clock.append(modal.clock)
    render_on_workers(
        LocalFolderStorage(tmp_path / "storage"),
        JOB_ID,
        BOTH,
        TWO_WORKERS,
        TWO_WORKERS.chunks(),
        tasks={"5.2.5": modal},
        clock=modal.clock,
        container=modal.container,
        containers_listed=modal.listed,
        started=modal.started,
        named=modal.named,
        frame_keys=modal.frame_keys,
        stop_worker=modal.stops,
        called=called,
    )

    ahead, with_the_second = calls_of(modal, 9)[:2]
    assert ahead.card == FAST and with_the_second.card == SLOW
    assert sorted(chunk.start for _, chunk in told) == [
        chunk.start for chunk in TWO_WORKERS.chunks()
    ]
    told_at = {chunk.start: at for at, chunk in told}
    assert told_at[9] >= with_the_second.went - 2 * modal.step
    assert told_at[9] > ahead.went + 100
    assert told_at[17] == pytest.approx(calls_of(modal, 17)[0].went, abs=1)


def test_place_that_a_worker_of_the_first_card_does_not_come_back_for_goes_to_a_chunk_that_waits_ahead(
    tmp_path: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    """The container of the first card is gone after its chunk. Its place is free for a minute, then a chunk gets it with the second card."""
    modal = rendered(
        tmp_path,
        OWNERS_SCENE,
        [500.0],
        spec=replace(TWO_WORKERS, frame_end=64),
        leaves_after_its_chunk=True,
    )

    lines = lines_of(capsys.readouterr().out)
    given = [
        line for line in lines if "a place of the job was free for 60 seconds" in line
    ]
    assert len(given) == 1
    assert given[0].endswith(
        "so the chunk that waited ahead is called with the GPU L40S as well"
    )
    assert modal.came(FAST) == 1 and modal.came(SLOW) == 3
    assert modal.most_at_work <= 3


def with_a_forged_start(
    tmp_path: Any, names: str | None, test_ends_after: float = math.inf
) -> tuple[ContainersWithCards, list[object]]:
    """A job whose first card never comes, with a start for a chunk that waits ahead which no container wrote."""
    modal = ContainersWithCards(Clock(), dict(OWNERS_SCENE), [], 2)
    modal.test_ends_after = test_ends_after
    forged = chunk_of(9)

    def started() -> dict[Chunk, float]:
        marks = modal.started()
        if modal.clock.now > 400 and forged not in modal.marks:
            marks[forged] = 5.0
        return marks

    def named(chunk: Chunk) -> str | None:
        if chunk == forged and forged not in modal.marks:
            return names
        return modal.named(chunk)

    results = render_on_workers(
        LocalFolderStorage(tmp_path / "storage"),
        JOB_ID,
        BOTH,
        TWO_WORKERS,
        TWO_WORKERS.chunks(),
        tasks={"5.2.5": modal},
        clock=modal.clock,
        container=modal.container,
        containers_listed=modal.listed,
        started=started,
        named=named,
        frame_keys=modal.frame_keys,
        stop_worker=modal.stops,
    )
    return modal, results


@pytest.mark.parametrize(
    "names",
    ["fc-of-another-job", "fc-1", "fc-6"],
    ids=["unknown", "ended", "of another chunk"],
)
def test_start_for_a_chunk_that_waits_ahead_which_names_no_call_of_that_chunk_changes_nothing(
    tmp_path: Any, capsys: pytest.CaptureFixture[str], names: str
) -> None:
    """A worker can write a start for any chunk of its job. The id of a call that waits is in no file."""
    modal, results = with_a_forged_start(tmp_path, names)
    as_without, _ = with_a_forged_start(tmp_path / "without", "fc-nobody-wrote-this")

    lines = lines_of(capsys.readouterr().out)
    assert results == [[*chunk.frames] for chunk in TWO_WORKERS.chunks()]
    assert not any("that started last is ended" in line for line in lines)
    assert modal.taken_from_a_worker == []
    assert modal.most_at_work == 2
    assert [(call.chunk, call.card, call.went) for call in modal.calls] == [
        (call.chunk, call.card, call.went) for call in as_without.calls
    ]


def test_start_that_names_no_call_ends_no_worker_and_keeps_its_own_chunk_waiting(
    tmp_path: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    """Such a start counts for the call that went out last, as everywhere: the chunk looks taken.

    No worker is ended for it. The chunk waits for the first card, in its own
    job, as a chunk with such a start did before chunks were called ahead.
    """
    modal, results = with_a_forged_start(tmp_path, None, test_ends_after=4000.0)

    lines = lines_of(capsys.readouterr().out)
    assert not any("that started last is ended" in line for line in lines)
    assert modal.taken_from_a_worker == []
    assert modal.most_at_work == 2
    kept_waiting = chunk_of(9)
    assert [type(result) for result in results].count(TheTestEndsHereError) == 1
    assert sorted(modal.stored) == [
        frame for frame in TWO_WORKERS.frames if frame not in kept_waiting.frames
    ]
    assert [call.card for call in calls_of(modal, 9)] == [FAST]


def test_chunk_is_called_ahead_with_the_first_of_three_cards_alone(
    tmp_path: Any,
) -> None:
    """Workers on the second and the third card: the calls ahead are for the first."""
    three_cards = {FAST: 24.0, SLOW: 60.0, SLOWEST: 100.0}
    modal = ContainersWithCards(Clock(), three_cards, [], 2)
    spec = TWO_WORKERS
    render_on_workers(
        LocalFolderStorage(tmp_path / "storage"),
        JOB_ID,
        f"{FAST},{SLOW},{SLOWEST}",
        spec,
        spec.chunks(),
        tasks={"5.2.5": modal},
        clock=modal.clock,
        container=modal.container,
        containers_listed=modal.listed,
        started=modal.started,
        named=modal.named,
        frame_keys=modal.frame_keys,
        stop_worker=modal.stops,
    )

    alone = [
        call
        for call in modal.calls
        if not any(
            other.chunk == call.chunk and other.went <= call.went and other is not call
            for other in modal.calls
        )
    ]
    assert {call.card for call in alone if call.chunk.start in (9, 13)} == {FAST}
    assert sorted(modal.stored) == [*spec.frames]


def test_functions_of_a_job_may_have_no_more_containers_than_it_has_workers_while_chunks_wait_ahead(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every chunk is handed out while two wait ahead: four chunks are out, and the job has two places.

    Each function may have two containers then, as it was made: no more, and
    the first card no fewer, so that a container of it can still come and join.
    """
    monkeypatch.setattr(modal_app, "volume_to_hand_on", lambda storage: "a Volume")
    caps: list[tuple[str, int, float]] = []
    clock: list[Clock] = []

    def set_cap(function: Function, containers: int) -> None:
        caps.append((function.card, containers, clock[0].now))

    modal = ContainersWithCards(Clock(), dict(OWNERS_SCENE), [1000.0], 2)
    clock.append(modal.clock)
    results = render_on_workers(
        LocalFolderStorage(tmp_path / "storage"),
        JOB_ID,
        BOTH,
        TWO_WORKERS,
        TWO_WORKERS.chunks(),
        tasks={"5.2.5": modal},
        clock=modal.clock,
        container=modal.container,
        containers_listed=modal.listed,
        started=modal.started,
        named=modal.named,
        frame_keys=modal.frame_keys,
        stop_worker=modal.stops,
        set_cap=set_cap,
    )

    assert results == [[*chunk.frames] for chunk in TWO_WORKERS.chunks()]
    all_handed_out = max(call.went for call in modal.calls if call.chunk.start == 29)
    assert all_handed_out < 1000.0
    assert all(containers <= 2 for _, containers, _ in caps)
    before_the_card_came = [cap for cap in caps if cap[2] < 1000.0]
    assert before_the_card_came == []
    assert modal.came(FAST) == 1 and modal.frames_of(FAST) > 0


def test_chunk_that_waits_ahead_is_a_chunk_no_worker_has_to_the_estimate(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first estimate is made while two chunks wait ahead: its seconds are worked out for the two workers there are."""
    taken: list[dict[str, Any]] = []
    estimate_from = modal_app.estimate_from

    def keeps_what_it_is_given(*given: Any, **named: Any) -> Any:
        taken.append(named)
        return estimate_from(*given, **named)

    monkeypatch.setattr(modal_app, "estimate_from", keeps_what_it_is_given)
    modal = ContainersWithCards(Clock(), dict(OWNERS_SCENE), [], 2)
    kept: list[Any] = []
    render_on_workers(
        LocalFolderStorage(tmp_path / "storage"),
        JOB_ID,
        BOTH,
        TWO_WORKERS,
        TWO_WORKERS.chunks(),
        tasks={"5.2.5": modal},
        clock=modal.clock,
        container=modal.container,
        containers_listed=modal.listed,
        started=modal.started,
        named=modal.named,
        frame_keys=modal.frame_keys,
        stop_worker=modal.stops,
        frame_times=lambda: [113.0, 213.0, 313.0] if modal.clock.now > 400 else None,
        keep=kept.append,
    )

    first = taken[0]
    with_a_worker = [renders for renders in first["rendering"] if renders.workers]
    ahead = [chunk_of(9), chunk_of(13)]
    assert len(with_a_worker) == 2
    assert all(renders.chunk not in ahead for renders in with_a_worker)
    assert [chunk for chunk in first["waiting"] if chunk in ahead] == ahead
    assert first["again"] == []
    assert kept


THREE_WORKERS = replace(TEN_WORKERS, frame_end=64, chunk_size=4, max_workers=3)


def test_slower_worker_that_started_last_is_ended_and_the_one_that_started_before_it_renders_on(
    tmp_path: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    """One container of the first card comes at once and takes chunks over, so the slower workers start at different times. A second comes after 400 s."""
    forgotten: list[Chunk] = []

    modal = rendered(
        tmp_path,
        OWNERS_SCENE,
        [30.0, 400.0],
        spec=THREE_WORKERS,
        forget=forgotten.extend,
    )

    lines = lines_of(capsys.readouterr().out)
    (joined,) = [line for line in lines if "render, and the job may have" in line]
    assert joined.endswith("so 4 render, and the job may have 3")
    on_the_second_then = [
        call
        for call in modal.calls
        if call.card == SLOW
        and call.taken_at is not None
        and call.taken_at < 400.0
        and (call.cancelled_at or math.inf) >= 400.0
        and not (call.done and modal.frames_left_at_400.get(call.object_id) == 0)
    ]
    still_at_work = [
        call
        for call in on_the_second_then
        if call.object_id in modal.frames_left_at_400
    ]
    started_first, started_last = sorted(still_at_work, key=lambda call: call.taken_at)
    assert started_first.taken_at < started_last.taken_at - 60
    assert 400.0 <= started_last.cancelled_at <= 400.0 + 2 * modal.step
    assert started_first.cancelled_at is None or started_first.cancelled_at > 420.0
    assert started_last.chunk in forgotten
    assert started_first.chunk not in forgotten


def test_job_that_the_test_on_modal_plays_has_a_container_of_the_first_card_join_for_a_chunk_called_ahead(
    tmp_path: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    """The job of the test on Modal in which the first card comes late, with stand-in containers.

    One container of the first card takes a long chunk and is busy. The short
    chunks go on to the second card, their calls for the first are ended when
    one frame is left, and two chunks are called ahead. With the second such
    call a second container of the first card comes: no other call waits for
    that card, so it takes a chunk that waits ahead.
    """
    one_thread = {FAST: 2.75, SLOW: 2.75}
    spec = replace(TEN_WORKERS, frame_end=120, chunk_size=4, max_workers=3)
    long, short = Chunk(1, 40), [Chunk(start, start + 3) for start in range(41, 120, 4)]

    modal = rendered(
        tmp_path,
        one_thread,
        [5.0],
        spec=spec,
        chunks=[long, *short],
        one_more_at_its_call=5,
    )

    lines = lines_of(capsys.readouterr().out)
    ahead = [line.partition(":")[0] for line in lines if AHEAD in line]
    joined = [line for line in lines if "render, and the job may have 3" in line]
    ended = [line for line in lines if "that started last is ended" in line]
    assert len(joined) == len(ended) == 1
    came_for, _, how_many = joined[0].partition(": ")
    assert came_for in ahead[:2]
    assert how_many == (
        "a worker with the GPU RTX-PRO-6000 has started on the chunk, so 4 render, "
        "and the job may have 3"
    )
    assert ended[0].endswith(
        ": the worker with the GPU L40S that started last is ended, and its chunk "
        "waits again"
    )
    assert lines.index(ended[0]) == lines.index(joined[0]) + 1
    of_the_long = next(call for call in modal.calls if call.chunk == long)
    came_late = next(
        call for call in modal.calls if call.chunk.start == int(came_for.split()[1])
    )
    assert (of_the_long.card, of_the_long.taken_at) == (FAST, 5.0)
    assert of_the_long.taken_by != came_late.taken_by
    assert came_late.taken_at < 5.0 + 10 + 40 * 2.75
    assert modal.came(FAST) == 2
    assert modal.longest_over <= 2 * modal.step


ONE_THREAD = {FAST: 2.75, SLOW: 2.75}
ENDED_FOR_A_CARD = "that started last is ended, and its chunk waits again"


def job_whose_late_container_is_taken_away(
    tmp_path: Any, **settings: Any
) -> ContainersWithCards:
    """The job of the test on Modal, and Modal ends the first card's late container 5 seconds into its chunk.

    One chunk of 80 frames, three of four and four of 30. The late container
    has taken a chunk called ahead, and a worker of the second card was ended
    for it. Ten seconds after it is gone another container of the first card
    comes and takes the next chunk called ahead, while the other worker of
    the second card is on its 30 frames. The chunk of the one that is gone is
    run again when a container of its card is free.
    """
    frames = [80, 4, 4, 4, 30, 30, 30, 30]
    spec = replace(TEN_WORKERS, frame_end=sum(frames), chunk_size=4, max_workers=3)
    chunks = [
        Chunk(sum(frames[:place]) + 1, sum(frames[: place + 1]))
        for place in range(len(frames))
    ]
    return rendered(
        tmp_path,
        ONE_THREAD,
        [5.0],
        spec=spec,
        chunks=chunks,
        one_more_at_its_call=5,
        takes_the_late_one_away_after=5.0,
        **settings,
    )


@pytest.mark.parametrize("of_other_calls_too", [False, True])
def test_no_worker_is_ended_for_a_container_that_takes_the_place_of_one_modal_took_away(
    tmp_path: Any, capsys: pytest.CaptureFixture[str], of_other_calls_too: bool
) -> None:
    """Modal says no container runs the call of the one it took away, so three render and not four.

    What it says of a call the job process did not ask about changes nothing.
    """
    modal = job_whose_late_container_is_taken_away(
        tmp_path,
        modal_says_what_runs=True,
        says_of_calls_nobody_asked_about=of_other_calls_too,
    )

    lines = lines_of(capsys.readouterr().out)
    [taken_away], [at] = modal.taken_away, modal.taken_away_at
    in_its_place = min(
        (
            call
            for call in modal.calls
            if call.card == FAST
            and call is not taken_away
            and (call.taken_at or 0.0) > at
        ),
        key=lambda call: call.taken_at,
    )
    assert in_its_place.taken_at == at + modal.comes_after_that
    assert taken_away.taken_at > in_its_place.taken_at
    assert len([line for line in lines if ENDED_FOR_A_CARD in line]) == 1
    assert len([line for line in lines if "so 4 render" in line]) == 1
    frames = f"frames {taken_away.chunk.start} to {taken_away.chunk.end}"
    assert [line for line in lines if "no container runs" in line] == [
        f"{frames}: Modal says no container runs the call of the chunk now, so the "
        "chunk is not counted among the workers the job has, and no worker is ended "
        "for it"
    ]
    assert taken_away.done and taken_away.again
    assert modal.most_at_work == 4
    assert modal.longest_over <= 2 * modal.step
    assert {function for function, _, _ in modal.asked_what_runs} == {f"fu-{FAST}"}
    assert {listed for _, listed, _ in modal.asked_what_runs} == {20}
    of_the_first_card = {call.object_id for call in modal.calls if call.card == FAST}
    assert all(calls <= of_the_first_card for _, _, calls in modal.asked_what_runs)


def test_modal_is_asked_what_runs_every_two_seconds_while_the_starts_say_one_worker_too_many(
    tmp_path: Any,
) -> None:
    """From the container that came in the place of the one taken away, until that one's call runs again."""
    modal = job_whose_late_container_is_taken_away(tmp_path, modal_says_what_runs=True)

    [taken_away], asked_at = modal.taken_away, modal.asked_what_runs_at
    over_by_the_starts = [
        at
        for at in asked_at
        if at < taken_away.taken_at and taken_away in modal.taken_away
    ]
    gaps = [later - sooner for sooner, later in pairwise(over_by_the_starts)]
    assert modal_containers.GONE_LOOK_SECONDS == 2
    assert len(over_by_the_starts) > 10
    assert set(gaps[1:]) == {2.0}


def test_job_process_hands_on_what_says_which_calls_no_container_runs(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    given: list[dict[str, Any]] = []

    def seen(*arguments: Any, **settings: Any) -> list[object]:
        given.append(settings)
        raise JobFailedError("seen")

    monkeypatch.setattr(modal_app, "render_on_workers", seen)
    storage = LocalFolderStorage(tmp_path / "storage")
    storage.put(f"jobs/{JOB_ID}/job.json", TEN_WORKERS.to_json().encode())
    storage.put(f"jobs/{JOB_ID}/open", b"")

    run_job_on_workers(storage, JOB_ID, BOTH, no_container_runs=modal_does_not_answer)

    assert [settings["no_container_runs"] for settings in given] == [
        modal_does_not_answer
    ]


def modal_does_not_answer(function_id: str, listed: int, calls: Any) -> set[str]:
    raise ConnectionError("Modal did not answer")


def a_client_without_the_request(function_id: str, listed: int, calls: Any) -> set[str]:
    raise AttributeError("'ModalClientStub' object has no attribute 'TaskGetInfo'")


def an_answer_that_is_no_list_of_calls(
    function_id: str, listed: int, calls: Any
) -> Any:
    return 7


@pytest.mark.parametrize(
    ("no_container_runs", "said"),
    [
        (None, []),
        (
            modal_does_not_answer,
            ["ConnectionError('Modal did not answer')"],
        ),
        (
            a_client_without_the_request,
            [
                "AttributeError(\"'ModalClientStub' object has no attribute "
                "'TaskGetInfo'\")"
            ],
        ),
        (
            an_answer_that_is_no_list_of_calls,
            ["TypeError(\"'int' object is not iterable\")"],
        ),
    ],
    ids=[
        "Modal is not asked",
        "Modal does not answer",
        "a client of Modal without the request",
        "an answer that is no list of calls",
    ],
)
def test_job_counts_its_workers_by_their_starts_as_before_and_goes_on_when_modal_does_not_say_what_runs(
    tmp_path: Any,
    capsys: pytest.CaptureFixture[str],
    no_container_runs: Any,
    said: list[str],
) -> None:
    """A second worker is ended, as it was before Modal was asked, and the job renders every frame."""
    modal = job_whose_late_container_is_taken_away(
        tmp_path, no_container_runs=no_container_runs
    )

    lines = lines_of(capsys.readouterr().out)
    assert len([line for line in lines if ENDED_FOR_A_CARD in line]) == 2
    assert len([line for line in lines if "so 4 render" in line]) == 2
    assert [
        line.partition("alone: ")[2] for line in lines if "could not ask" in line
    ] == said
    assert [line for line in lines if "no container runs" in line] == []
    assert modal.taken_away[0].done
