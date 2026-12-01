import re
from collections.abc import Callable, Collection, Mapping
from dataclasses import replace
from functools import partial
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest

from berd.backends import (
    chunk_calls,
    chunk_start,
    modal_app,
    modal_containers,
    second_try,
)
from berd.backends.chunk_start import (
    call_named,
    container_of,
    forget_marks,
    mark_started,
    started_chunks,
)
from berd.backends.container_cap import CAPPED, NOT_CAPPED
from berd.backends.cost_limit import LEFT_ALONE_SECONDS, STOPPED_SECONDS
from berd.backends.job_estimate import (
    SECONDS_WITH_ALL_WORKERS,
    SHARE_WITH_ALL_WORKERS,
    estimate_from,
    first_frame_times,
    frames_to_tell,
    has_a_frame,
    keep_frame_times,
    share_with_all_workers,
    start_of_a_later_chunk,
)
from berd.backends.job_process import LINK_FOUND, JobFailedError
from berd.backends.modal_app import (
    FRAMES_NOT_LOOKED_FOR,
    GOES_ON_ALONE,
    JOB_SECOND,
    MARKS_NOT_REMOVED,
    STARTS_NOT_READ,
    TAKEN_MEANWHILE,
    render_on_workers,
    worker_second,
)
from berd.backends.modal_backend import DEFAULT_MAX_COST, DEFAULT_MAX_WORKERS
from berd.backends.modal_containers import ASK_AGAIN_SECONDS
from berd.backends.modal_regions import LIST_CATCHES_UP_SECONDS, SECOND_TRY_SECONDS
from berd.core.job import (
    DEFAULT_CHUNK_SIZE,
    Chunk,
    Estimate,
    JobSpec,
    frame_key,
    video_seconds,
)
from berd.core.local_storage import LocalFolderStorage
from berd.core.storage import LinkInTheWayError

