import heapq
import json
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType

from berd.backends.cost_limit import (
    LEFT_ALONE_SECONDS,
    RAISE_THE_LIMIT,
    about,
    dollars,
    outside_chunks,
)
from berd.backends.job_gpus import in_words
from berd.backends.job_process import JobFailedError
from berd.core.job import (
    Chunk,
    Estimate,
    JobSpec,
    first_frame_key,
    first_frames_prefix,
    frame_key,
    frame_times_key,
    frame_times_prefix,
    frames_prefix,
    video_seconds,
)
from berd.core.storage import ObjectNotFoundError, Storage

TEST_FRAMES = 3
SHARE_WITH_ALL_WORKERS = 0.25
LEFT_FOR_ONE_WORKER = 12
SECONDS_WITH_ALL_WORKERS = 60.0
OF_A_CHUNK = re.compile(r"frames_(\d+)_(\d+)\.json")
WRITTEN_AFTER = "written_after"
STORED_WITHIN = "stored_within"
CALL = "call"


def keep_frame_times(
    storage: Storage,
    job_id: str,
    chunk: Chunk,
    written_after: Sequence[float],
    stored_within: float = 0.0,
    call: str | None = None,
) -> None:
    """Keeps when a chunk's first frames were written, and the longest one waited to be stored."""
    storage.put_all(
        frame_times_to_keep(job_id, chunk, written_after, stored_within, call)
    )


def frame_times_to_keep(
    job_id: str,
    chunk: Chunk,
    written_after: Sequence[float],
    stored_within: float = 0.0,
    call: str | None = None,
) -> dict[str, bytes]:
    """What `keep_frame_times` stores, as the object it is, for a write that takes it along.

    `call` is the call of the worker that tells, where it knows it.
    """
    told: dict[str, object] = {
        WRITTEN_AFTER: [round(seconds, 3) for seconds in written_after],
        STORED_WITHIN: round(stored_within, 3),
    }
    if call:
        told[CALL] = call
    return {frame_times_key(job_id, chunk): json.dumps(told).encode()}


def told_by_its_call(
    storage: Storage, key: str
) -> tuple[list[float], float, str | None] | None:
    """The frame times a chunk kept, its wait for storage, and the call its worker named.

    The wait is 0 where it kept none, and the call None where it named none.
    """
    try:
        told = json.loads(storage.get(key))
    except (ValueError, ObjectNotFoundError):
        return None
    times, within, call = told, 0.0, None
    if isinstance(told, dict):
        times, within = told.get(WRITTEN_AFTER), told.get(STORED_WITHIN, 0.0)
        call = told.get(CALL)
    if (
        isinstance(times, list)
        and times
        and all(type(seconds) in (int, float) for seconds in [*times, within])
    ):
        return times, max(0.0, within), call if isinstance(call, str) else None
    return None


def told_in(storage: Storage, key: str) -> tuple[list[float], float] | None:
    """The frame times a chunk kept and its wait for storage, which is 0 where it kept none."""
    told = told_by_its_call(storage, key)
    return told[:2] if told else None


def frame_times_in(storage: Storage, key: str) -> list[float] | None:
    told = told_in(storage, key)
    return told[0] if told else None


def longest_write(storage: Storage, job_id: str) -> float:
    """The longest any chunk of a job has told that a frame waited from written to stored."""
    told = (
        told_in(storage, stored.key)
        for stored in storage.list(frame_times_prefix(job_id))
    )
    return max((found[1] for found in told if found), default=0.0)


def frame_times_of_chunks(
    storage: Storage, job_id: str, chunks: Collection[Chunk]
) -> dict[Chunk, tuple[list[float], str | None]]:
    """What each of these chunks told of its first frames, with the call its worker named.

    Only these chunks are read, and one that has told nothing is not there.
    """
    prefix = frame_times_prefix(job_id)
    told: dict[Chunk, tuple[list[float], str | None]] = {}
    for stored in storage.list(prefix):
        frames = OF_A_CHUNK.fullmatch(stored.key.removeprefix(prefix))
        chunk = Chunk(int(frames[1]), int(frames[2])) if frames else None
        if chunk not in chunks:
            continue
        found = told_by_its_call(storage, stored.key)
        if found:
            told[chunk] = (found[0], found[2])
    return told


