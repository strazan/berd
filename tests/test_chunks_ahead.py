from dataclasses import dataclass, field, replace
from typing import Any

import pytest

from berd.backends import chunk_calls, chunk_start, modal_app, modal_containers
from berd.backends.modal_app import render_on_workers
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

    def get(self, timeout: float) -> object:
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
    """

    clock: Clock
    frame_seconds: dict[str, float]
    first_card_comes: list[float]
    step: float = 0.5
    calls: list[Call] = field(default_factory=list)
    containers: list[Container] = field(default_factory=list)
    gone: list[Container] = field(default_factory=list)
    stored: dict[int, str] = field(default_factory=dict)
    marks: dict[Chunk, Call] = field(default_factory=dict)
    lost: float = 0.0
    most_at_work: int = 0
    over_since: dict[int, float] = field(default_factory=dict)
    seconds_over: dict[int, float] = field(default_factory=dict)
    asks: int = 0
    stopped: list[str] = field(default_factory=list)
    taken_from_a_worker: list[Call] = field(default_factory=list)

    def with_options(self, **options: Any) -> Function:
        return Function(self, options["gpu"])

    def calls_a_chunk(self, chunk: Chunk, card: str) -> Call:
        call = Call(self, f"fc-{len(self.calls) + 1}", chunk, card, self.clock.now)
        self.calls.append(call)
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
        return next((call for call in self.calls if call.card == card and call.waits), None)

    def takes(self, container: Container, call: Call) -> None:
        now = self.clock.now
        call.taken_at, call.taken_by = now, container.id
        container.call = call
        container.frame_began = now + BEFORE_THE_FIRST_FRAME[container.card]
        container.next_frame = container.frame_began + self.frame_seconds[container.card]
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
                else:
                    container.frame_began = container.next_frame
                    container.next_frame += self.frame_seconds[container.card]
        for container in list(self.containers):
            if container.call or now - container.free_since < HAND_OVER:
                continue
            waits = self.waits_longest(container.card)
            if waits:
                self.takes(container, waits)
            else:
                self.containers.remove(container)
                self.gone.append(container)
        cards = list(self.frame_seconds)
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
        at_work = len(self.at_work())
        self.most_at_work = max(self.most_at_work, at_work)
        for more in range(1, 4):
            if at_work >= TEN_WORKERS.max_workers + more:
                self.over_since.setdefault(more, now)
            elif more in self.over_since:
                since = self.over_since.pop(more)
                self.seconds_over[more] = max(self.seconds_over.get(more, 0.0), now - since)

    def listed(self, function_id: str, calls: int) -> dict[str, set[str]]:
        return {
            call.object_id: {call.taken_by}
            for call in self.calls
            if f"fu-{call.card}" == function_id and call.taken_by
        }

    def started(self) -> dict[Chunk, float]:
        return {
            chunk: self.clock.now - call.taken_at for chunk, call in self.marks.items()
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
    **settings: Any,
) -> ContainersWithCards:
    modal = ContainersWithCards(Clock(), dict(scene), sorted(first_card_comes))
    results = render_on_workers(
        LocalFolderStorage(tmp_path / "storage"),
        JOB_ID,
        gpu,
        spec,
        spec.chunks(),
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
    assert results == [[*chunk.frames] for chunk in spec.chunks()]
    assert sorted(modal.stored) == [*spec.frames]
    return modal


def test_tmp_cases(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> None:
    for name, scene, comes in [
        ("owners, ten after 40 s", OWNERS_SCENE, [40.0] * 10),
        ("owners, three after two minutes", OWNERS_SCENE, [120.0] * 3),
        ("owners, three after 13 minutes", OWNERS_SCENE, [780.0] * 3),
        ("owners, ten after 13 minutes", OWNERS_SCENE, [780.0] * 10),
        ("owners, never", OWNERS_SCENE, []),
        ("lighter, three after two minutes", LIGHTER_SCENE, [120.0] * 3),
        ("lighter, ten after 3 minutes", LIGHTER_SCENE, [180.0] * 10),
    ]:
        modal = rendered(tmp_path / name.replace(" ", "-").replace(",", ""), scene, comes)
        capsys.readouterr()
        with capsys.disabled():
            print(
                f"\n{name:34} last frame {modal.clock.now:6.0f} s | first card "
                f"{modal.frames_of(FAST):3} frames, second {modal.frames_of(SLOW):3} | "
                f"taken from a worker {len(modal.taken_from_a_worker):2} | work lost "
                f"{modal.lost:5.0f} s | containers: first {modal.came(FAST):2}, second "
                f"{modal.came(SLOW):2} | most at work {modal.most_at_work}, over "
                f"{modal.seconds_over}"
            )
    assert replace(TEN_WORKERS, max_workers=10).max_workers == 10
