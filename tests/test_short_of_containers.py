import re
from collections.abc import Callable, Sequence
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from berd.backends import (
    chunk_calls,
    chunk_start,
    modal_app,
    modal_containers,
    second_try,
)
from berd.backends.base import job_status
from berd.backends.chunk_start import (
    call_named,
    container_of,
    forget_marks,
    mark_called,
    mark_started,
    started_chunks,
)
from berd.backends.cost_limit import STOPPED_SECONDS, TAKEN_LATE_SECONDS, CostMeter
from berd.backends.job_estimate import (
    SECONDS_WITH_ALL_WORKERS,
    first_frame_times,
    first_frame_to_keep,
    first_frames_of_chunks,
    frames_to_tell,
    has_a_frame,
    keep_frame_times,
    share_with_all_workers,
    start_of_a_later_chunk,
)
from berd.backends.job_process import JobFailedError, open_job
from berd.backends.modal_app import render_on_workers
from berd.backends.modal_regions import LIST_CATCHES_UP_SECONDS, SECOND_TRY_SECONDS
from berd.core.job import (
    Chunk,
    Estimate,
    JobSpec,
    estimate_key,
    frame_key,
    spec_key,
)
from berd.core.local_storage import LocalFolderStorage

GPU = "RTX-PRO-6000"
JOB_ID = "1b03c9159a0e"
BLENDER_STARTS = 10.0
NEVER = float("inf")
SECONDS_AT_MOST = 40_000
TEN_WORKERS = JobSpec(
    snapshot_id="scene-of-30-nov",
    blender_version="5.2.5",
    frame_start=1,
    frame_end=124,
    frame_rate=24,
    chunk_size=8,
    max_workers=10,
    max_cost=50.0,
    gpu=GPU,
)
TEN_MINUTES = 600
CAME_LATE = "a container that came late"


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class Call:
    def __init__(self, modal: "FewContainers", chunk: Chunk, tells: bool) -> None:
        self.modal = modal
        self.chunk = chunk
        self.tells = tells
        self.object_id = f"fc-{len(modal.calls)}"
        self.called = modal.clock.now
        self.container: str | None = None
        self.taken: float | None = None
        self.to_render: list[int] = []
        self.rendered = 0
        self.cancelled = False
        self.ended: float | None = None
        self.blender_starts = modal.blender_starts
        self.taken_late_at: float | None = None
        self.tells_its_first_frame = False

    @property
    def is_out(self) -> bool:
        return not self.cancelled and self.ended is None

    def take(self, container: str) -> None:
        modal = self.modal
        if modal.took(container) and modal.start_of_a_later_chunk is not None:
            self.blender_starts = modal.start_of_a_later_chunk
        self.container, self.taken = container, modal.clock.now
        self.to_render = [f for f in self.chunk.frames if f not in modal.stored]
        mark_started(modal.storage, JOB_ID, self.chunk, container, self.object_id)
        modal.marked_at[self.chunk] = modal.clock.now

    def work(self) -> None:
        modal, now = self.modal, self.modal.clock.now
        rendering = now - self.taken - self.blender_starts
        due = min(len(self.to_render), int(rendering // modal.seconds_a_frame))
        for frame in self.to_render[self.rendered : max(0, due)]:
            modal.storage.put(frame_key(JOB_ID, frame), b"a frame")
            modal.stored[frame] = now
            self.rendered += 1
            if self.tells_its_first_frame and self.rendered == 1:
                first = self.blender_starts + modal.seconds_a_frame
                storage_of_the_job = modal.storage
                storage_of_the_job.put_all(
                    first_frame_to_keep(JOB_ID, self.chunk, first, self.object_id)
                )
            if self.tells and self.rendered == frames_to_tell(self.chunk):
                first = self.blender_starts + modal.seconds_a_frame
                keep_frame_times(
                    modal.storage,
                    JOB_ID,
                    self.chunk,
                    [first + n * modal.seconds_a_frame for n in range(self.rendered)],
                )

    def get(self, timeout: float) -> object:
        if self is self.modal.out[0]:
            self.modal.a_second_passes()
        if self.taken is None or self.rendered < len(self.to_render):
            raise TimeoutError
        self.ended = self.modal.clock.now
        return list(self.chunk.frames)

    def cancel(self) -> None:
        late = self.modal.taken_after_a_cancel
        if self.is_out and self.taken is None and late is not None:
            self.taken_late_at = self.modal.clock.now + late
        self.cancelled = self.is_out

    def is_taken_late(self) -> None:
        """A container takes the call although it was cancelled, and writes its start."""
        modal = self.modal
        self.container = CAME_LATE
        mark_started(modal.storage, JOB_ID, self.chunk, CAME_LATE, self.object_id)
        modal.marked_at[self.chunk] = modal.clock.now
        self.taken_late_at = None


class FewContainers:
    """Modal with the containers it has: a call waits until one comes or is free.

    Each container comes some seconds after the first call and takes the calls
    that wait, in their order, one after the other. One that the job process
    stops is gone, and so is one whose turn to leave has come.

    With `taken_after_a_cancel`, a call that is cancelled while it waits is
    taken by a container that many seconds later, as Modal was seen to do.
    """

    object_id = "fu-workers"

    def __init__(
        self,
        storage: LocalFolderStorage,
        clock: Clock,
        come_after: Sequence[float],
        seconds_a_frame: float,
        chunks_of_each: int | None = None,
        start_of_a_later_chunk: float | None = None,
        blender_starts: float = BLENDER_STARTS,
        taken_after_a_cancel: float | None = None,
    ) -> None:
        self.start_of_a_later_chunk = start_of_a_later_chunk
        self.blender_starts = blender_starts
        self.taken_after_a_cancel = taken_after_a_cancel
        self.storage = storage
        self.clock = clock
        self.come_after = come_after
        self.seconds_a_frame = seconds_a_frame
        self.chunks_of_each = chunks_of_each
        self.calls: list[Call] = []
        self.stored: dict[int, float] = {}
        self.gone: set[str] = set()
        self.marked_at: dict[Chunk, float] = {}

    @property
    def out(self) -> list[Call]:
        return [call for call in self.calls if call.is_out]

    def with_options(self, **options: Any) -> "FewContainers":
        return self

    def spawn(
        self, *arguments: Any, frame_times: bool = False, **settings: Any
    ) -> Call:
        call = Call(self, Chunk(arguments[2], arguments[3]), frame_times)
        call.tells_its_first_frame = bool(settings.get("first_frame"))
        self.calls.append(call)
        return call

    def took(self, container: str) -> list[Call]:
        return [call for call in self.calls if call.container == container]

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

    def free(self) -> list[str]:
        there = [
            f"container {number}"
            for number, after in enumerate(self.come_after)
            if self.clock.now >= after
        ]
        return [
            container
            for container in there
            if container not in self.gone
            and not any(call.is_out for call in self.took(container))
            and (
                self.chunks_of_each is None
                or len(self.took(container)) < self.chunks_of_each
            )
        ]

    def a_second_passes(self) -> None:
        self.clock.now += 1.0
        assert self.clock.now < SECONDS_AT_MOST, "The job does not end"
        waiting = [call for call in self.out if call.taken is None]
        for call, container in zip(waiting, self.free(), strict=False):
            call.take(container)
        for call in self.out:
            if call.taken is not None:
                call.work()
        for call in self.calls:
            if call.taken_late_at is not None and self.clock.now >= call.taken_late_at:
                call.is_taken_late()

    def listed(self, function: str, calls: int) -> dict[str, set[str]]:
        return {
            call.object_id: {call.container}
            for call in self.calls
            if call.container is not None
        }

    def stop(self, container: str) -> None:
        self.gone.add(container)


@pytest.fixture(autouse=True)
def looks_every_round(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chunk_calls, "POLL_SECONDS", 0)
    monkeypatch.setattr(chunk_start, "LOOK_SECONDS", 0)
    monkeypatch.setattr(modal_containers, "LOOK_SECONDS", 0)
    monkeypatch.setattr(modal_app, "FRAME_TIMES_LOOK_SECONDS", 0)


@pytest.fixture
def storage(tmp_path: Path) -> LocalFolderStorage:
    return LocalFolderStorage(tmp_path / "storage")


def render(
    modal: FewContainers,
    spec: JobSpec = TEN_WORKERS,
    start_minutes: float = 10,
    **settings: Any,
) -> list[Estimate]:
    estimates: list[Estimate] = []
    storage = modal.storage
    render_on_workers(
        storage,
        JOB_ID,
        spec.gpu,
        spec,
        spec.chunks(),
        tasks={spec.blender_version: modal},
        clock=modal.clock,
        frame_times=partial(first_frame_times, storage, JOB_ID),
        started=modal.started,
        start_minutes=start_minutes,
        container=partial(container_of, storage, JOB_ID),
        named=partial(call_named, storage, JOB_ID),
        later_start=partial(start_of_a_later_chunk, storage, JOB_ID),
        containers_listed=modal.listed,
        stop_worker=modal.stop,
        forget=partial(forget_marks, storage, JOB_ID),
        with_a_frame=partial(has_a_frame, storage, JOB_ID),
        **{"keep": estimates.append, **settings},
    )
    return estimates


Rendered = Callable[..., tuple[FewContainers, list[Estimate]]]


@pytest.fixture(scope="module")
def rendered_once(tmp_path_factory: pytest.TempPathFactory) -> Rendered:
    """A job at 120 seconds a frame with nothing else set, rendered once for the tests that read it.

    Each test asks for the job by when its containers come and by its spec, and
    gets the stand-in after the job and the estimates the job kept. The job is
    rendered when the first test asks, in a storage of its own and with the
    cost meter of the product whatever meter that test has put in its place,
    and the tests after it read the same one: none of them changes it.
    """
    jobs: dict[tuple[JobSpec, tuple[float, ...]], tuple[FewContainers, list]] = {}

    def rendered(
        come_after: Sequence[float], spec: JobSpec = TEN_WORKERS
    ) -> tuple[FewContainers, list[Estimate]]:
        asked_for = (spec, tuple(come_after))
        if asked_for not in jobs:
            storage = LocalFolderStorage(tmp_path_factory.mktemp("job") / "storage")
            modal = FewContainers(storage, Clock(), come_after, seconds_a_frame=120.0)
            with pytest.MonkeyPatch.context() as as_the_product_has_it:
                as_the_product_has_it.setattr(modal_app, "CostMeter", CostMeter)
                jobs[asked_for] = (modal, render(modal, spec))
        modal, estimates = jobs[asked_for]
        return modal, list(estimates)

    return rendered


SIX_AT_ONCE_AND_ONE_AFTER_22_MINUTES = [0, 0, 90, 90, 220, 220, 22 * 60]


def test_job_that_modal_has_too_few_containers_for_renders_on_and_ends_with_every_frame(
    rendered_once: Rendered,
) -> None:
    modal, _ = rendered_once(SIX_AT_ONCE_AND_ONE_AFTER_22_MINUTES)

    assert sorted(modal.stored) == list(range(1, 125))
    assert [call.chunk for call in modal.calls] == TEN_WORKERS.chunks()
    waited = [call.taken - call.called for call in modal.calls]
    over_the_limit = [seconds for seconds in waited[:10] if seconds > TEN_MINUTES]
    assert len(over_the_limit) == 4
    assert max(over_the_limit) > 16 * 60
    assert {call.container for call in modal.calls} == {
        f"container {number}" for number in range(7)
    }


def test_worker_that_ends_its_chunk_takes_a_chunk_that_waits_for_a_container(
    rendered_once: Rendered,
) -> None:
    four_workers = replace(TEN_WORKERS, frame_end=32, max_workers=4)

    modal, _ = rendered_once([0, 0], four_workers)

    first, second, third, fourth = modal.calls
    assert [call.called for call in modal.calls] == [0, 0, 0, 0]
    assert third.taken - third.called > TEN_MINUTES
    assert (third.container, fourth.container) == (first.container, second.container)
    assert third.taken == pytest.approx(first.ended, abs=1)
    assert sorted(modal.stored) == list(range(1, 33))


def test_job_that_asks_for_fifty_workers_and_gets_ten_renders_on_ten_and_its_status_says_so(
    storage: LocalFolderStorage,
) -> None:
    fifty = replace(TEN_WORKERS, chunk_size=2, max_workers=50)
    modal = FewContainers(storage, Clock(), [0] * 10, seconds_a_frame=100.0)
    storage.put(spec_key(JOB_ID), fifty.to_json().encode())
    seen: list[tuple[int, int | None]] = []

    def look() -> None:
        status = job_status(storage, JOB_ID)
        waiting = status.waiting_for_a_worker
        if status.workers:
            seen.append((status.workers.rendering, waiting and waiting.chunks))

    render_on_workers(
        storage,
        JOB_ID,
        fifty.gpu,
        fifty,
        fifty.chunks(),
        tasks={fifty.blender_version: modal},
        clock=modal.clock,
        look_for_the_end=look,
        started=modal.started,
        start_minutes=10,
        container=partial(container_of, storage, JOB_ID),
        containers_listed=modal.listed,
        stop_worker=modal.stop,
        called=partial(mark_called, storage, JOB_ID),
    )

    assert sorted(modal.stored) == list(range(1, 125))
    assert len(fifty.chunks()) == 62
    assert max(rendering for rendering, _ in seen) == 10
    assert (10, 40) in seen
    assert job_status(storage, JOB_ID).workers is None
    out_at_once = max(
        sum(
            call.called <= at and (call.ended is None or call.ended > at)
            for call in modal.calls
        )
        for at in {call.called for call in modal.calls}
    )
    assert out_at_once == 50


def test_job_that_gets_no_container_at_all_fails_at_the_start_limit(
    storage: LocalFolderStorage,
) -> None:
    clock = Clock()
    modal = FewContainers(storage, clock, [], seconds_a_frame=120.0)

    with pytest.raises(JobFailedError) as failed:
        render(modal)

    assert str(failed.value).startswith(
        "The worker for frames 1 to 8 never started: no worker took the chunk "
        "within 10 minutes of its call, so the job was stopped."
    )
    assert clock.now == pytest.approx(TEN_MINUTES, abs=2)
    assert len(modal.calls) == 10
    assert modal.out == []


def test_job_whose_workers_are_gone_fails_when_nothing_has_rendered_for_the_limit(
    storage: LocalFolderStorage,
) -> None:
    clock = Clock()
    modal = FewContainers(
        storage, clock, [0, 0], seconds_a_frame=120.0, chunks_of_each=1
    )
    four_workers = replace(TEN_WORKERS, frame_end=32, max_workers=4)

    with pytest.raises(JobFailedError) as failed:
        render(modal, four_workers)

    assert str(failed.value).startswith(
        "The worker for frames 17 to 24 never started: no worker took the chunk, "
        "and for 10 minutes no worker of the job rendered, so the job was stopped."
    )
    the_two_ended = max(call.ended for call in modal.calls[:2])
    assert the_two_ended > TEN_MINUTES
    assert clock.now == pytest.approx(the_two_ended + TEN_MINUTES, abs=3)
    assert sorted(modal.stored) == list(range(1, 17))
    assert modal.out == []


def test_container_that_comes_after_the_start_limit_takes_a_chunk_that_waited(
    storage: LocalFolderStorage,
) -> None:
    modal = FewContainers(storage, Clock(), [0, 25 * 60], seconds_a_frame=600.0)
    two_chunks = replace(TEN_WORKERS, frame_end=16, max_workers=2)

    render(modal, two_chunks)

    first, second = modal.calls
    assert second.taken - second.called == pytest.approx(25 * 60, abs=1)
    assert second.container == "container 1"
    assert first.ended > second.taken
    assert sorted(modal.stored) == list(range(1, 17))


def test_chunk_without_a_gpu_that_is_called_again_with_no_region_may_wait_as_well(
    storage: LocalFolderStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(second_try, "LOOK_SECONDS", 0)
    modal = FewContainers(storage, Clock(), [0, 0], seconds_a_frame=120.0)
    without_a_gpu = replace(TEN_WORKERS, frame_end=32, max_workers=4, gpu=None)

    render(modal, without_a_gpu)

    first, _, third, fourth, third_again, fourth_again = modal.calls
    assert (third.cancelled, fourth.cancelled) == (True, True)
    assert (third.taken, fourth.taken) == (None, None)
    two_listings_after = SECOND_TRY_SECONDS + LIST_CATCHES_UP_SECONDS
    assert third_again.called == pytest.approx(two_listings_after, abs=4)
    assert (third_again.chunk, fourth_again.chunk) == (third.chunk, fourth.chunk)
    assert third_again.taken - third_again.called > TEN_MINUTES
    assert third_again.taken == pytest.approx(first.ended, abs=1)
    assert sorted(modal.stored) == list(range(1, 33))


def test_job_with_a_gpu_calls_no_chunk_again_however_long_it_waits_for_a_card(
    rendered_once: Rendered,
) -> None:
    four_workers = replace(TEN_WORKERS, frame_end=32, max_workers=4)

    modal, _ = rendered_once([0, 0], four_workers)

    assert [call.chunk for call in modal.calls] == four_workers.chunks()
    assert [call.cancelled for call in modal.calls] == [False] * 4


def what_the_count_ends_at(modal: FewContainers, spec: JobSpec) -> float:
    price = modal_app.worker_second(spec.gpu)
    at_work = sum(call.ended - call.taken for call in modal.calls)
    containers = len({call.container for call in modal.calls})
    return (
        at_work * price
        + containers * STOPPED_SECONDS * price
        + modal.clock.now * modal_app.JOB_SECOND
    )


@pytest.mark.parametrize(
    "come_after",
    [[0] * 10, SIX_AT_ONCE_AND_ONE_AFTER_22_MINUTES, [0, 0], [0, 300, 600, 900]],
    ids=["all ten", "six and a seventh after 22 minutes", "two", "four, minutes apart"],
)
def test_estimate_counts_what_the_workers_have_done_and_not_what_those_that_wait_would_have(
    rendered_once: Rendered, come_after: list[float]
) -> None:
    modal, (at_first, *_) = rendered_once(come_after)

    assert at_first.cost == pytest.approx(
        what_the_count_ends_at(modal, TEN_WORKERS), rel=0.04
    )


@pytest.mark.parametrize(
    ("come_after", "said_against_taken"),
    [
        ([0] * 10, (0.98, 1.0)),
        ([0, 0], (0.98, 1.0)),
        (SIX_AT_ONCE_AND_ONE_AFTER_22_MINUTES, (1.0, 1.04)),
        ([0, 300, 600, 900], (1.7, 1.75)),
    ],
    ids=["all ten", "two", "six and a seventh after 22 minutes", "four, minutes apart"],
)
def test_estimated_seconds_are_for_the_workers_the_job_has_when_it_is_estimated(
    rendered_once: Rendered,
    come_after: list[float],
    said_against_taken: tuple[float, float],
) -> None:
    modal, (at_first, *_) = rendered_once(come_after)

    at_the_least, at_the_most = said_against_taken
    assert at_the_least <= at_first.seconds / modal.clock.now <= at_the_most


@pytest.mark.parametrize(
    ("come_after", "times_kept"),
    [
        ([0] * 10, 2),
        ([0, 0], 2),
        (SIX_AT_ONCE_AND_ONE_AFTER_22_MINUTES, 3),
        ([0, 300, 600, 900], 4),
        ([0, 0, 0, 2000], 3),
    ],
    ids=[
        "all ten",
        "two",
        "six and a seventh after 22 minutes",
        "four, minutes apart",
        "three and a fourth after 33 minutes",
    ],
)
def test_estimated_seconds_are_made_again_each_time_more_workers_render_than_before(
    rendered_once: Rendered, come_after: list[float], times_kept: int
) -> None:
    modal, kept = rendered_once(come_after)

    assert len(kept) == times_kept
    assert kept[-1].seconds == pytest.approx(modal.clock.now, rel=0.01)
    costs = [estimate.cost for estimate in kept]
    assert costs == sorted(costs)
    assert len(set(costs)) == 2


def test_estimate_whose_seconds_are_made_again_says_how_long_is_left_from_then(
    rendered_once: Rendered,
) -> None:
    _, kept = rendered_once([0, 300, 600, 900])

    made_at = [estimate.seconds - estimate.left for estimate in kept]
    assert made_at[1] == pytest.approx(600, abs=3)
    assert made_at[2] == pytest.approx(900, abs=3)
    assert made_at == sorted(made_at)


def test_seconds_that_are_made_again_count_the_start_a_later_chunk_was_measured_to_take(
    storage: LocalFolderStorage,
) -> None:
    modal = FewContainers(
        storage,
        Clock(),
        [0, 0, 0, 2000],
        seconds_a_frame=120.0,
        start_of_a_later_chunk=300.0,
    )

    *_, with_a_later_start, as_the_fourth_comes = render(modal)

    assert with_a_later_start.cost == as_the_fourth_comes.cost
    assert as_the_fourth_comes.seconds - as_the_fourth_comes.left > 2000
    assert as_the_fourth_comes.seconds == pytest.approx(modal.clock.now, rel=0.01)


def test_seconds_that_are_made_again_count_the_write_that_ends_each_chunk(
    tmp_path: Path,
) -> None:
    def made_again(write: float) -> Estimate:
        storage = LocalFolderStorage(tmp_path / f"a write of {write}")
        modal = FewContainers(
            storage, Clock(), [0, 300, 600, 900], seconds_a_frame=120.0
        )
        _, as_the_third_comes, *_ = render(modal, write_seconds=lambda: write)
        return as_the_third_comes

    rounds_to_come = 4
    assert made_again(60.0).seconds >= made_again(0.0).seconds + rounds_to_come * 60


ONE_ROUND_OF_THREES = replace(TEN_WORKERS, frame_end=30, chunk_size=3)


def render_with_first_frames(
    modal: FewContainers, spec: JobSpec = ONE_ROUND_OF_THREES, **settings: Any
) -> list[Estimate]:
    return render(
        modal,
        spec,
        first_frames_by_chunk=partial(first_frames_of_chunks, modal.storage, JOB_ID),
        **settings,
    )


def test_job_of_one_round_of_short_chunks_has_an_estimate_from_a_first_frame_before_a_chunk_ends(
    storage: LocalFolderStorage,
) -> None:
    modal = FewContainers(storage, Clock(), [0] * 10, seconds_a_frame=120.0)

    from_a_first_frame, from_a_chunk = render_with_first_frames(modal)

    first_frame, a_chunk = BLENDER_STARTS + 120.0, BLENDER_STARTS + 3 * 120.0
    assert (from_a_first_frame.first_frame, from_a_chunk.first_frame) == (True, None)
    made_at = from_a_first_frame.seconds - from_a_first_frame.left
    assert made_at == pytest.approx(first_frame, abs=3)
    assert from_a_chunk.seconds - from_a_chunk.left >= a_chunk
    assert (from_a_first_frame.frames, from_a_first_frame.seconds_per_frame) == (
        1,
        first_frame,
    )
    over_by_a_start_for_each_further_frame = 3 * first_frame / a_chunk
    assert from_a_first_frame.cost / from_a_chunk.cost == pytest.approx(
        over_by_a_start_for_each_further_frame, rel=0.02
    )
    assert from_a_chunk.cost == pytest.approx(
        what_the_count_ends_at(modal, ONE_ROUND_OF_THREES), rel=0.04
    )
    assert all(call.tells_its_first_frame for call in modal.calls)


def test_job_that_fits_its_limit_is_not_stopped_by_a_first_frame_that_says_it_does_not(
    storage: LocalFolderStorage,
) -> None:
    def modal_in(folder: str) -> FewContainers:
        return FewContainers(
            LocalFolderStorage(storage.root / folder),
            Clock(),
            [0] * 10,
            seconds_a_frame=30.0,
            blender_starts=60.0,
        )

    without_a_limit = modal_in("without a limit")
    render_with_first_frames(without_a_limit)
    it_costs = what_the_count_ends_at(without_a_limit, ONE_ROUND_OF_THREES)
    fits = replace(ONE_ROUND_OF_THREES, max_cost=round(1.5 * it_costs, 4))
    modal = modal_in("with a limit")

    from_a_first_frame, from_a_chunk = render_with_first_frames(modal, fits)

    assert from_a_first_frame.first_frame
    assert from_a_first_frame.cost > fits.max_cost > from_a_chunk.cost
    assert sorted(modal.stored) == list(range(1, 31))
    assert [call.cancelled for call in modal.calls] == [False] * 10


def test_job_whose_chunk_says_it_is_above_its_limit_is_stopped_then_and_not_at_its_first_frame(
    storage: LocalFolderStorage,
) -> None:
    half_come_later = [0] * 5 + [200] * 5
    modal = FewContainers(storage, Clock(), half_come_later, seconds_a_frame=120.0)
    too_low = replace(ONE_ROUND_OF_THREES, max_cost=3.0)
    kept: list[Estimate] = []

    with pytest.raises(JobFailedError, match="The first 3 frames took 120 seconds"):
        render_with_first_frames(modal, too_low, keep=kept.append)

    from_a_first_frame, from_a_chunk = kept
    assert (from_a_first_frame.first_frame, from_a_chunk.first_frame) == (True, None)
    assert from_a_first_frame.cost > 3.0 < from_a_chunk.cost
    first_frame, a_chunk = BLENDER_STARTS + 120.0, BLENDER_STARTS + 3 * 120.0
    made_at = from_a_first_frame.seconds - from_a_first_frame.left
    assert made_at == pytest.approx(first_frame, abs=3)
    assert a_chunk <= modal.clock.now <= a_chunk + 10


def test_job_with_chunks_of_more_than_three_frames_asks_for_no_first_frame(
    storage: LocalFolderStorage,
) -> None:
    modal = FewContainers(storage, Clock(), [0] * 10, seconds_a_frame=120.0)

    kept = render_with_first_frames(modal, TEN_WORKERS)

    assert not any(call.tells_its_first_frame for call in modal.calls)
    assert not any(estimate.first_frame for estimate in kept)


def test_job_with_chunks_of_one_frame_asks_for_no_first_frame(
    storage: LocalFolderStorage,
) -> None:
    modal = FewContainers(storage, Clock(), [0] * 4, seconds_a_frame=30.0)
    chunks_of_one = replace(TEN_WORKERS, frame_end=8, max_workers=4, chunk_size=1)

    kept = render_with_first_frames(modal, chunks_of_one)

    assert not any(call.tells_its_first_frame for call in modal.calls)
    assert not any(estimate.first_frame for estimate in kept)


def test_worker_called_when_the_job_has_an_estimate_is_asked_for_no_first_frame(
    storage: LocalFolderStorage,
) -> None:
    modal = FewContainers(storage, Clock(), [0] * 4, seconds_a_frame=120.0)
    two_rounds = replace(ONE_ROUND_OF_THREES, frame_end=24, max_workers=4)

    kept = render_with_first_frames(modal, two_rounds)

    assert [call.tells_its_first_frame for call in modal.calls] == [True] * 4 + [
        False
    ] * 4
    assert [bool(estimate.first_frame) for estimate in kept][:2] == [True, False]


def test_first_frame_that_names_no_call_of_its_chunk_makes_no_estimate(
    storage: LocalFolderStorage,
) -> None:
    modal = FewContainers(storage, Clock(), [0] * 10, seconds_a_frame=120.0)
    read = partial(first_frames_of_chunks, storage, JOB_ID)

    def of_another_job(chunks: Any) -> dict[Chunk, tuple[float, Any]]:
        return {
            chunk: (after, "fc-of-another-job")
            for chunk, (after, _) in read(chunks).items()
        }

    kept = render(modal, ONE_ROUND_OF_THREES, first_frames_by_chunk=of_another_job)

    assert [estimate.first_frame for estimate in kept] == [None]


def test_estimate_from_a_first_frame_takes_the_soonest_of_those_it_finds(
    storage: LocalFolderStorage,
) -> None:
    modal = FewContainers(storage, Clock(), [0] * 10, seconds_a_frame=120.0)
    came_sooner = ONE_ROUND_OF_THREES.chunks()[4]

    def one_came_sooner(chunks: Any) -> dict[Chunk, tuple[float, Any]]:
        found = first_frames_of_chunks(storage, JOB_ID, chunks)
        return {
            chunk: (after - 25.0 if chunk == came_sooner else after, call)
            for chunk, (after, call) in found.items()
        }

    from_a_first_frame, _ = render(
        modal, ONE_ROUND_OF_THREES, first_frames_by_chunk=one_came_sooner
    )

    assert from_a_first_frame.first_frame
    assert from_a_first_frame.seconds_per_frame == BLENDER_STARTS + 120.0 - 25.0


def test_first_frames_that_cannot_be_read_make_no_estimate_and_the_job_ends(
    storage: LocalFolderStorage, capsys: pytest.CaptureFixture[str]
) -> None:
    modal = FewContainers(storage, Clock(), [0] * 10, seconds_a_frame=120.0)

    def not_read(chunks: Any) -> dict[Chunk, tuple[float, Any]]:
        raise OSError("the volume is away")

    kept = render(modal, ONE_ROUND_OF_THREES, first_frames_by_chunk=not_read)

    assert [estimate.first_frame for estimate in kept] == [None]
    assert sorted(modal.stored) == list(range(1, 31))
    said = capsys.readouterr().out
    assert said.count("could not make an estimate from a first frame") == 1
    assert "OSError('the volume is away')" in said


def test_first_frames_are_read_only_until_the_job_has_an_estimate_from_one(
    storage: LocalFolderStorage,
) -> None:
    modal = FewContainers(storage, Clock(), [0] * 10, seconds_a_frame=120.0)
    read_at: list[float] = []

    def reads(chunks: Any) -> dict[Chunk, tuple[float, Any]]:
        read_at.append(modal.clock.now)
        return first_frames_of_chunks(storage, JOB_ID, chunks)

    render(modal, ONE_ROUND_OF_THREES, first_frames_by_chunk=reads)

    assert len(read_at) > 10
    assert max(read_at) == pytest.approx(BLENDER_STARTS + 120.0, abs=3)


RAISE_IT = (
    "To render the whole job, submit the snapshot again with a higher limit: "
    "`berd submit --max-cost`, or BERD_MAX_COST."
)


AtItsLimit = tuple[FewContainers, list[Estimate], JobFailedError, float, float]


def at_its_limit_near_its_end(
    rendered_once: Rendered,
    storage: LocalFolderStorage,
    named: str = "the job",
    **settings: Any,
) -> AtItsLimit:
    """A job of two containers that reaches a limit just under what it costs, which its estimate is under.

    Gives the stand-in, the estimates it kept, its failure, the limit, and
    what the same job costs without one. The job without a limit is the one
    of two containers that is rendered once for the tests that read it.
    """
    without_a_limit, _ = rendered_once([0, 0])
    it_costs = what_the_count_ends_at(without_a_limit, TEN_WORKERS)
    limit = round(0.985 * it_costs, 2)
    on = LocalFolderStorage(storage.root / f"{named} with a limit")
    modal = FewContainers(on, Clock(), [0, 0], seconds_a_frame=120.0)
    kept: list[Estimate] = []
    given: dict[str, Any] = {"keep": kept.append, **settings}
    with pytest.raises(JobFailedError) as stopped:
        render(modal, replace(TEN_WORKERS, max_cost=limit), **given)
    return modal, kept, stopped.value, limit, it_costs


@pytest.fixture(scope="module")
def stopped_near_its_end_once(
    rendered_once: Rendered, tmp_path_factory: pytest.TempPathFactory
) -> Callable[[], AtItsLimit]:
    """The job at its limit near its end with nothing else set, rendered once for the tests that read it."""
    jobs: list[AtItsLimit] = []

    def stopped() -> AtItsLimit:
        if not jobs:
            storage = LocalFolderStorage(tmp_path_factory.mktemp("job at its limit"))
            with pytest.MonkeyPatch.context() as as_the_product_has_it:
                as_the_product_has_it.setattr(modal_app, "CostMeter", CostMeter)
                jobs.append(at_its_limit_near_its_end(rendered_once, storage))
        modal, kept, failure, limit, it_costs = jobs[0]
        return modal, list(kept), failure, limit, it_costs

    return stopped


def estimated_from(storage: LocalFolderStorage, estimate: Estimate) -> str | None:
    """What the status of a job says its estimate is from, with this estimate kept for it."""
    of_a_job = LocalFolderStorage(storage.root / "a job with the estimate")
    job_id = open_job(of_a_job, TEN_WORKERS)
    of_a_job.put(estimate_key(job_id), estimate.to_json().encode())
    status = job_status(of_a_job, job_id)
    assert status.estimated_cost == estimate.cost
    return status.estimated_from


def test_job_that_reaches_its_limit_after_its_estimate_says_what_the_whole_costs_at_that_rate(
    stopped_near_its_end_once: Callable[[], AtItsLimit],
) -> None:
    modal, kept, stopped, limit, it_costs = stopped_near_its_end_once()

    assert all(estimate.cost < limit for estimate in kept[:-1])
    at_the_limit = kept[-1]
    frames_left = 124 - len(modal.stored)
    assert 0 < frames_left < 8
    assert limit < at_the_limit.cost == pytest.approx(it_costs, rel=0.03)
    assert at_the_limit.cost == pytest.approx(
        limit + frames_left * 120.0 * modal_app.worker_second(GPU), rel=0.01
    )
    assert str(stopped) == (
        f"The job reached its cost limit of ${limit:.2f}, and its workers were "
        "stopped. The first 3 frames took 120 seconds each on workers with the GPU "
        f"RTX-PRO-6000. At that rate the whole job costs about ${at_the_limit.cost:.2f}. "
        f"{RAISE_IT}"
    )


def test_job_that_reaches_its_limit_with_a_first_frame_alone_says_at_most_what_the_whole_costs(
    storage: LocalFolderStorage,
) -> None:
    modal = FewContainers(storage, Clock(), [0] * 10, seconds_a_frame=120.0)
    before_a_chunk_ends = replace(ONE_ROUND_OF_THREES, max_cost=3.0)
    kept: list[Estimate] = []

    with pytest.raises(JobFailedError) as stopped:
        render_with_first_frames(modal, before_a_chunk_ends, keep=kept.append)

    first_frame, a_chunk = BLENDER_STARTS + 120.0, BLENDER_STARTS + 3 * 120.0
    assert first_frame < modal.clock.now < a_chunk
    from_a_first_frame, at_the_limit = kept
    assert from_a_first_frame.first_frame
    assert at_the_limit.cost > 3.0
    assert str(stopped.value) == (
        "The job reached its cost limit of $3.00, and its workers were stopped. "
        "The first frame took 130 seconds on workers with the GPU RTX-PRO-6000, "
        "with the start of its worker. At that rate the whole job costs at most "
        f"about ${at_the_limit.cost:.2f}. {RAISE_IT}"
    )


def test_estimate_kept_at_the_limit_says_in_the_status_whether_it_rests_on_a_first_frame_or_a_chunk(
    storage: LocalFolderStorage, stopped_near_its_end_once: Callable[[], AtItsLimit]
) -> None:
    on_first_frames = LocalFolderStorage(storage.root / "a first frame alone")
    modal = FewContainers(on_first_frames, Clock(), [0] * 10, seconds_a_frame=120.0)
    before_a_chunk_ends = replace(ONE_ROUND_OF_THREES, max_cost=3.0)
    with_a_first_frame: list[Estimate] = []
    with pytest.raises(JobFailedError, match="with the start of its worker"):
        render_with_first_frames(
            modal, before_a_chunk_ends, keep=with_a_first_frame.append
        )

    _, with_a_chunk, after_a_chunk, _, _ = stopped_near_its_end_once()

    assert with_a_first_frame[-1].first_frame is True
    assert estimated_from(storage, with_a_first_frame[-1]) == "first_frame"
    assert "The first 3 frames took 120 seconds each" in str(after_a_chunk)
    assert with_a_chunk[-1].first_frame is None
    assert estimated_from(storage, with_a_chunk[-1]) == "chunk"


def test_job_that_reaches_its_limit_before_a_frame_has_told_says_no_cost_of_the_whole(
    storage: LocalFolderStorage,
) -> None:
    modal = FewContainers(storage, Clock(), [0] * 10, seconds_a_frame=120.0)
    before_a_frame = replace(ONE_ROUND_OF_THREES, max_cost=0.5)
    kept: list[Estimate] = []

    with pytest.raises(JobFailedError) as stopped:
        render_with_first_frames(modal, before_a_frame, keep=kept.append)

    assert modal.clock.now < BLENDER_STARTS + 120.0
    assert kept == []
    assert str(stopped.value) == (
        f"The job reached its cost limit of $0.50, and its workers were stopped. {RAISE_IT}"
    )


def test_figure_at_the_limit_is_the_job_processs_own_and_its_write_changes_neither_the_stop_nor_the_count(
    rendered_once: Rendered,
    storage: LocalFolderStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spent_at_the_stop: list[float] = []

    class TellsWhatItSpent(CostMeter):
        def stop_at_the_limit(self) -> None:
            try:
                super().stop_at_the_limit()
            except JobFailedError:
                spent_at_the_stop.append(self.spent)
                raise

    monkeypatch.setattr(modal_app, "CostMeter", TellsWhatItSpent)
    every_frame = [frame_key(JOB_ID, frame) for frame in range(1, 125)]
    written: list[Estimate] = []

    def cannot_be_written(estimate: Estimate) -> None:
        if len(written) == 2:
            raise OSError("the volume is away")
        written.append(estimate)

    def never_asked() -> list[str]:
        raise AssertionError("the frames in storage are read for the figure")

    as_it_is = at_its_limit_near_its_end(rendered_once, storage, "as it is")
    with_every_frame_stored = at_its_limit_near_its_end(
        rendered_once,
        storage,
        "a worker wrote every frame",
        frame_keys=lambda: every_frame,
    )
    with_no_frames_to_read = at_its_limit_near_its_end(
        rendered_once, storage, "the frames are not read", frame_keys=never_asked
    )
    not_written = at_its_limit_near_its_end(
        rendered_once, storage, "the estimate is not written", keep=cannot_be_written
    )

    jobs = [as_it_is, with_every_frame_stored, with_no_frames_to_read, not_written]
    figure = re.compile(r"about \$[0-9.]+\. ")
    assert len({figure.sub("about that. ", str(job[2])) for job in jobs}) == 1
    said = [float(figure.search(str(job[2]))[0][7:-2]) for job in jobs]
    assert max(said) - min(said) <= 0.01
    assert len({modal.clock.now for modal, *_ in jobs}) == 1
    assert len(spent_at_the_stop) == 4
    assert max(spent_at_the_stop) - min(spent_at_the_stop) < 0.0001
    assert len({len(modal.stored) for modal, *_ in jobs}) == 1
    figures = [kept[-1].cost for _, kept, *_ in jobs[:3]]
    assert figures == pytest.approx([as_it_is[1][-1].cost] * 3, abs=0.0002)
    assert len(written) == 2


def test_estimate_that_cannot_be_kept_at_the_limit_is_said_in_the_log_and_the_sentence_stays(
    rendered_once: Rendered,
    storage: LocalFolderStorage,
    capsys: pytest.CaptureFixture[str],
) -> None:
    kept: list[Estimate] = []

    def keeps_twice(estimate: Estimate) -> None:
        if len(kept) == 2:
            raise OSError("the volume is away")
        kept.append(estimate)

    _, _, stopped, limit, _ = at_its_limit_near_its_end(
        rendered_once, storage, keep=keeps_twice
    )

    assert len(kept) == 2
    [said] = re.findall(r"the whole job costs about \$([0-9.]+)\. ", str(stopped))
    assert float(said) > limit
    assert "could not be kept: OSError('the volume is away')" in capsys.readouterr().out


def test_estimate_of_workers_that_start_seconds_apart_counts_what_each_has_done(
    storage: LocalFolderStorage,
) -> None:
    modal = FewContainers(storage, Clock(), [0, 20, 40, 60], seconds_a_frame=2.0)
    four_workers = replace(TEN_WORKERS, max_workers=4)

    *_, with_the_later_start = render(modal, four_workers)

    assert with_the_later_start.cost == pytest.approx(
        what_the_count_ends_at(modal, four_workers), rel=0.02
    )


@pytest.mark.parametrize(("chunk_size", "frames"), [(1, 1), (2, 2), (3, 3), (8, 3)])
def test_job_has_its_estimate_whatever_the_size_of_its_chunks(
    storage: LocalFolderStorage, chunk_size: int, frames: int
) -> None:
    modal = FewContainers(storage, Clock(), [0] * 4, seconds_a_frame=30.0)
    four_workers = replace(
        TEN_WORKERS, frame_end=48, max_workers=4, chunk_size=chunk_size
    )

    estimates = render(modal, four_workers)

    assert {estimate.frames for estimate in estimates} == {frames}
    assert estimates[-1].cost == pytest.approx(
        what_the_count_ends_at(modal, four_workers), rel=0.05
    )
    assert sorted(modal.stored) == list(range(1, 49))


@pytest.mark.parametrize(
    ("first", "last", "chunks", "told_by"),
    [(37, 37, 1, 1), (37, 38, 1, 2), (37, 43, 1, 3), (37, 60, 4, 3)],
    ids=["one frame", "two frames", "a chunk of seven", "24 frames on four workers"],
)
def test_job_of_some_frames_of_a_scene_renders_those_and_has_its_estimate(
    storage: LocalFolderStorage, first: int, last: int, chunks: int, told_by: int
) -> None:
    modal = FewContainers(storage, Clock(), [0] * 4, seconds_a_frame=30.0)
    some_frames = replace(
        TEN_WORKERS,
        frame_start=first,
        frame_end=last,
        max_workers=4,
        chunk_size=None,
        max_cost=1.0,
    )

    estimates = render(modal, some_frames)

    assert len(modal.calls) == len(some_frames.chunks()) == chunks
    assert sorted(modal.stored) == list(range(first, last + 1))
    assert [estimate.frames for estimate in estimates] == [told_by]
    assert estimates[-1].cost == pytest.approx(
        what_the_count_ends_at(modal, some_frames), rel=0.05
    )


def test_job_of_one_frame_that_costs_more_than_its_limit_is_stopped_at_the_limit(
    storage: LocalFolderStorage,
) -> None:
    clock = Clock()
    modal = FewContainers(storage, clock, [0] * 4, seconds_a_frame=3000.0)
    a_still = replace(
        TEN_WORKERS,
        frame_start=37,
        frame_end=37,
        max_workers=4,
        chunk_size=None,
        max_cost=1.0,
    )
    assert 3000.0 * modal_app.worker_second(GPU) > 1.0

    with pytest.raises(JobFailedError) as failed:
        render(modal, a_still)

    assert str(failed.value).startswith(
        "The job reached its cost limit of $1.00, and its workers were stopped."
    )
    assert len(modal.calls) == 1
    assert modal.stored == {}
    assert clock.now * modal_app.worker_second(GPU) < 1.0


def test_estimate_from_chunks_of_one_frame_takes_what_a_later_chunk_took_for_those_to_come(
    storage: LocalFolderStorage,
) -> None:
    modal = FewContainers(
        storage, Clock(), [0] * 4, seconds_a_frame=30.0, start_of_a_later_chunk=2.0
    )
    chunks_of_one = replace(TEN_WORKERS, frame_end=48, max_workers=4, chunk_size=1)
    price = modal_app.worker_second(GPU)

    at_first, *_, with_a_later_chunk = render(modal, chunks_of_one)

    of_its_process = modal_app.JOB_SECOND
    twelve_rounds_as_the_first = 12 * (BLENDER_STARTS + 30.0)
    one_round_and_eleven_later_ones = (BLENDER_STARTS + 30.0) + 11 * (2.0 + 30.0)
    as_the_first_frame = (
        48 * (BLENDER_STARTS + 30.0) * price
        + twelve_rounds_as_the_first * of_its_process
    )
    as_the_later_ones = (
        4 * (BLENDER_STARTS + 30.0) + 44 * (2.0 + 30.0)
    ) * price + one_round_and_eleven_later_ones * of_its_process
    assert at_first.cost == pytest.approx(as_the_first_frame, rel=0.05)
    assert with_a_later_chunk.cost == pytest.approx(as_the_later_ones, rel=0.05)
    assert with_a_later_chunk.cost == pytest.approx(
        what_the_count_ends_at(modal, chunks_of_one), rel=0.05
    )
    assert at_first.cost > 1.15 * with_a_later_chunk.cost


def test_estimate_from_a_chunk_of_one_frame_stops_no_job_before_a_later_chunk_has_told(
    storage: LocalFolderStorage,
) -> None:
    clock = Clock()
    modal = FewContainers(storage, clock, [0] * 4, seconds_a_frame=30.0)
    price = modal_app.worker_second(GPU)
    forty_eight_chunks = replace(
        TEN_WORKERS, frame_end=48, max_workers=4, chunk_size=1, max_cost=1.0
    )
    every_frame_with_its_start = 48 * (BLENDER_STARTS + 30.0) * price
    assert every_frame_with_its_start > 1.0

    with pytest.raises(JobFailedError) as failed:
        render(modal, forty_eight_chunks)

    assert str(failed.value).startswith(
        "The first frame took 40 seconds on workers with the GPU RTX-PRO-6000. At "
        "that rate the whole job costs about $1."
    )
    the_first_frames = BLENDER_STARTS + 30.0
    the_frames_of_the_chunks_after_them = 2 * the_first_frames
    assert clock.now == pytest.approx(the_frames_of_the_chunks_after_them, abs=10)
    assert len(modal.stored) == 8


def test_heavy_job_with_chunks_of_one_frame_stays_with_one_worker_until_a_later_chunk_tells(
    storage: LocalFolderStorage,
) -> None:
    clock = Clock()
    modal = FewContainers(storage, clock, [0] * 4, seconds_a_frame=200.0)
    at_the_defaults = replace(TEN_WORKERS, max_workers=4, chunk_size=1, max_cost=1.0)

    with pytest.raises(JobFailedError) as failed:
        render(modal, at_the_defaults)

    assert str(failed.value).startswith(
        "The first frame took 210 seconds on workers with the GPU RTX-PRO-6000. At "
        "that rate the whole job costs about $2"
    )
    kept, *taken_back, again, one_more = modal.calls
    assert [call.cancelled for call in taken_back] == [True] * 3
    assert again.chunk == taken_back[0].chunk
    assert again.container == kept.container
    assert again.called == pytest.approx(kept.ended, abs=1)
    assert sorted(modal.stored) == [1, 2]
    two_frames_one_after_the_other = 2 * (BLENDER_STARTS + 200.0)
    assert clock.now == pytest.approx(two_frames_one_after_the_other, abs=5)
    assert one_more.rendered == 0


def test_start_a_container_wrote_for_a_cancelled_call_is_not_the_start_of_the_next_call(
    storage: LocalFolderStorage,
) -> None:
    clock = Clock()
    modal = FewContainers(
        storage,
        clock,
        [0],
        seconds_a_frame=2.0,
        chunks_of_each=1,
        blender_starts=100.0,
        taken_after_a_cancel=12.0,
    )
    two_workers = replace(TEN_WORKERS, frame_end=16, max_workers=2, max_cost=0.36)

    with pytest.raises(JobFailedError) as failed:
        render(modal, two_workers, start_minutes=1)

    kept, cancelled, again = modal.calls
    assert cancelled.cancelled and cancelled.taken is None
    assert again.chunk == cancelled.chunk and again.called > cancelled.called + 12
    assert call_named(storage, JOB_ID, again.chunk) == cancelled.object_id
    assert again.taken is None
    assert str(failed.value).startswith(
        "The worker for frames 9 to 16 never started: no worker took the chunk, "
        "and for 1 minutes no worker of the job rendered, so the job was stopped."
    )
    assert clock.now == pytest.approx(kept.ended + 60, abs=4)


def with_a_second_container_after_150_seconds(
    storage: LocalFolderStorage, taken_after_a_cancel: float | None
) -> tuple[FewContainers, list[Estimate]]:
    modal = FewContainers(
        storage,
        Clock(),
        [0, 150],
        seconds_a_frame=2.0,
        chunks_of_each=1,
        blender_starts=100.0,
        taken_after_a_cancel=taken_after_a_cancel,
    )
    two_workers = replace(TEN_WORKERS, frame_end=16, max_workers=2, max_cost=0.36)
    return modal, render(modal, two_workers)


def test_container_that_takes_a_cancelled_call_is_stopped_and_counted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    quiet, without = with_a_second_container_after_150_seconds(
        LocalFolderStorage(tmp_path / "no container comes late"), None
    )
    modal, estimates = with_a_second_container_after_150_seconds(
        LocalFolderStorage(tmp_path / "one comes late"), 12.0
    )

    _, cancelled, again = modal.calls
    assert cancelled.cancelled and cancelled.container == CAME_LATE
    assert CAME_LATE in modal.gone and CAME_LATE not in quiet.gone
    assert again.container == "container 1"
    assert sorted(modal.stored) == sorted(quiet.stored) == list(range(1, 17))
    counted = estimates[-1].cost - without[-1].cost
    assert counted == pytest.approx(
        TAKEN_LATE_SECONDS * modal_app.worker_second(GPU), abs=0.0005
    )
    assert TAKEN_LATE_SECONDS == 40
    assert (
        "a container came for a call after it was ended, is stopped, and is "
        f"counted as one that rendered nothing: {cancelled.container}"
    ) in capsys.readouterr().out


def test_chunk_that_waits_for_a_container_costs_nothing(
    storage: LocalFolderStorage,
) -> None:
    modal = FewContainers(storage, Clock(), [0], seconds_a_frame=10.0)
    one_dollar = replace(TEN_WORKERS, frame_end=80, max_cost=1.0, max_workers=10)

    estimates = render(modal, one_dollar, start_minutes=1)

    ten_chunks_one_after_the_other = 10 * (BLENDER_STARTS + 8 * 10.0)
    assert modal.calls[-1].ended == pytest.approx(
        ten_chunks_one_after_the_other, abs=30
    )
    ten_workers_all_that_time = 10 * 900 * modal_app.worker_second(GPU)
    assert ten_workers_all_that_time > 1.0 > estimates[-1].cost
    assert sorted(modal.stored) == list(range(1, 81))


FIFTY_WORKERS = replace(
    TEN_WORKERS, frame_end=400, chunk_size=8, max_workers=50, max_cost=50.0
)


class Counted(CostMeter):
    """A cost meter that keeps how many workers it was told to count each round."""

    workers_counted: list[int]

    def count(self, workers: int, *more: Any) -> None:
        self.workers_counted.append(workers)
        super().count(workers, *more)


@pytest.fixture
def workers_counted(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    counted: list[int] = []
    monkeypatch.setattr(Counted, "workers_counted", counted, raising=False)
    monkeypatch.setattr(modal_app, "CostMeter", Counted)
    return counted


def test_job_on_fifty_workers_counts_fifty_and_costs_what_they_and_their_starts_cost(
    storage: LocalFolderStorage, workers_counted: list[int]
) -> None:
    modal = FewContainers(storage, Clock(), [0] * 50, seconds_a_frame=10.0)

    estimates = render(modal, FIFTY_WORKERS)

    price = modal_app.worker_second(GPU)
    a_chunk = BLENDER_STARTS + 8 * 10.0
    fifty_chunks = 50 * (a_chunk * price + STOPPED_SECONDS * price)
    assert len(FIFTY_WORKERS.chunks()) == 50
    assert max(workers_counted) == 50
    assert sorted(modal.stored) == list(range(1, 401))
    assert estimates[-1].cost == pytest.approx(fifty_chunks, rel=0.1)
    assert a_chunk < estimates[-1].seconds < a_chunk + 40


def test_job_on_fifty_workers_is_stopped_when_they_have_cost_its_limit(
    storage: LocalFolderStorage, workers_counted: list[int]
) -> None:
    modal = FewContainers(storage, Clock(), [0] * 50, seconds_a_frame=10_000.0)
    price = modal_app.worker_second(GPU)
    held = 50 * STOPPED_SECONDS * price
    spent_in_a_minute = replace(FIFTY_WORKERS, max_cost=3.0)

    with pytest.raises(JobFailedError, match=r"reached its cost limit of \$3\.00"):
        render(modal, spent_in_a_minute)

    seconds_of_fifty = (3.0 - held) / (50 * price + modal_app.JOB_SECOND)
    assert seconds_of_fifty < SECONDS_WITH_ALL_WORKERS
    assert modal.clock.now == pytest.approx(seconds_of_fifty, abs=3)
    assert set(workers_counted) == {0, 50}
    assert modal.stored == {}


def test_job_on_fifty_workers_with_no_frame_after_a_minute_goes_on_with_one(
    storage: LocalFolderStorage, workers_counted: list[int]
) -> None:
    modal = FewContainers(storage, Clock(), [0] * 50, seconds_a_frame=10_000.0)
    price = modal_app.worker_second(GPU)
    four_dollars = replace(FIFTY_WORKERS, max_cost=4.0)

    with pytest.raises(JobFailedError, match=r"reached its cost limit of \$4\.00"):
        render(modal, four_dollars)

    after_a_minute_of_fifty = 50 * (STOPPED_SECONDS + 60) * price
    one_worker_on = (4.0 - after_a_minute_of_fifty) / (price + modal_app.JOB_SECOND)
    assert after_a_minute_of_fifty == pytest.approx(3.42, abs=0.01)
    assert after_a_minute_of_fifty > share_with_all_workers(50) * 4.0
    assert modal.clock.now == pytest.approx(60 + one_worker_on, rel=0.05)
    assert (workers_counted[59], workers_counted[-1]) == (50, 1)


def test_job_on_fifty_workers_whose_estimate_is_above_its_limit_is_stopped_there(
    storage: LocalFolderStorage,
) -> None:
    modal = FewContainers(storage, Clock(), [0] * 50, seconds_a_frame=30.0)
    three_minutes_of_fifty = 50 * 180 * modal_app.worker_second(GPU)
    too_low = replace(FIFTY_WORKERS, max_cost=round(three_minutes_of_fifty, 2))

    with pytest.raises(JobFailedError) as stopped:
        render(modal, too_low)

    assert str(stopped.value).startswith("The first 3 frames took 30 seconds each on ")
    assert "which is above its cost limit" in str(stopped.value)
    assert modal.clock.now < 180