def first_frame_to_keep(
    job_id: str, chunk: Chunk, written_after: float, call: str | None = None
) -> dict[str, bytes]:
    """What a worker stores when its first frame is written: after how many seconds, and its call."""
    told: dict[str, object] = {WRITTEN_AFTER: round(written_after, 3)}
    if call:
        told[CALL] = call
    return {first_frame_key(job_id, chunk): json.dumps(told).encode()}


def first_frames_of_chunks(
    storage: Storage, job_id: str, chunks: Collection[Chunk]
) -> dict[Chunk, tuple[float, str | None]]:
    """After how many seconds the first frame of each of these chunks was written, with the call named.

    Only these chunks are read, and one whose worker has told none is not there.
    """
    prefix = first_frames_prefix(job_id)
    told: dict[Chunk, tuple[float, str | None]] = {}
    for stored in storage.list(prefix):
        frames = OF_A_CHUNK.fullmatch(stored.key.removeprefix(prefix))
        chunk = Chunk(int(frames[1]), int(frames[2])) if frames else None
        if chunk not in chunks:
            continue
        try:
            found = json.loads(storage.get(stored.key))
        except (ValueError, ObjectNotFoundError):
            continue
        after = found.get(WRITTEN_AFTER) if isinstance(found, dict) else None
        if type(after) in (int, float) and after > 0:
            call = found.get(CALL)
            told[chunk] = (after, call if isinstance(call, str) else None)
    return told


def as_told_from_a_first_frame(
    written_after: float, stored_after: Sequence[float]
) -> list[float] | None:
    """Frame times for a card of which only a first frame is known, or None where it tells nothing.

    The first frame of a worker has its start in it. The start is taken to be
    what the chunk of `stored_after` measured, on another card, and the rest
    of the time is the frame. A first frame that came sooner than that start
    tells nothing.
    """
    start = start_of_a_chunk(stored_after)
    a_frame = written_after - start
    if a_frame <= 0:
        return None
    return [start + a_frame, start + 2 * a_frame]


def first_frame_times(storage: Storage, job_id: str) -> list[float] | None:
    for stored in storage.list(frame_times_prefix(job_id)):
        times = frame_times_in(storage, stored.key)
        if times:
            return times
    return None


def has_a_frame(storage: Storage, job_id: str, chunks: Collection[Chunk]) -> bool:
    """Whether storage holds a frame of one of these chunks."""
    stored = {held.key for held in storage.list(frames_prefix(job_id))}
    return any(
        frame_key(job_id, frame) in stored for chunk in chunks for frame in chunk.frames
    )


def share_with_all_workers(at_work: int) -> float:
    """The share of its limit a job may spend on all its workers with no frame stored.

    A quarter, for up to four workers. For more it is the share at which what
    is left of the limit is twelve times what each worker has had, as it is for
    four: one worker then has as long to its three frames as it has there, and
    many workers are not stopped before a first frame can come.
    """
    return max(SHARE_WITH_ALL_WORKERS, at_work / (at_work + LEFT_FOR_ONE_WORKER))


def frames_to_tell(chunk: Chunk) -> int:
    """After how many frames a chunk tells its frame times: three, or all it has."""
    return min(TEST_FRAMES, len(chunk.frames))


def tells_when_it_ends(chunk: Chunk) -> bool:
    """Whether a chunk tells its frame times only with its last frame, and has a frame before that one."""
    return 1 < len(chunk.frames) == frames_to_tell(chunk)


def seconds_a_frame(stored_after: Sequence[float]) -> float:
    """The time between the frames a chunk told.

    A chunk of one frame cannot tell its start from its frame, so its one time
    is taken for the frame, start and all.
    """
    if len(stored_after) == 1:
        return stored_after[0]
    return (stored_after[-1] - stored_after[0]) / (len(stored_after) - 1)


def start_of_a_chunk(stored_after: Sequence[float]) -> float:
    """What a chunk took before its first frame beyond the time of a frame."""
    return max(0.0, stored_after[0] - seconds_a_frame(stored_after))


def start_of_a_later_chunk(
    storage: Storage,
    job_id: str,
    later: Collection[Chunk],
    first: Sequence[float] = (),
) -> float | None:
    """The start of one of these chunks, once one of them has written its frame times.

    `first` is what the first chunk told. A later chunk of one frame is held
    against its time of a frame: where that one time was a frame with the start
    of a new container, a later chunk takes less, and its start is below zero.
    """
    prefix = frame_times_prefix(job_id)
    for stored in storage.list(prefix):
        frames = OF_A_CHUNK.fullmatch(stored.key.removeprefix(prefix))
        if frames and Chunk(int(frames[1]), int(frames[2])) in later:
            times = frame_times_in(storage, stored.key)
            if times and len(times) == 1 and first:
                return times[0] - seconds_a_frame(first)
            if times:
                return start_of_a_chunk(times)
    return None