GPU = "RTX-PRO-6000"
JOB_ID = "5c07d2e9a1b4"
CONTAINER_STARTS = 5.0
BLENDER_STARTS = 12.0
NEVER = float("inf")
SECONDS_AT_MOST = 20_000
AT_THE_DEFAULTS = JobSpec(
    snapshot_id="launch-20261127",
    blender_version="5.2.5",
    frame_start=1,
    frame_end=124,
    frame_rate=24,
    chunk_size=DEFAULT_CHUNK_SIZE,
    max_workers=DEFAULT_MAX_WORKERS,
    max_cost=DEFAULT_MAX_COST,
    gpu=GPU,
)
FIRST, SECOND, THIRD, FOURTH = (Chunk(start, start + 7) for start in (1, 9, 17, 25))


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class Call:
    def __init__(
        self, workers: "PacedWorkers", chunk: Chunk, tells: bool, in_regions: bool
    ) -> None:
        self.workers = workers
        self.chunk = chunk
        self.tells = tells
        self.in_regions = in_regions
        self.object_id = f"fc-{len(workers.calls)}"
        self.container = f"container {len(workers.calls)}"
        self.called = workers.clock.now
        self.started = self.called + workers.container_starts.get(
            len(workers.calls), CONTAINER_STARTS
        )
        self.marked_when_called = container_of(workers.storage, JOB_ID, chunk)
        self.to_render = [
            frame for frame in chunk.frames if frame not in workers.stored
        ]
        self.rendered = 0
        self.marked = False
        self.stopped: float | None = None
        self.ended = False

    @property
    def runs(self) -> bool:
        return self.stopped is None and not self.ended

    def work(self) -> None:
        workers, now = self.workers, self.workers.clock.now
        if now < self.started:
            return
        if not self.marked:
            mark_started(
                workers.storage, JOB_ID, self.chunk, self.container, self.object_id
            )
            workers.marked_at[self.chunk] = now
            self.marked = True
        rendering = now - self.started - workers.before_the_first_frame
        due = min(len(self.to_render), int(rendering // workers.seconds_a_frame))
        for frame in self.to_render[self.rendered : max(0, due)]:
            workers.storage.put(frame_key(JOB_ID, frame), b"a frame")
            workers.stored[frame] = now
            self.rendered += 1
            if self.tells and self.rendered == frames_to_tell(self.chunk):
                first = workers.before_the_first_frame + workers.seconds_a_frame
                keep_frame_times(
                    workers.storage,
                    JOB_ID,
                    self.chunk,
                    [first + n * workers.seconds_a_frame for n in range(self.rendered)],
                )

    def get(self, timeout: float) -> object:
        running = self.workers.running
        if self is running[0]:
            self.workers.clock.now += 1.0
            assert self.workers.clock.now < SECONDS_AT_MOST, "The job does not end"
            for call in running:
                call.work()
        if self.workers.clock.now < self.started or self.rendered < len(self.to_render):
            raise TimeoutError
        self.ended = True
        return list(self.chunk.frames)

    def cancel(self) -> None:
        if self.runs:
            self.stopped = self.workers.clock.now
            self.calls_at_the_stop = len(self.workers.calls)


class PacedWorkers:
    """Workers that render on a clock: a container starts, Blender starts, then frames come."""

    object_id = "fu-workers"

    def __init__(
        self,
        storage: LocalFolderStorage,
        clock: Clock,
        seconds_a_frame: float,
        before_the_first_frame: float = BLENDER_STARTS,
        container_starts: Mapping[int, float] = MappingProxyType({}),
        list_is_behind: float = 0.0,
    ) -> None:
        self.container_starts = container_starts
        self.list_is_behind = list_is_behind
        self.storage = storage
        self.clock = clock
        self.seconds_a_frame = seconds_a_frame
        self.before_the_first_frame = before_the_first_frame
        self.calls: list[Call] = []
        self.stored: dict[int, float] = {}
        self.most_at_once_since: dict[float, int] = {}
        self.marked_at: dict[Chunk, float] = {}

    @property
    def running(self) -> list[Call]:
        return [call for call in self.calls if call.runs]

    @property
    def stopped(self) -> list[Call]:
        return [call for call in self.calls if call.stopped is not None]

    def with_options(self, **options: Any) -> "InRegionsOrNot":
        return InRegionsOrNot(self, bool(options.get("region")))

    def spawn(self, *arguments: Any, **settings: Any) -> Call:
        return InRegionsOrNot(self, in_regions=False).spawn(*arguments, **settings)

    def listed(self, function: str, calls: int) -> dict[str, set[str]]:
        return {
            call.object_id: {call.container}
            for call in self.calls
            if self.clock.now >= call.started + self.list_is_behind
        }

    def started(self) -> dict[Chunk, float]:
        """The chunks with a start mark, and how long ago each was marked by this clock.

        Which chunks have a mark is read from the storage as the job process
        reads it. The seconds are this clock's: those the product tells are by
        the time of day, of which a job on a pretended clock has none.
        """
        return {
            chunk: self.clock.now - self.marked_at[chunk]
            for chunk in started_chunks(self.storage, JOB_ID)
        }


class InRegionsOrNot:
    def __init__(self, workers: PacedWorkers, in_regions: bool) -> None:
        self.workers = workers
        self.in_regions = in_regions
        self.object_id = "fu-in-regions" if in_regions else "fu-anywhere"

    def spawn(
        self, *arguments: Any, frame_times: bool = False, **settings: Any
    ) -> Call:
        chunk = Chunk(arguments[2], arguments[3])
        call = Call(self.workers, chunk, frame_times, self.in_regions)
        self.workers.calls.append(call)
        return call


@pytest.fixture(autouse=True)
def looks_every_round(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chunk_calls, "POLL_SECONDS", 0)
    monkeypatch.setattr(chunk_start, "LOOK_SECONDS", 0)
    monkeypatch.setattr(modal_containers, "LOOK_SECONDS", 0)
    monkeypatch.setattr(second_try, "LOOK_SECONDS", 0)
    monkeypatch.setattr(modal_app, "FRAME_TIMES_LOOK_SECONDS", 0)


@pytest.fixture
def storage(tmp_path: Path) -> LocalFolderStorage:
    return LocalFolderStorage(tmp_path / "storage")


@pytest.fixture
def clock() -> Clock:
    return Clock()


def render(
    storage: LocalFolderStorage,
    workers: PacedWorkers,
    spec: JobSpec = AT_THE_DEFAULTS,
    **settings: Any,
) -> list[Estimate]:
    estimates: list[Estimate] = []
    settings = {
        "started": workers.started,
        "forget": partial(forget_marks, storage, JOB_ID),
        "with_a_frame": partial(has_a_frame, storage, JOB_ID),
        "stop_worker": lambda container: None,
        "containers_listed": workers.listed,
        **settings,
    }
    try:
        render_on_workers(
            storage,
            JOB_ID,
            spec.gpu,
            spec,
            spec.chunks(),
            tasks={spec.blender_version: workers},
            clock=workers.clock,
            frame_times=partial(first_frame_times, storage, JOB_ID),
            keep=estimates.append,
            container=partial(container_of, storage, JOB_ID),
            named=partial(call_named, storage, JOB_ID),
            later_start=partial(start_of_a_later_chunk, storage, JOB_ID),
            **settings,
        )
    finally:
        workers.estimates = estimates
    return estimates


def test_heavy_job_at_the_defaults_goes_on_with_one_worker_and_is_stopped_at_its_estimate(
    storage: LocalFolderStorage, clock: Clock, capsys: pytest.CaptureFixture[str]
) -> None:
    workers = PacedWorkers(storage, clock, seconds_a_frame=200.0)
    four_workers_spend_the_limit_after = DEFAULT_MAX_COST / (4 * worker_second(GPU))
    three_frames_after = CONTAINER_STARTS + BLENDER_STARTS + 3 * 200.0
    assert four_workers_spend_the_limit_after < 275 < three_frames_after

    with pytest.raises(JobFailedError) as failed:
        render(storage, workers)

    assert re.match(
        r"The first 3 frames took 200 seconds each on workers with the GPU "
        r"RTX-PRO-6000\. At that rate the whole job costs about \$23\.\d\d, which "
        r"is above its cost limit of \$1\.00, so the job was stopped\.",
        str(failed.value),
    )
    assert [call.chunk for call in workers.calls] == [FIRST, SECOND, THIRD, FOURTH]
    taken_back = [call for call in workers.calls if call.chunk != FIRST]
    a_minute_after_the_worker_started = CONTAINER_STARTS + SECONDS_WITH_ALL_WORKERS
    assert [call.stopped for call in taken_back] == [
        pytest.approx(a_minute_after_the_worker_started, abs=2)
    ] * 3
    assert workers.calls[0].stopped == pytest.approx(three_frames_after, abs=3)
    assert sorted(workers.stored) == [1, 2, 3]
    assert f"frames 1 to 8: a quarter {GOES_ON_ALONE}" in capsys.readouterr().out


def test_worker_that_started_first_is_the_one_that_goes_on(
    storage: LocalFolderStorage, clock: Clock, capsys: pytest.CaptureFixture[str]
) -> None:
    workers = PacedWorkers(
        storage, clock, seconds_a_frame=200.0, container_starts={0: 20.0, 1: 10.0}
    )

    with pytest.raises(JobFailedError, match="The first 3 frames took 200 seconds"):
        render(storage, workers)

    first, second, third, fourth = workers.calls
    a_minute_after_the_first_start = CONTAINER_STARTS + SECONDS_WITH_ALL_WORKERS
    assert [call.stopped for call in (first, second, fourth)] == [
        pytest.approx(a_minute_after_the_first_start, abs=2)
    ] * 3
    assert third.stopped > 600
    assert sorted(workers.stored) == [17, 18, 19]
    assert f"frames 17 to 24: a quarter {GOES_ON_ALONE}" in capsys.readouterr().out


def test_estimate_of_a_job_that_went_on_with_one_worker_counts_what_the_others_still_render(
    storage: LocalFolderStorage, clock: Clock
) -> None:
    workers = PacedWorkers(storage, clock, seconds_a_frame=200.0)

    with pytest.raises(JobFailedError):
        render(storage, workers)

    price = worker_second(GPU)
    three_frames_after = CONTAINER_STARTS + BLENDER_STARTS + 3 * 200.0
    spent = (
        (3 * SECONDS_WITH_ALL_WORKERS + BLENDER_STARTS + 3 * 200.0) * price
        + 4 * STOPPED_SECONDS * price
        + three_frames_after * JOB_SECOND
    )
    three_start_again = 3 * (STOPPED_SECONDS + BLENDER_STARTS) * price
    rendering = (124 - 3) * 200.0
    left = (rendering + 3 * BLENDER_STARTS) / 4 + video_seconds(124)
    [estimate] = workers.estimates
    assert estimate.cost == pytest.approx(
        spent + three_start_again + rendering * price + left * JOB_SECOND, abs=0.02
    )
    with_all_four_at_three_frames = (124 - 4 * 3) * 200.0 * price
    assert estimate.cost > with_all_four_at_three_frames + 9 * 200.0 * price


@pytest.mark.parametrize("seconds_a_frame", [0.6, 2.7, 30.0])
def test_job_that_has_a_frame_by_a_quarter_of_its_limit_renders_as_if_nobody_looked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seconds_a_frame: float
) -> None:
    four_chunks = replace(AT_THE_DEFAULTS, frame_end=32)
    looked = PacedWorkers(LocalFolderStorage(tmp_path / "a"), Clock(), seconds_a_frame)
    [estimate] = render(looked.storage, looked, four_chunks)
    monkeypatch.setattr(modal_app, "SHARE_WITH_ALL_WORKERS", 2.0)
    never = PacedWorkers(LocalFolderStorage(tmp_path / "b"), Clock(), seconds_a_frame)
    [as_before] = render(never.storage, never, four_chunks)

    assert estimate == as_before
    assert estimate.cost < DEFAULT_MAX_COST
    assert looked.clock.now == never.clock.now
    assert [call.chunk for call in looked.calls] == [FIRST, SECOND, THIRD, FOURTH]
    assert looked.stopped == []
    assert sorted(looked.stored) == list(range(1, 33))


def test_job_process_looks_for_a_frame_once(
    storage: LocalFolderStorage, clock: Clock
) -> None:
    workers = PacedWorkers(storage, clock, seconds_a_frame=30.0)
    looks: list[tuple[float, list[Chunk]]] = []

    def with_a_frame(chunks: Collection[Chunk]) -> bool:
        looks.append((clock.now, list(chunks)))
        return has_a_frame(storage, JOB_ID, chunks)

    render(
        storage,
        workers,
        replace(AT_THE_DEFAULTS, frame_end=32),
        with_a_frame=with_a_frame,
    )

    a_minute_after_the_workers_started = CONTAINER_STARTS + SECONDS_WITH_ALL_WORKERS
    assert looks == [
        (
            pytest.approx(a_minute_after_the_workers_started, abs=2),
            [FIRST, SECOND, THIRD, FOURTH],
        )
    ]
    assert clock.now > 3 * a_minute_after_the_workers_started


def test_job_whose_estimate_fits_hands_its_chunks_out_again_before_those_that_never_went(
    storage: LocalFolderStorage, clock: Clock
) -> None:
    workers = PacedWorkers(
        storage, clock, seconds_a_frame=2.0, before_the_first_frame=100.0
    )
    five_chunks = replace(AT_THE_DEFAULTS, frame_end=40)

    estimates = render(storage, workers, five_chunks)

    assert estimates[0].cost < DEFAULT_MAX_COST
    fifth = Chunk(33, 40)
    assert [call.chunk for call in workers.calls] == [
        FIRST,
        SECOND,
        THIRD,
        FOURTH,
        SECOND,
        THIRD,
        FOURTH,
        fifth,
    ]
    assert [call.chunk for call in workers.stopped] == [SECOND, THIRD, FOURTH]
    three_frames_after = CONTAINER_STARTS + 100.0 + 3 * 2.0
    again = workers.calls[4:7]
    assert [call.called for call in again] == [
        pytest.approx(three_frames_after, abs=3)
    ] * 3
    assert [call.marked_when_called for call in again] == [None, None, None]
    assert sorted(workers.stored) == list(range(1, 41))


def test_workers_keep_all_their_containers_while_a_job_goes_on_with_one_worker(
    storage: LocalFolderStorage,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(modal_app, "volume_to_hand_on", lambda storage: "the Volume")
    workers = PacedWorkers(
        storage, clock, seconds_a_frame=2.0, before_the_first_frame=100.0
    )
    four_chunks = replace(AT_THE_DEFAULTS, frame_end=32)
    caps: list[tuple[float, int]] = []

    render(
        storage,
        workers,
        four_chunks,
        set_cap=lambda function, containers: caps.append((clock.now, containers)),
    )

    taken_back_at = CONTAINER_STARTS + SECONDS_WITH_ALL_WORKERS
    went_out_again = workers.calls[4].called
    assert went_out_again > taken_back_at + 30
    assert [containers for _, containers in caps] == [3, 1]
    assert caps[0][0] > went_out_again
    told = [
        line
        for line in capsys.readouterr().out.splitlines()
        if line.endswith((CAPPED, NOT_CAPPED))
    ]
    assert [line.split(f"{JOB_ID}: ")[1] for line in told] == [
        CAPPED,
        NOT_CAPPED,
        CAPPED,
    ]


def test_job_that_goes_on_with_one_worker_has_one_chunk_out_until_its_estimate(
    storage: LocalFolderStorage, clock: Clock
) -> None:
    workers = PacedWorkers(
        storage, clock, seconds_a_frame=2.0, before_the_first_frame=100.0
    )
    out: list[tuple[float, int]] = []

    render(
        storage,
        workers,
        replace(AT_THE_DEFAULTS, frame_end=40),
        look_for_the_end=lambda: out.append((clock.now, len(workers.running))),
    )

    alone_from = CONTAINER_STARTS + SECONDS_WITH_ALL_WORKERS + 2
    estimate_after = CONTAINER_STARTS + 100.0 + 3 * 2.0
    assert {running for now, running in out if alone_from < now < estimate_after} == {1}
    assert {running for now, running in out if now < alone_from - 4} == {4}
    assert max(running for now, running in out if now > estimate_after + 3) == 4


def test_chunk_that_is_handed_out_again_and_gets_no_worker_fails_the_job_once_nothing_renders(
    storage: LocalFolderStorage, clock: Clock
) -> None:
    workers = PacedWorkers(
        storage,
        clock,
        seconds_a_frame=2.0,
        before_the_first_frame=100.0,
        container_starts={4: NEVER},
    )

    with pytest.raises(JobFailedError) as failed:
        render(
            storage, workers, replace(AT_THE_DEFAULTS, frame_end=40), start_minutes=1
        )

    assert str(failed.value).startswith(
        "The worker for frames 9 to 16 never started: no worker took the chunk, "
        "and for 1 minutes no worker of the job rendered, so the job was stopped."
    )
    again = workers.calls[4]
    assert again.chunk == SECOND
    assert sorted(workers.stored) == [*range(1, 9), *range(17, 41)]
    the_last_frame_of_the_others = max(workers.stored.values())
    assert the_last_frame_of_the_others > again.called + 100
    assert clock.now == pytest.approx(the_last_frame_of_the_others + 60, abs=4)


def test_no_container_is_stopped_as_free_while_a_chunk_waits_to_be_handed_out(
    storage: LocalFolderStorage, clock: Clock
) -> None:
    workers = PacedWorkers(
        storage, clock, seconds_a_frame=2.0, before_the_first_frame=100.0
    )
    calls_made_at_a_stop: list[tuple[str, int]] = []
    six_chunks = replace(AT_THE_DEFAULTS, frame_end=48)

    render(
        storage,
        workers,
        six_chunks,
        stop_worker=lambda container: calls_made_at_a_stop.append(
            (container, len(workers.calls))
        ),
    )

    the_six_and_three_again = 9
    assert len(workers.calls) == the_six_and_three_again
    of_the_calls_taken_back = [f"container {call}" for call in (1, 2, 3)]
    assert sorted(calls_made_at_a_stop[:3]) == [
        (container, 4) for container in of_the_calls_taken_back
    ]
    assert {made for container, made in calls_made_at_a_stop[3:]} == {
        the_six_and_three_again
    }
    assert sorted(container for container, made in calls_made_at_a_stop[3:]) == [
        f"container {call}" for call in (0, 4, 5, 6, 7, 8)
    ]


def stops_of(workers: PacedWorkers) -> tuple[list, Callable[[str], None]]:
    stops: list[tuple[str, float, bool]] = []

    def stop(container: str) -> None:
        call = workers.calls[int(container.removeprefix("container "))]
        stops.append((container, workers.clock.now, call.runs))

    return stops, stop


def test_containers_of_the_calls_that_were_taken_back_are_stopped_after_their_cancel(
    storage: LocalFolderStorage, clock: Clock, capsys: pytest.CaptureFixture[str]
) -> None:
    workers = PacedWorkers(storage, clock, seconds_a_frame=200.0)
    stops, stop = stops_of(workers)

    with pytest.raises(JobFailedError, match="The first 3 frames took 200 seconds"):
        render(storage, workers, stop_worker=stop)

    went_on_alone_after = CONTAINER_STARTS + SECONDS_WITH_ALL_WORKERS
    call_still_ran = False
    assert sorted(stops[:3]) == [
        (f"container {call}", pytest.approx(went_on_alone_after, abs=2), call_still_ran)
        for call in (1, 2, 3)
    ]
    [(kept, at_the_estimate, _)] = stops[3:]
    assert kept == "container 0"
    assert at_the_estimate > 600
    written = capsys.readouterr().out
    for call in (1, 2, 3):
        stopped = f"the worker container container {call} has no chunk left and is"
        assert written.index(GOES_ON_ALONE) < written.index(stopped)


def cost_of_the_heavy_job(storage: LocalFolderStorage, **settings: Any) -> float:
    workers = PacedWorkers(storage, Clock(), seconds_a_frame=200.0)
    with pytest.raises(JobFailedError, match="The first 3 frames took 200 seconds"):
        render(storage, workers, **settings)
    [estimate] = workers.estimates
    return estimate.cost


def test_container_modal_names_for_no_call_that_was_taken_back_is_counted_30_seconds(
    tmp_path: Path, clock: Clock
) -> None:
    all_named = cost_of_the_heavy_job(LocalFolderStorage(tmp_path / "a"))
    storage = LocalFolderStorage(tmp_path / "b")
    workers = PacedWorkers(storage, clock, seconds_a_frame=200.0)
    stops, stop = stops_of(workers)

    def all_but_the_fourth(function: str, calls: int) -> dict[str, set[str]]:
        listed = workers.listed(function, calls)
        listed.pop("fc-3", None)
        return listed

    with pytest.raises(JobFailedError, match="The first 3 frames took 200 seconds"):
        render(storage, workers, stop_worker=stop, containers_listed=all_but_the_fourth)

    assert sorted(container for container, *_ in stops[:2]) == [
        "container 1",
        "container 2",
    ]
    assert [container for container, *_ in stops[2:]] == ["container 0"]
    fifteen_seconds_more = (LEFT_ALONE_SECONDS - STOPPED_SECONDS) * worker_second(GPU)
    [estimate] = workers.estimates
    assert estimate.cost == pytest.approx(all_named + fifteen_seconds_more, abs=0.0002)


def test_container_modal_names_later_for_a_call_whose_worker_had_started_is_stopped_and_not_counted_again(
    tmp_path: Path, clock: Clock
) -> None:
    all_named = cost_of_the_heavy_job(LocalFolderStorage(tmp_path / "a"))
    storage = LocalFolderStorage(tmp_path / "b")
    workers = PacedWorkers(storage, clock, seconds_a_frame=200.0)
    stops, stop = stops_of(workers)
    asked: list[float] = []

    def the_fourth_only_when_asked_again(
        function: str, calls: int
    ) -> dict[str, set[str]]:
        listed = workers.listed(function, calls)
        asked.append(clock.now)
        if len(asked) == 1:
            listed.pop("fc-3", None)
        return listed

    with pytest.raises(JobFailedError, match="The first 3 frames took 200 seconds"):
        render(
            storage,
            workers,
            stop_worker=stop,
            containers_listed=the_fourth_only_when_asked_again,
        )

    assert asked[1] == pytest.approx(asked[0] + ASK_AGAIN_SECONDS, abs=2)
    assert [container for container, *_ in stops[2:]] == ["container 3", "container 0"]
    fifteen_seconds_more = (LEFT_ALONE_SECONDS - STOPPED_SECONDS) * worker_second(GPU)
    [estimate] = workers.estimates
    assert estimate.cost == pytest.approx(all_named + fifteen_seconds_more, abs=0.0002)


def test_chunk_that_was_taken_back_before_a_worker_had_it_is_one_that_starts_again(
    storage: LocalFolderStorage, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    told: list[dict[str, Any]] = []

    def estimate(*given: Any, **settings: Any) -> Estimate:
        told.append(settings)
        return estimate_from(*given, **settings)

    monkeypatch.setattr(modal_app, "estimate_from", estimate)
    workers = PacedWorkers(
        storage, clock, seconds_a_frame=200.0, container_starts={3: NEVER}
    )

    with pytest.raises(JobFailedError, match="The first 3 frames took 200 seconds"):
        render(storage, workers)

    assert [call.stopped is not None for call in workers.calls] == [True] * 4
    assert workers.calls[3].rendered == 0
    assert told[0]["to_start_again"] == 3
    the_one_that_was_kept = BLENDER_STARTS + 3 * 200.0
    assert told[0]["at_work"] == pytest.approx(the_one_that_was_kept, abs=4)


def test_cancelled_call_that_no_worker_had_adds_nothing_to_what_the_job_has_cost(
    tmp_path: Path,
) -> None:
    no_container_for_the_fourth = {3: NEVER}
    costs = []
    for folder, listed in (("a", False), ("b", True)):
        storage = LocalFolderStorage(tmp_path / folder)
        workers = PacedWorkers(
            storage,
            Clock(),
            seconds_a_frame=200.0,
            container_starts=no_container_for_the_fourth,
        )

        def with_a_container_named_for_it(
            function: str, calls: int, workers: PacedWorkers = workers
        ) -> dict[str, set[str]]:
            return {**workers.listed(function, calls), "fc-3": {"container 3"}}

        settings = (
            {"containers_listed": with_a_container_named_for_it} if listed else {}
        )
        with pytest.raises(JobFailedError, match="The first 3 frames took 200 seconds"):
            render(storage, workers, **settings)
        assert workers.calls[3].rendered == 0
        [estimate] = workers.estimates
        costs.append(estimate.cost)

    not_named, named = costs
    assert not_named == named


def test_job_that_got_two_of_ten_containers_reaches_its_estimate_on_one(
    storage: LocalFolderStorage, clock: Clock
) -> None:
    two_have_a_container = dict.fromkeys(range(2, 10), NEVER)
    workers = PacedWorkers(
        storage, clock, seconds_a_frame=200.0, container_starts=two_have_a_container
    )
    ten_asked = replace(AT_THE_DEFAULTS, max_workers=10, max_cost=0.75)
    eight_containers_that_never_were = (
        8 * (LEFT_ALONE_SECONDS - STOPPED_SECONDS) * worker_second(GPU)
    )
    assert eight_containers_that_never_were > 0.1

    with pytest.raises(JobFailedError, match="The first 3 frames took 200 seconds"):
        render(storage, workers, ten_asked)

    assert sorted(workers.stored) == [1, 2, 3]
    assert [call.rendered for call in workers.calls[2:]] == [0] * 8


def refuses(container: str) -> None:
    if container == "container 2":
        raise RuntimeError("Container not found")


def no_list(function: str, calls: int) -> dict[str, set[str]]:
    raise RuntimeError("Received :status = '401'")


@pytest.mark.parametrize(
    ("settings", "told"),
    [
        (
            {"stop_worker": refuses},
            "the worker container container 2 was not stopped: Container not found",
        ),
        (
            {"containers_listed": no_list},
            "Modal did not list the containers of the workers: Received :status",
        ),
    ],
    ids=["a stop is refused", "no list"],
)
def test_job_that_cannot_stop_a_container_it_took_a_chunk_from_counts_all_at_30_seconds(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    settings: dict[str, Any],
    told: str,
) -> None:
    all_stopped = cost_of_the_heavy_job(LocalFolderStorage(tmp_path / "a"))

    not_all = cost_of_the_heavy_job(LocalFolderStorage(tmp_path / "b"), **settings)

    assert told in capsys.readouterr().out
    four_containers = 4 * (LEFT_ALONE_SECONDS - STOPPED_SECONDS) * worker_second(GPU)
    three_to_come = 3 * (LEFT_ALONE_SECONDS - STOPPED_SECONDS) * worker_second(GPU)
    assert not_all == pytest.approx(
        all_stopped + four_containers + three_to_come, abs=0.0002
    )


def test_chunks_that_go_out_again_are_called_where_the_calls_before_them_ended(
    storage: LocalFolderStorage, clock: Clock
) -> None:
    workers = PacedWorkers(
        storage,
        clock,
        seconds_a_frame=2.0,
        before_the_first_frame=300.0,
        container_starts={3: NEVER},
    )
    without_a_gpu = replace(AT_THE_DEFAULTS, frame_end=32, gpu=None)

    render(storage, workers, without_a_gpu)

    assert [(call.chunk, call.in_regions) for call in workers.calls] == [
        (FIRST, True),
        (SECOND, True),
        (THIRD, True),
        (FOURTH, True),
        (FOURTH, False),
        (SECOND, True),
        (THIRD, True),
        (FOURTH, False),
    ]
    assert [call.chunk for call in workers.stopped] == [SECOND, THIRD, FOURTH, FOURTH]
    assert sorted(workers.stored) == list(range(1, 33))


A10 = "A10"
FIFTY_CARDS = replace(
    AT_THE_DEFAULTS, chunk_size=2, max_workers=50, max_cost=12.0, gpu=A10
)
KERNELS_AND_BLENDER = 110.0


@pytest.fixture
def fifty_workers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(modal_app, "MAX_WORKERS", 50)


@pytest.mark.parametrize(
    ("at_work", "share"),
    [(1, 0.25), (2, 0.25), (4, 0.25), (5, 5 / 17), (10, 10 / 22), (50, 50 / 62)],
)
def test_share_of_the_limit_before_the_look_is_a_quarter_and_more_for_more_than_four_workers(
    at_work: int, share: float
) -> None:
    assert share_with_all_workers(at_work) == pytest.approx(share)
    each_has_had = share / at_work
    assert (1 - share) / each_has_had >= 12 - 1e-9 or at_work < 4


def test_job_on_fifty_workers_that_fits_its_limit_keeps_them_all_to_their_first_frames(
    storage: LocalFolderStorage, clock: Clock, fifty_workers: None
) -> None:
    workers = PacedWorkers(
        storage,
        clock,
        seconds_a_frame=102.0,
        before_the_first_frame=KERNELS_AND_BLENDER,
    )
    price = worker_second(A10)
    a_quarter_is_spent_after = 0.25 * 12.0 / (50 * price)
    the_first_frames_come_after = CONTAINER_STARTS + KERNELS_AND_BLENDER + 102.0
    assert a_quarter_is_spent_after > SECONDS_WITH_ALL_WORKERS
    assert a_quarter_is_spent_after < the_first_frames_come_after

    estimates = render(storage, workers, FIFTY_CARDS)

    assert workers.stopped == []
    assert sorted(workers.stored) == list(range(1, 125))
    assert len(workers.calls) == 62
    assert estimates[-1].cost < 12.0


def rendered_on_cards(
    folder: Path, spec: JobSpec, before_the_first_frame: float = KERNELS_AND_BLENDER
) -> tuple[PacedWorkers, list[Estimate]]:
    storage = LocalFolderStorage(folder)
    workers = PacedWorkers(
        storage,
        Clock(),
        seconds_a_frame=102.0,
        before_the_first_frame=before_the_first_frame,
    )
    return workers, render(storage, workers, spec)


def test_job_of_124_frames_on_fifty_workers_renders_on_all_fifty_and_ends_a_frame_sooner(
    tmp_path: Path, fifty_workers: None
) -> None:
    on_fifty = replace(FIFTY_CARDS, chunk_size=None, max_cost=100.0)
    on_31 = replace(on_fifty, max_workers=31)

    fifty, estimates_of_fifty = rendered_on_cards(tmp_path / "fifty", on_fifty)
    thirty_one, estimates_of_31 = rendered_on_cards(tmp_path / "31", on_31)

    assert sorted(len(chunk.frames) for chunk in on_fifty.chunks()) == (
        [2] * 26 + [3] * 24
    )
    assert (len(fifty.calls), len(thirty_one.calls)) == (50, 31)
    assert sorted(fifty.stored) == sorted(thirty_one.stored) == list(range(1, 125))
    a_start = CONTAINER_STARTS + KERNELS_AND_BLENDER
    assert max(fifty.stored.values()) == pytest.approx(a_start + 3 * 102.0, abs=4)
    assert max(thirty_one.stored.values()) == pytest.approx(a_start + 4 * 102.0, abs=4)
    more_starts = 19 * a_start * worker_second(A10)
    assert estimates_of_fifty[-1].cost - estimates_of_31[-1].cost == pytest.approx(
        more_starts, rel=0.25
    )


AT_ITS_ESTIMATE = "At that rate the whole job costs about"
AT_ITS_LIMIT = "The job reached its cost limit"


@pytest.mark.parametrize(
    ("frames", "workers", "at_work", "stopped"),
    [
        (124, 50, 50, AT_ITS_ESTIMATE),
        (100, 50, 50, AT_ITS_LIMIT),
        (24, 12, 12, AT_ITS_ESTIMATE),
        (22, 10, 10, AT_ITS_ESTIMATE),
        (17, 10, 5, AT_ITS_ESTIMATE),
    ],
)
def test_job_split_to_its_workers_keeps_them_when_it_fits_its_limit_and_is_stopped_when_not(
    tmp_path: Path,
    fifty_workers: None,
    frames: int,
    workers: int,
    at_work: int,
    stopped: str,
) -> None:
    """Of a scene whose Blender starts in a tenth of the time of a frame.

    A job of fifty chunks of two frames that costs a tenth more than its limit
    has a frame at the look and no estimate before its chunks end, so it ends
    at its limit.
    """
    split = replace(FIFTY_CARDS, frame_end=frames, chunk_size=None, max_workers=workers)

    def rendered(limit: float, folder: str) -> tuple[PacedWorkers, list[Estimate]]:
        return rendered_on_cards(
            tmp_path / folder, replace(split, max_cost=limit), BLENDER_STARTS
        )

    _, at_any_limit = rendered(100.0, "any limit")
    costs = at_any_limit[-1].cost

    fits, _ = rendered(1.2 * costs, "a fifth above")
    with pytest.raises(JobFailedError, match=stopped):
        rendered(0.9 * costs, "a tenth below")

    assert len(split.chunks()) == at_work
    assert fits.stopped == []
    assert len(fits.calls) == at_work
    assert sorted(fits.stored) == list(range(1, frames + 1))


def test_estimated_seconds_of_a_job_of_one_round_are_when_its_longest_chunks_end(
    tmp_path: Path, fifty_workers: None
) -> None:
    on_fifty = replace(FIFTY_CARDS, chunk_size=None, max_cost=100.0)

    workers, estimates = rendered_on_cards(tmp_path / "fifty", on_fifty, 13.0)

    [estimate] = estimates
    sizes = sorted({len(chunk.frames) for chunk in on_fifty.chunks()})
    the_last_frame = max(workers.stored.values())
    assert (sizes, estimate.frames) == ([2, 3], 2)
    assert estimate.seconds == pytest.approx(the_last_frame + video_seconds(124), abs=2)
    assert the_last_frame == CONTAINER_STARTS + 13.0 + 3 * 102.0


def test_estimated_seconds_of_a_job_that_went_on_with_one_worker_are_for_all_that_start_again(
    storage: LocalFolderStorage, clock: Clock
) -> None:
    workers = PacedWorkers(storage, clock, seconds_a_frame=200.0)
    four_chunks = replace(AT_THE_DEFAULTS, frame_end=32)

    with pytest.raises(JobFailedError, match="The first 3 frames took 200 seconds"):
        render(storage, workers, four_chunks)

    [estimate] = workers.estimates
    kept, *_ = workers.calls
    three_frames = CONTAINER_STARTS + BLENDER_STARTS + 3 * 200.0
    a_chunk_that_starts_again = BLENDER_STARTS + 8 * 200.0
    on_all_four = three_frames + a_chunk_that_starts_again + video_seconds(32)
    on_the_one_it_has = three_frames + 5 * 200.0 + 3 * 8 * 200.0
    assert kept.rendered >= 3
    assert estimate.seconds == pytest.approx(on_all_four, abs=10)
    assert estimate.seconds < on_the_one_it_has / 2


def test_chunk_that_was_taken_back_and_never_had_a_worker_waits_in_the_estimated_seconds(
    storage: LocalFolderStorage, clock: Clock
) -> None:
    workers = PacedWorkers(
        storage, clock, seconds_a_frame=200.0, container_starts={3: NEVER}
    )
    four_chunks = replace(AT_THE_DEFAULTS, frame_end=32)

    with pytest.raises(JobFailedError, match="The first 3 frames took 200 seconds"):
        render(storage, workers, four_chunks)

    [estimate] = workers.estimates
    three_frames = CONTAINER_STARTS + BLENDER_STARTS + 3 * 200.0
    the_kept_chunk_ends = three_frames + 5 * 200.0
    the_one_that_waits = 8 * 200.0
    assert estimate.seconds == pytest.approx(
        the_kept_chunk_ends + the_one_that_waits + video_seconds(32), abs=10
    )


def test_job_of_31_workers_with_a_limit_a_fifth_above_what_it_costs_keeps_them_all(
    tmp_path: Path, fifty_workers: None
) -> None:
    in_whole_rounds = replace(FIFTY_CARDS, chunk_size=None, max_workers=31)

    def rendered(limit: float, folder: str) -> tuple[PacedWorkers, list[Estimate]]:
        return rendered_on_cards(
            tmp_path / folder, replace(in_whole_rounds, max_cost=limit)
        )

    _, at_any_limit = rendered(100.0, "any limit")
    costs = at_any_limit[-1].cost

    workers, _ = rendered(1.2 * costs, "a fifth above")

    assert len(in_whole_rounds.chunks()) == 31
    assert costs == pytest.approx(6.23, abs=0.05)
    assert workers.stopped == []
    assert len(workers.calls) == 31
    assert sorted(workers.stored) == list(range(1, 125))


def test_job_on_fifty_workers_too_heavy_for_its_limit_goes_on_with_one_and_is_stopped(
    storage: LocalFolderStorage,
    clock: Clock,
    fifty_workers: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    workers = PacedWorkers(
        storage,
        clock,
        seconds_a_frame=102.0,
        before_the_first_frame=KERNELS_AND_BLENDER,
    )
    three_dollars = replace(FIFTY_CARDS, max_cost=3.0)

    with pytest.raises(JobFailedError) as failed:
        render(storage, workers, three_dollars)

    assert re.match(
        r"The first 2 frames took 102 seconds each on workers with the GPU A10\. At "
        r"that rate the whole job costs about \$\d\.\d\d, which is above its cost "
        r"limit of \$3\.00, so the job was stopped\.",
        str(failed.value),
    )
    kept, *others = workers.calls[:50]
    price = worker_second(A10)
    share = 50 / 62
    held = 50 * STOPPED_SECONDS * price
    spent_after = (share * 3.0 - held) / (50 * price + JOB_SECOND) + CONTAINER_STARTS
    assert spent_after > SECONDS_WITH_ALL_WORKERS + 30
    assert [call.stopped for call in others] == [pytest.approx(spent_after, abs=4)] * 49
    assert (kept.stopped, kept.ended) == (None, True)
    assert sorted(workers.stored) == [1, 2]
    assert f"frames 1 to 2: 81% {GOES_ON_ALONE}" in capsys.readouterr().out


def test_share_before_the_look_counts_the_workers_that_have_a_container(
    storage: LocalFolderStorage,
    clock: Clock,
    fifty_workers: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    six_have_a_card = dict.fromkeys(range(6, 50), NEVER)
    workers = PacedWorkers(
        storage,
        clock,
        seconds_a_frame=102.0,
        before_the_first_frame=KERNELS_AND_BLENDER,
        container_starts=six_have_a_card,
    )
    half_a_dollar = replace(FIFTY_CARDS, max_cost=0.5)

    with pytest.raises(JobFailedError, match="The first 2 frames took 102 seconds"):
        render(storage, workers, half_a_dollar)

    six_of_eighteen = f"{6 / 18:.0%}"
    assert (
        f"frames 1 to 2: {six_of_eighteen} {GOES_ON_ALONE}" in capsys.readouterr().out
    )


def test_job_without_a_cost_limit_keeps_all_its_workers(
    storage: LocalFolderStorage, clock: Clock
) -> None:
    workers = PacedWorkers(storage, clock, seconds_a_frame=100.0)
    no_limit = replace(AT_THE_DEFAULTS, frame_end=32, max_cost=None)

    render(storage, workers, no_limit)

    assert workers.stopped == []
    assert len(workers.calls) == 4


def test_heavy_job_with_chunks_of_two_frames_goes_on_with_one_worker_to_its_estimate(
    storage: LocalFolderStorage, clock: Clock
) -> None:
    workers = PacedWorkers(storage, clock, seconds_a_frame=200.0)
    chunks_of_two = replace(AT_THE_DEFAULTS, chunk_size=2)

    with pytest.raises(JobFailedError) as failed:
        render(storage, workers, chunks_of_two)

    assert re.match(
        r"The first 2 frames took 200 seconds each on workers with the GPU "
        r"RTX-PRO-6000\. At that rate the whole job costs about \$2\d\.\d\d, which "
        r"is above its cost limit of \$1\.00, so the job was stopped\.",
        str(failed.value),
    )
    two_frames_after = CONTAINER_STARTS + BLENDER_STARTS + 2 * 200.0
    assert clock.now == pytest.approx(two_frames_after, abs=4)
    assert sorted(workers.stored) == [1, 2]
    the_four_and_the_one_that_went_out_as_the_kept_chunk_ended = 5
    assert (
        len(workers.calls) == the_four_and_the_one_that_went_out_as_the_kept_chunk_ended
    )


@pytest.mark.parametrize(
    "chunks",
    [{"chunk_size": 3}, {"frame_end": 10}, {"frame_end": 16, "chunk_size": None}],
    ids=["of-three-frames", "a-last-one-of-two-frames", "split-to-the-workers"],
)
def test_job_with_a_chunk_long_enough_for_an_estimate_goes_on_with_one_worker(
    storage: LocalFolderStorage, clock: Clock, chunks: dict[str, int | None]
) -> None:
    workers = PacedWorkers(storage, clock, seconds_a_frame=200.0)
    job = replace(AT_THE_DEFAULTS, **chunks)

    with pytest.raises(JobFailedError, match="The first 3 frames took 200 seconds"):
        render(storage, workers, job)


def test_job_of_two_workers_goes_on_with_one_when_a_quarter_of_its_limit_is_spent(
    storage: LocalFolderStorage, clock: Clock
) -> None:
    workers = PacedWorkers(storage, clock, seconds_a_frame=200.0)
    two_chunks = replace(AT_THE_DEFAULTS, frame_end=16)

    with pytest.raises(JobFailedError, match="The first 3 frames took 200 seconds"):
        render(storage, workers, two_chunks)

    price = worker_second(GPU)
    a_quarter_after = (
        SHARE_WITH_ALL_WORKERS * DEFAULT_MAX_COST / (2 * price + JOB_SECOND)
        - STOPPED_SECONDS
        + CONTAINER_STARTS
    )
    assert a_quarter_after > CONTAINER_STARTS + SECONDS_WITH_ALL_WORKERS + 30
    first, second = workers.calls
    assert second.stopped == pytest.approx(a_quarter_after, abs=4)
    assert first.stopped > second.stopped + 400


def test_light_job_with_a_low_limit_keeps_its_workers_for_their_first_minute(
    storage: LocalFolderStorage, clock: Clock
) -> None:
    workers = PacedWorkers(storage, clock, seconds_a_frame=3.0)
    low_limit = replace(AT_THE_DEFAULTS, frame_end=32, gpu=None, max_cost=0.1)
    four_workers_hold = 4 * STOPPED_SECONDS * worker_second(None)
    assert four_workers_hold > 0.7 * SHARE_WITH_ALL_WORKERS * 0.1

    [estimate] = render(storage, workers, low_limit)

    assert estimate.cost < 0.1
    assert workers.stopped == []
    assert len(workers.calls) == 4
    assert sorted(workers.stored) == list(range(1, 33))


def cannot(chunks: Collection[Chunk]) -> bool:
    raise OSError("the volume does not answer")


def test_job_that_cannot_look_for_a_frame_goes_on_with_one_worker_and_says_so(
    storage: LocalFolderStorage, clock: Clock, capsys: pytest.CaptureFixture[str]
) -> None:
    workers = PacedWorkers(storage, clock, seconds_a_frame=30.0)

    with pytest.raises(JobFailedError, match="The first 3 frames took 30 seconds"):
        render(storage, workers, with_a_frame=cannot)

    assert [call.chunk for call in workers.stopped] == [FIRST, SECOND, THIRD, FOURTH]
    assert workers.calls[1].stopped < workers.calls[0].stopped
    written = capsys.readouterr().out
    assert f"{FRAMES_NOT_LOOKED_FOR} OSError('the volume does not answer')" in written


def test_job_whose_marks_cannot_be_removed_goes_on_with_one_worker_and_says_so(
    storage: LocalFolderStorage, clock: Clock, capsys: pytest.CaptureFixture[str]
) -> None:
    workers = PacedWorkers(storage, clock, seconds_a_frame=200.0)

    with pytest.raises(JobFailedError, match="The first 3 frames took 200 seconds"):
        render(storage, workers, forget=cannot)

    assert sorted(workers.stored) == [1, 2, 3]
    written = capsys.readouterr().out
    assert f"{MARKS_NOT_REMOVED} OSError('the volume does not answer')" in written


def a_link_is_in_the_way(chunks: Collection[Chunk]) -> bool:
    raise LinkInTheWayError("'jobs/job-a/started' is a link")


def test_job_whose_marks_cannot_be_removed_below_a_link_ends_with_one_sentence_and_its_calls_stopped(
    storage: LocalFolderStorage, clock: Clock
) -> None:
    workers = PacedWorkers(storage, clock, seconds_a_frame=200.0)

    with pytest.raises(JobFailedError) as failed:
        render(storage, workers, forget=a_link_is_in_the_way)

    assert str(failed.value) == LINK_FOUND
    assert len(workers.calls) > 1
    assert {call.chunk for call in workers.stopped} == {
        call.chunk for call in workers.calls
    }


WITHOUT_A_GPU = replace(AT_THE_DEFAULTS, chunk_size=4, max_cost=None, gpu=None)
LIST_IS_BEHIND = 4.0


def cut_off(workers: PacedWorkers) -> list[Call]:
    """The calls that were stopped after a worker had taken them."""
    return [call for call in workers.stopped if call.started <= call.stopped]


def test_no_chunk_is_called_again_while_the_fifty_workers_of_a_job_still_come(
    storage: LocalFolderStorage, clock: Clock
) -> None:
    one_every = 1.5
    workers = PacedWorkers(
        storage,
        clock,
        seconds_a_frame=5.0,
        container_starts={index: one_every * (index + 1) for index in range(50)},
        list_is_behind=LIST_IS_BEHIND,
    )
    fifty = replace(WITHOUT_A_GPU, frame_end=200, max_workers=50)
    assert one_every * 50 > SECOND_TRY_SECONDS + LIST_CATCHES_UP_SECONDS

    render(storage, workers, fifty)

    assert cut_off(workers) == []
    assert [call.chunk for call in workers.calls] == fifty.chunks()
    assert all(call.in_regions for call in workers.calls)
    assert sorted(workers.stored) == list(range(1, 201))


def test_chunks_no_worker_took_are_called_again_once_no_worker_has_come_for_30_seconds(
    storage: LocalFolderStorage, clock: Clock
) -> None:
    last_came = 9.0
    came = {index: 1.5 * (index + 1) for index in range(6)}
    workers = PacedWorkers(
        storage,
        clock,
        seconds_a_frame=5.0,
        container_starts=came | dict.fromkeys(range(6, 10), NEVER),
        list_is_behind=LIST_IS_BEHIND,
    )
    ten = replace(WITHOUT_A_GPU, frame_end=40, max_workers=10)

    render(storage, workers, ten)

    assert max(came.values()) == last_came
    again = workers.calls[10:]
    assert [call.chunk for call in again] == ten.chunks()[6:]
    assert not any(call.in_regions for call in again)
    after_two_listings = last_came + SECOND_TRY_SECONDS + LIST_CATCHES_UP_SECONDS
    assert [call.called for call in again] == [
        pytest.approx(after_two_listings + 2, abs=2)
    ] * 4
    assert [call.chunk for call in workers.stopped] == ten.chunks()[6:]
    assert [call.calls_at_the_stop for call in workers.stopped] == [10] * 4
    assert cut_off(workers) == []
    assert sorted(workers.stored) == list(range(1, 41))


def test_chunk_a_worker_has_just_started_on_is_not_called_again_though_modal_lists_none(
    storage: LocalFolderStorage,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(chunk_start, "LOOK_SECONDS", 100_000)
    took_it_at = 36.0
    workers = PacedWorkers(
        storage,
        clock,
        seconds_a_frame=5.0,
        container_starts={0: 5.0, 1: took_it_at},
        list_is_behind=10.0,
    )
    two = replace(WITHOUT_A_GPU, frame_end=8, max_workers=2)
    assert took_it_at > SECOND_TRY_SECONDS
    assert took_it_at < SECOND_TRY_SECONDS + LIST_CATCHES_UP_SECONDS

    render(storage, workers, two)

    assert cut_off(workers) == []
    assert [call.chunk for call in workers.calls] == two.chunks()
    assert (
        "frames 5 to 8: a worker has started on the chunk by now, so it is not "
        "called again with no region"
    ) in capsys.readouterr().out
    assert TAKEN_MEANWHILE == "a worker has started on the chunk by now"


def test_chunk_with_the_start_mark_of_an_earlier_call_is_called_again_when_no_worker_takes_it(
    storage: LocalFolderStorage, clock: Clock, capsys: pytest.CaptureFixture[str]
) -> None:
    workers = PacedWorkers(
        storage,
        clock,
        seconds_a_frame=5.0,
        container_starts={0: 5.0, 1: NEVER, 2: 5.0},
        list_is_behind=LIST_IS_BEHIND,
    )
    two = replace(WITHOUT_A_GPU, frame_end=8, max_workers=2)
    waits = two.chunks()[1]
    mark_started(storage, JOB_ID, waits, "a container that came late", "fc-earlier")
    workers.marked_at[waits] = clock.now

    render(storage, workers, two)

    _, in_regions, with_no_region = workers.calls
    assert (in_regions.chunk, with_no_region.chunk) == (waits, waits)
    assert (in_regions.in_regions, with_no_region.in_regions) == (True, False)
    assert in_regions.stopped is not None
    assert sorted(workers.stored) == list(range(1, 9))
    assert (
        "frames 5 to 8: no worker took the chunk within 30 seconds in us or eu, so "
        "it is called again with no region"
    ) in capsys.readouterr().out


def test_container_that_takes_a_call_withdrawn_for_a_second_try_is_stopped_and_counted(
    storage: LocalFolderStorage, clock: Clock, capsys: pytest.CaptureFixture[str]
) -> None:
    comes_late = 52.0
    workers = PacedWorkers(
        storage,
        clock,
        seconds_a_frame=5.0,
        container_starts={0: 5.0, 1: comes_late, 2: 30.0},
        list_is_behind=LIST_IS_BEHIND,
    )
    two = replace(WITHOUT_A_GPU, frame_end=8, max_workers=2)
    stopped: dict[str, float] = {}

    render(
        storage,
        workers,
        two,
        stop_worker=lambda container: stopped.setdefault(container, clock.now),
    )

    _, withdrawn, again = workers.calls
    assert (withdrawn.in_regions, again.in_regions) == (True, False)
    assert withdrawn.stopped < comes_late
    assert stopped[withdrawn.container] == pytest.approx(
        withdrawn.stopped + ASK_AGAIN_SECONDS, abs=3
    )
    assert stopped[withdrawn.container] < again.started
    assert sorted(workers.stored) == list(range(1, 9))
    assert (
        "a container came for a call after it was ended, is stopped, and is "
        f"counted as one that rendered nothing: {withdrawn.container}"
    ) in capsys.readouterr().out


def test_job_that_cannot_read_which_chunks_started_calls_none_again_until_it_can(
    storage: LocalFolderStorage,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(chunk_start, "LOOK_SECONDS", 100_000)
    workers = PacedWorkers(
        storage, clock, seconds_a_frame=5.0, container_starts={0: 5.0, 1: NEVER}
    )
    two = replace(WITHOUT_A_GPU, frame_end=8, max_workers=2)
    reads: list[float] = []

    def started_but_once_storage_is_down() -> dict[Chunk, float]:
        reads.append(clock.now)
        if len(reads) == 2:
            raise OSError("The connection was lost")
        return workers.started()

    render(storage, workers, two, started=started_but_once_storage_is_down)

    first_try = SECOND_TRY_SECONDS + LIST_CATCHES_UP_SECONDS
    assert reads[1:] == [
        pytest.approx(first_try + 2, abs=2),
        pytest.approx(2 * first_try + 3, abs=3),
    ]
    waited, again = workers.calls[1:]
    assert (waited.chunk, again.chunk) == (Chunk(5, 8), Chunk(5, 8))
    assert (again.in_regions, again.called) == (False, reads[2])
    assert waited.stopped == reads[2]
    told = capsys.readouterr().out
    assert told.count(f"{STARTS_NOT_READ} OSError('The connection was lost')") == 1
    assert told.count("so it is called again with no region") == 1