@dataclass(frozen=True)
class AtWork:
    """A worker that renders a chunk: how long until it has rendered it, and what a frame takes it.

    `a_second` is what a second of the worker costs, where that is asked for.
    """

    ends_in: float
    seconds_a_frame: float
    a_second: float = 0.0


def free_for_good(
    at_work: Sequence[Sequence[AtWork]],
    waiting: Sequence[int],
    start: float = 0.0,
    write: float = 0.0,
) -> list[tuple[float, float]]:
    """In how many seconds each worker at work has rendered its last chunk, and what its second costs.

    `at_work` has, for each chunk that renders, the workers that render it. A
    chunk ends when the first of them has rendered it, and all of them are
    free then.

    `waiting` is the frames of each chunk no worker has, in the order the
    chunks go out. Each goes to the worker that is free first, which is what
    Modal does with a call that waits: it takes `start` before its first
    frame, its frames at that worker's time of a frame, and `write` after its
    last. A worker the job asked for and has no container for renders nothing
    here.
    """
    free_in: list[tuple[float, int, float, float]] = []
    for workers in at_work:
        ends_in = min(worker.ends_in for worker in workers)
        for worker in workers:
            free_in.append(
                (ends_in, len(free_in), worker.seconds_a_frame, worker.a_second)
            )
    if not free_in:
        return []
    heapq.heapify(free_in)
    for frames in waiting:
        at, worker, a_frame, a_second = heapq.heappop(free_in)
        ends = at + start + frames * a_frame + write
        heapq.heappush(free_in, (ends, worker, a_frame, a_second))
    return [(at, a_second) for at, _, _, a_second in free_in]


def seconds_to_the_last_chunk(
    at_work: Sequence[Sequence[AtWork]],
    waiting: Sequence[int],
    start: float = 0.0,
    write: float = 0.0,
) -> float:
    """How long until the last chunk of a job ends, on the workers that are at work."""
    free = free_for_good(at_work, waiting, start, write)
    return max((at for at, _ in free), default=0.0)


@dataclass(frozen=True)
class Renders:
    """A chunk that renders: for each worker that has it, the seconds since it started and its card."""

    chunk: Chunk
    workers: Sequence[tuple[float, str | None]]


def seconds_until_the_end(
    frames: int,
    stored_after: Sequence[float],
    rendering: Sequence[Renders],
    again: Sequence[Chunk] = (),
    waiting: Sequence[Chunk] = (),
    later_start: float = 0.0,
    write: float = 0.0,
    told_by_card: Mapping[str | None, Sequence[float]] = MappingProxyType({}),
) -> float | None:
    """How long a job of so many frames still takes on the workers it has, or None where none renders.

    `rendering` is the chunks that render, `again` those that were taken from
    their workers and start again now, each on a worker of its own in a new
    container, and `waiting` those no worker has, in the order they go out.
    `stored_after` is what the first chunk told of its frames and
    `told_by_card` what a chunk told on each card: a worker with a card none
    of whose chunks has told is taken to render as the first chunk did.
    """
    at_work = workers_at_work(stored_after, rendering, again, write, told_by_card)
    if not at_work:
        return None
    to_the_last_chunk = seconds_to_the_last_chunk(
        at_work, [len(chunk.frames) for chunk in waiting], later_start, write
    )
    return to_the_last_chunk + video_seconds(frames)


def workers_at_work(
    stored_after: Sequence[float],
    rendering: Sequence[Renders],
    again: Sequence[Chunk] = (),
    write: float = 0.0,
    told_by_card: Mapping[str | None, Sequence[float]] = MappingProxyType({}),
    a_second_by_card: Mapping[str | None, float] = MappingProxyType({}),
    a_second: float = 0.0,
) -> list[list[AtWork]]:
    """The workers of each chunk that renders or starts again now. None of them where no chunk renders.

    A worker costs what its card costs a second by `a_second_by_card`, and
    `a_second` where its card is not there, as for a chunk that starts again.
    """

    def renders(chunk: Chunk, since: float, card: str | None) -> AtWork:
        told = told_by_card.get(card, stored_after)
        a_frame = seconds_a_frame(told)
        whole = start_of_a_chunk(told) + len(chunk.frames) * a_frame + write
        costs = a_second_by_card.get(card, a_second)
        return AtWork(max(0.0, whole - since), a_frame, costs)

    at_work = [
        [renders(out.chunk, since, card) for since, card in out.workers]
        for out in rendering
        if out.workers
    ]
    if not at_work:
        return []
    return at_work + [[renders(chunk, 0.0, None)] for chunk in again]


def cost_by_card(
    spec: JobSpec,
    stored_after: Sequence[float],
    rendering: Sequence[Renders],
    told_by_card: Mapping[str | None, Sequence[float]],
    a_second_by_card: Mapping[str | None, float],
    worker_second: float,
    job_second: float,
    workers: int,
    spent: float = 0.0,
    containers: int = 0,
    again: Sequence[Chunk] = (),
    waiting: Sequence[Chunk] = (),
    later_start: float = 0.0,
    write: float = 0.0,
    seconds_outside: float = LEFT_ALONE_SECONDS,
) -> float | None:
    """What the whole job costs, with each worker at the time and the price of its card. None where no chunk renders.

    The work that is left is what `seconds_until_the_end` lays out: each chunk
    that renders on the worker it has, each chunk that waits on the worker
    that is free first, at that worker's time of a frame and its price. To it
    come what the job has cost so far, what is held for the start and the stay
    of each worker asked for whose container the count has not seen, and the
    job process.

    The job process is counted for the time the job lasts with all the workers
    it asked for, as in `estimate_from`: those it has not got are taken to be
    free now and to render as the first chunk did.
    """
    at_work = workers_at_work(
        stored_after,
        rendering,
        again,
        write,
        told_by_card,
        a_second_by_card,
        worker_second,
    )
    if not at_work:
        return None
    frames = [len(chunk.frames) for chunk in waiting]
    free = free_for_good(at_work, frames, later_start, write)
    of_the_workers = sum(at * a_second for at, a_second in free)
    asked_for = min(workers, len(spec.chunks()))
    not_there = max(0, asked_for - len(free))
    as_the_first = AtWork(0.0, seconds_a_frame(stored_after))
    with_all_asked_for = seconds_to_the_last_chunk(
        [*at_work, *[[as_the_first]] * not_there], frames, later_start, write
    ) + video_seconds(len(spec.frames))
    to_start = outside_chunks(
        max(0, asked_for - containers), worker_second, seconds_outside
    )
    return spent + to_start + of_the_workers + with_all_asked_for * job_second


def estimate_from(
    spec: JobSpec,
    stored_after: Sequence[float],
    elapsed: float,
    workers: int,
    worker_second: float,
    job_second: float,
    spent: float = 0.0,
    containers: int = 0,
    later_start: float = 0.0,
    write: float = 0.0,
    seconds_outside: float = LEFT_ALONE_SECONDS,
    at_work: float | None = None,
    to_start_again: int = 0,
    frames_left: int | None = None,
    rendering: Sequence[Renders] = (),
    again: Sequence[Chunk] = (),
    waiting: Sequence[Chunk] = (),
    told_by_card: Mapping[str | None, Sequence[float]] = MappingProxyType({}),
) -> Estimate:
    """The whole job, from the first frames of a chunk.

    What is left to render is the whole job less what its workers have done.
    `at_work` is that: the seconds the count has seen workers at work on
    chunks. A worker that waits for a container has done nothing, and one that
    started late has done less than the one whose frames these are. Where it
    is not told, every first chunk is taken to be as far as that one.

    `to_start_again` is how many chunks were taken from their workers until
    the job had its estimate: each starts again as that chunk started, in a
    container of its own, and what its worker had done is not in `at_work`.

    `rendering` is the chunks that render and `waiting` the chunks no worker
    has, in the order they go out. With them the seconds are when the last
    chunk ends on the workers the job has: a worker it asked for and has no
    container for is not counted, so the job is done sooner if more come.
    `again` is the chunks that were taken from their workers until the job had
    its estimate. Each is taken to start again now on a worker of its own, in
    a new container, as the cost takes it.

    The cost takes the job process for the time the job lasts with all the
    workers it asked for, whatever the seconds say: a job that has few of its
    workers when it is estimated is not stopped for the hours they would take
    alone, since more may come.
    `told_by_card` is the frame times a chunk told on each card. A worker with
    a card none of whose chunks has told is taken to render as the chunk of
    `stored_after` did. Where no chunk is told to render, the seconds are the
    work that is left shared among all the workers asked for.

    `frames_left` says how many frames are still to render where that is
    known: none, for a job whose chunks have all ended.
    """
    per_frame = seconds_a_frame(stored_after)
    start = start_of_a_chunk(stored_after)
    chunks = len(spec.chunks())
    at_once = min(workers, chunks)
    there = max(0, at_once - to_start_again)
    if at_work is None:
        at_work = there * (start + len(stored_after) * per_frame)
    if frames_left is None:
        whole = len(spec.frames) * per_frame + at_once * start
        of_the_first_chunks = max(0.0, whole - at_work, (at_once - there) * start)
    else:
        of_the_first_chunks = frames_left * per_frame
    work_left = max(
        0.0, of_the_first_chunks + (chunks - at_once) * later_start + chunks * write
    )
    with_all_asked_for = work_left / at_once + video_seconds(len(spec.frames))
    on_the_workers_it_has = seconds_until_the_end(
        len(spec.frames),
        stored_after,
        rendering,
        again,
        waiting,
        later_start,
        write,
        told_by_card,
    )
    left = (
        with_all_asked_for if on_the_workers_it_has is None else on_the_workers_it_has
    )
    to_start = outside_chunks(
        max(0, at_once - min(containers, there)), worker_second, seconds_outside
    )
    cost = (
        spent + to_start + work_left * worker_second + with_all_asked_for * job_second
    )
    return Estimate(
        seconds=round(elapsed + left),
        cost=round(cost, 4),
        frames=len(stored_after),
        seconds_per_frame=round(per_frame, 3),
    )


def told(seconds: float) -> str:
    """The seconds of a frame as a sentence says them: to three figures, two places at the most."""
    places = 0 if seconds >= 100 else 1 if seconds >= 10 else 2
    rounded = f"{round(seconds, places):.{places}f}"
    if "." in rounded:
        rounded = rounded.rstrip("0").rstrip(".")
    return "under 0.01" if rounded == "0" and seconds > 0 else rounded


def what_the_frames_took(estimate: Estimate, gpus: Sequence[str] = ()) -> str:
    """What the frames an estimate is made from took, as the start of a sentence."""
    on_a_gpu = f" on workers with {in_words(gpus)}" if gpus else ""
    took = (
        f"The first frame took {told(estimate.seconds_per_frame)} seconds"
        if estimate.frames == 1
        else f"The first {estimate.frames} frames took "
        f"{told(estimate.seconds_per_frame)} seconds each"
    )
    return f"{took}{on_a_gpu}"


def what_a_frame_took_by_card(
    told_by_card: Mapping[str | None, Sequence[float]],
) -> str:
    """What a frame took on each card that has told, as the start of a sentence."""
    each = [
        f"{told(seconds_a_frame(times))} seconds on workers with the GPU {card}"
        for card, times in told_by_card.items()
    ]
    *others, last = each
    took = f"{', '.join(others)} and {last}" if others else last
    return f"A frame took {took}"


def the_whole_costs(took: str, cost: float, at_most: bool = False) -> str:
    """The sentences of a job at its cost limit that say what the whole job costs, and at which rate.

    `at_most` is for a rate that is too high: the first frame of a worker,
    which has the start of the worker in it.
    """
    if at_most:
        return (
            f"{took}, with the start of its worker. At that rate the whole job "
            f"costs at most about {about(cost)}."
        )
    return f"{took}. At that rate the whole job costs about {about(cost)}."


def above_the_limit(
    estimate: Estimate, limit: float, gpus: Sequence[str] = ()
) -> JobFailedError:
    return JobFailedError(
        f"{what_the_frames_took(estimate, gpus)}. At that rate the whole job costs "
        f"about {about(estimate.cost)}, which is above its cost limit of "
        f"{dollars(limit)}, so the job was stopped. {RAISE_THE_LIMIT}"
    )


def above_the_limit_by_card(
    cost: float, limit: float, told_by_card: Mapping[str | None, Sequence[float]]
) -> JobFailedError:
    """The failure of a job whose cost, worked out from the frames of each card, is above its limit."""
    return JobFailedError(
        f"{what_a_frame_took_by_card(told_by_card)}. At that rate the whole job "
        f"costs about {about(cost)}, which is above its cost limit of "
        f"{dollars(limit)}, so the job was stopped. {RAISE_THE_LIMIT}"
    )
