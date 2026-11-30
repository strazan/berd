import json
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from berd.backends.base import job_status
from berd.backends.job_estimate import (
    TEST_FRAMES,
    above_the_limit,
    estimate_from,
    first_frame_times,
    frames_to_tell,
    has_a_frame,
    keep_frame_times,
    longest_write,
    seconds_a_frame,
    share_with_all_workers,
    start_of_a_chunk,
    start_of_a_later_chunk,
)
from berd.backends.job_process import open_job
from berd.core.job import (
    FEWEST_FRAMES_IN_A_CHUNK,
    VIDEO_SECONDS,
    VIDEO_SECONDS_A_FRAME,
    Chunk,
    Estimate,
    JobSpec,
    JobState,
    estimate_key,
    frame_key,
    frame_times_key,
    video_seconds,
)
from berd.core.local_storage import LocalFolderStorage

SPEC = JobSpec(
    snapshot_id="launch-20261127",
    blender_version="5.2.5",
    frame_start=11,
    frame_end=250,
    frame_rate=24,
)
JOB_ID = "5c07d2e9a1b4"


@pytest.fixture
def storage(tmp_path: Path) -> LocalFolderStorage:
    return LocalFolderStorage(tmp_path / "storage")


def test_whole_job_is_estimated_from_when_one_chunk_stored_its_first_three_frames() -> (
    None
):
    estimate = estimate_from(
        SPEC,
        stored_after=[30.0, 40.0, 50.0],
        elapsed=65.0,
        workers=4,
        worker_second=0.001,
        job_second=0.0001,
        spent=0.07,
    )

    ten_seconds_a_frame = 10.0
    frames_left = 240 - 4 * 3
    rendering = frames_left * ten_seconds_a_frame
    video = 5 + 240 * 0.03
    left = rendering / 4 + video
    start_and_stay_of_four_workers = 4 * 30 * 0.001
    cost = 0.07 + start_and_stay_of_four_workers + rendering * 0.001 + left * 0.0001
    assert estimate == Estimate(
        seconds=round(65 + left), cost=round(cost, 4), frames=3, seconds_per_frame=10.0
    )
    assert (estimate.seconds, estimate.cost) == (647, 2.5282)


def test_job_with_fewer_chunks_than_workers_is_estimated_on_as_many_as_it_has_chunks() -> (
    None
):
    two_chunks = replace(SPEC, frame_end=26)

    estimate = estimate_from(two_chunks, [5.0, 6.0, 7.0], 10.0, 10, 0.0, 0.0)

    assert estimate.seconds == round(10 + (16 - 2 * 3) * 1.0 / 2 + video_seconds(16))


def test_job_whose_first_chunks_hold_all_its_frames_has_nothing_left_but_them() -> None:
    one_chunk = replace(SPEC, frame_end=13)

    estimate = estimate_from(
        one_chunk, [5.0, 6.0, 7.0], 10.0, 4, 0.001, 0.0001, 0.02, containers=1
    )

    assert video_seconds(3) == 5.09
    assert (estimate.seconds, estimate.cost) == (15, 0.0205)


def test_job_that_went_on_with_one_worker_is_estimated_with_the_others_still_to_start() -> (
    None
):
    estimate = estimate_from(
        SPEC,
        stored_after=[30.0, 40.0, 50.0],
        elapsed=65.0,
        workers=4,
        worker_second=0.001,
        job_second=0.0001,
        spent=0.07,
        containers=4,
        to_start_again=3,
    )

    frames_left = 240 - 3
    three_start_as_the_first_did = 3 * (30.0 - 10.0)
    rendering = frames_left * 10.0 + three_start_as_the_first_did
    left = rendering / 4 + 5 + 240 * 0.03
    start_and_stay_of_three_workers = 3 * 30 * 0.001
    cost = 0.07 + start_and_stay_of_three_workers + rendering * 0.001 + left * 0.0001
    assert estimate == Estimate(
        seconds=round(65 + left), cost=round(cost, 4), frames=3, seconds_per_frame=10.0
    )
    assert (estimate.seconds, estimate.cost) == (685, 2.652)


def test_job_with_fewer_chunks_than_workers_has_no_more_to_start_again_than_it_has_chunks() -> (
    None
):
    two_chunks = replace(SPEC, frame_end=26)
    told = ([5.0, 6.0, 7.0], 10.0, 10, 0.001, 0.0)

    all_at_work = estimate_from(two_chunks, *told, containers=2)
    one = estimate_from(two_chunks, *told, containers=2, to_start_again=1)
    both = estimate_from(two_chunks, *told, containers=2, to_start_again=2)
    more_than_it_has = estimate_from(two_chunks, *told, containers=2, to_start_again=9)

    a_start_and_three_frames = 4.0 + 3 * 1.0
    assert one.cost == pytest.approx(
        all_at_work.cost + (a_start_and_three_frames + 30) * 0.001, abs=0.0001
    )
    assert both.cost == pytest.approx(
        all_at_work.cost + 2 * (a_start_and_three_frames + 30) * 0.001, abs=0.0001
    )
    assert more_than_it_has == both


def test_job_is_estimated_at_the_whole_of_it_less_what_its_workers_have_done() -> None:
    told = {
        "stored_after": [30.0, 40.0, 50.0],
        "elapsed": 65.0,
        "workers": 4,
        "worker_second": 0.001,
        "job_second": 0.0,
        "spent": 0.07,
        "containers": 4,
    }
    as_far_as_the_first = 4 * (20.0 + 3 * 10.0)

    not_told = estimate_from(SPEC, **told)
    all_as_far = estimate_from(SPEC, **told, at_work=as_far_as_the_first)
    two_wait_for_a_container = estimate_from(
        SPEC, **told, at_work=as_far_as_the_first / 2
    )
    two_started_a_frame_later = estimate_from(
        SPEC, **told, at_work=as_far_as_the_first - 2 * 10.0
    )
    nothing_seen = estimate_from(SPEC, **told, at_work=0.0)

    assert all_as_far == not_told
    two_starts_and_six_frames = 2 * (20.0 + 3 * 10.0) * 0.001
    assert two_wait_for_a_container.cost == pytest.approx(
        not_told.cost + two_starts_and_six_frames
    )
    assert two_started_a_frame_later.cost == pytest.approx(not_told.cost + 0.02)
    the_whole_job = (240 * 10.0 + 4 * 20.0) * 0.001
    assert nothing_seen.cost == pytest.approx(0.07 + the_whole_job)


def test_workers_that_have_done_more_than_the_whole_job_leave_nothing_to_render() -> (
    None
):
    one_chunk = replace(SPEC, frame_end=13)

    estimate = estimate_from(
        one_chunk, [5.0, 6.0, 7.0], 10.0, 4, 0.001, 0.0, 0.02, 1, at_work=500.0
    )

    assert estimate.cost == 0.02


def test_chunks_that_start_again_are_counted_although_the_work_seen_covers_the_job() -> (
    None
):
    estimate = estimate_from(
        replace(SPEC, frame_end=26),
        [5.0, 6.0, 7.0],
        10.0,
        2,
        0.001,
        0.0,
        containers=2,
        at_work=500.0,
        to_start_again=1,
    )

    a_start, a_container = 4.0, 30
    assert estimate.cost == pytest.approx((a_start + a_container) * 0.001)


def test_job_whose_chunks_have_all_ended_is_estimated_at_what_it_cost_and_its_video() -> (
    None
):
    estimate = estimate_from(
        SPEC,
        stored_after=[30.0, 40.0, 50.0],
        elapsed=400.0,
        workers=4,
        worker_second=0.001,
        job_second=0.0001,
        spent=2.0,
        containers=4,
        later_start=20.0,
        write=3.0,
        frames_left=0,
    )

    the_video = 5 + 240 * 0.03
    what_ends_the_chunks = (30 - 4) * 20.0 + 30 * 3.0
    left = what_ends_the_chunks / 4 + the_video
    cost = 2.0 + what_ends_the_chunks * 0.001 + left * 0.0001
    assert estimate == Estimate(
        seconds=round(400 + left), cost=round(cost, 4), frames=3, seconds_per_frame=10.0
    )
    nothing_else = estimate_from(
        SPEC, [30.0, 40.0, 50.0], 400.0, 4, 0.001, 0.0001, 2.0, 4, frames_left=0
    )
    assert (nothing_else.seconds, nothing_else.cost) == (
        round(400 + the_video),
        round(2.0 + the_video * 0.0001, 4),
    )


@pytest.mark.parametrize(("frames", "after"), [(1, 1), (2, 2), (3, 3), (8, 3)])
def test_chunk_tells_its_frame_times_after_three_frames_or_all_it_has(
    frames: int, after: int
) -> None:
    assert frames_to_tell(Chunk(11, 10 + frames)) == after


def test_two_frames_of_a_chunk_tell_the_time_of_a_frame_and_the_start_as_three_do() -> (
    None
):
    two, three = [30.0, 40.0], [30.0, 40.0, 50.0]

    assert seconds_a_frame(two) == seconds_a_frame(three) == 10.0
    assert start_of_a_chunk(two) == start_of_a_chunk(three) == 20.0


def test_one_frame_of_a_chunk_is_taken_for_the_frame_with_its_start() -> None:
    assert seconds_a_frame([207.0]) == 207.0
    assert start_of_a_chunk([207.0]) == 0.0


def test_job_with_chunks_of_two_frames_is_estimated_from_the_two() -> None:
    chunks_of_two = replace(SPEC, chunk_size=2)
    told = {
        "elapsed": 45.0,
        "workers": 4,
        "worker_second": 0.001,
        "job_second": 0.0,
        "containers": 4,
    }

    from_two = estimate_from(chunks_of_two, [30.0, 40.0], **told)

    two_frames_of_each_of_four_workers = 4 * 2
    assert from_two.frames == 2
    assert from_two.seconds_per_frame == 10.0
    assert from_two.cost == pytest.approx(
        (240 - two_frames_of_each_of_four_workers) * 10.0 * 0.001
    )


def test_job_with_chunks_of_one_frame_is_estimated_at_the_first_frame_for_every_frame() -> (
    None
):
    chunks_of_one = replace(SPEC, frame_end=40, chunk_size=1)
    told = {
        "elapsed": 210.0,
        "workers": 4,
        "worker_second": 0.001,
        "job_second": 0.0,
        "containers": 4,
    }

    at_first = estimate_from(chunks_of_one, [207.0], **told)
    with_a_later_chunk = estimate_from(
        chunks_of_one, [207.0], **told, later_start=110.0 - 207.0
    )

    assert (at_first.frames, at_first.seconds_per_frame) == (1, 207.0)
    assert at_first.cost == pytest.approx((30 - 4) * 207.0 * 0.001)
    assert with_a_later_chunk.cost == pytest.approx((30 - 4) * 110.0 * 0.001)


def test_later_chunk_of_one_frame_is_held_against_the_frame_of_the_first_chunk(
    storage: LocalFolderStorage,
) -> None:
    first, later = Chunk(11, 11), Chunk(15, 15)
    keep_frame_times(storage, JOB_ID, first, [207.0])
    keep_frame_times(storage, JOB_ID, later, [110.0])

    assert start_of_a_later_chunk(storage, JOB_ID, [later], [207.0]) == -97.0
    assert start_of_a_later_chunk(storage, JOB_ID, [later], [30.0, 40.0, 50.0]) == 100.0
    assert start_of_a_later_chunk(storage, JOB_ID, [later]) == 0.0


def test_estimate_whose_later_chunks_take_less_than_nothing_leaves_nothing_to_render() -> (
    None
):
    estimate = estimate_from(
        replace(SPEC, frame_end=40, chunk_size=1),
        [207.0],
        210.0,
        4,
        0.001,
        0.0,
        spent=0.5,
        containers=4,
        later_start=-500.0,
    )

    assert estimate.cost == 0.5


def test_estimate_from_one_frame_says_so_when_it_stops_a_job() -> None:
    estimate = Estimate(seconds=600, cost=5.4, frames=1, seconds_per_frame=207.0)

    assert str(above_the_limit(estimate, 1.0, ["A10"])).startswith(
        "The first frame took 207 seconds on workers with the GPU A10. At that rate "
        "the whole job costs about $5.40, which is above its cost limit of $1.00"
    )
    two = Estimate(seconds=600, cost=5.4, frames=2, seconds_per_frame=102.0)
    assert str(above_the_limit(two, 1.0)).startswith(
        "The first 2 frames took 102 seconds each. At that rate"
    )


def test_storage_tells_whether_it_holds_a_frame_of_one_of_some_chunks(
    storage: LocalFolderStorage,
) -> None:
    first, second, third = Chunk(11, 18), Chunk(19, 26), Chunk(27, 34)
    assert not has_a_frame(storage, JOB_ID, [first, second, third])

    storage.put(frame_key(JOB_ID, 20), b"a frame")
    keep_frame_times(storage, JOB_ID, third, [5.0, 6.0, 7.0])
    storage.put(frame_key("another-job", 11), b"a frame")

    assert has_a_frame(storage, JOB_ID, [first, second])
    assert has_a_frame(storage, JOB_ID, [second])
    assert not has_a_frame(storage, JOB_ID, [first, third])
    assert not has_a_frame(storage, JOB_ID, [])


@pytest.mark.parametrize(
    ("frames", "seconds"), [(1, 5.03), (48, 6.44), (250, 12.5), (10_000, 305.0)]
)
def test_video_of_a_job_is_taken_to_need_five_seconds_and_some_for_each_frame(
    frames: int, seconds: float
) -> None:
    assert (VIDEO_SECONDS, VIDEO_SECONDS_A_FRAME) == (5.0, 0.03)
    assert video_seconds(frames) == pytest.approx(seconds)


def test_estimate_counts_the_video_in_its_seconds_and_at_the_price_of_the_job_process() -> (
    None
):
    forty_eight_frames = replace(SPEC, frame_start=1, frame_end=48)

    estimate = estimate_from(
        forty_eight_frames, [12.0, 14.0, 16.0], 20.0, 4, 0.001, 0.0001, containers=4
    )

    rendering = (48 - 4 * 3) * 2.0
    assert estimate.seconds == round(20 + rendering / 4 + 6.44)
    assert estimate.cost == round(
        rendering * 0.001 + (rendering / 4 + 6.44) * 0.0001, 4
    )


@pytest.mark.parametrize(
    ("counted", "still_to_count"), [(0, 4), (1, 3), (4, 0), (9, 0)]
)
def test_estimate_holds_the_start_and_stay_of_each_worker_the_count_has_not_seen(
    counted: int, still_to_count: int
) -> None:
    six_chunks = replace(SPEC, frame_start=1, frame_end=48)
    frames = ([12.0, 14.0, 16.0], 20.0)

    all_counted = estimate_from(six_chunks, *frames, 4, 0.001, 0.0001, 0.05, 4)
    estimate = estimate_from(six_chunks, *frames, 4, 0.001, 0.0001, 0.05, counted)

    assert estimate.cost == pytest.approx(
        all_counted.cost + still_to_count * 30 * 0.001
    )
    assert estimate.seconds == all_counted.seconds


def test_estimate_of_a_job_whose_containers_are_stopped_holds_15_seconds_for_each() -> (
    None
):
    six_chunks = replace(SPEC, frame_start=1, frame_end=48)
    frames = ([12.0, 14.0, 16.0], 20.0)

    all_counted = estimate_from(six_chunks, *frames, 4, 0.001, 0.0001, 0.05, 4)
    estimate = estimate_from(
        six_chunks, *frames, 4, 0.001, 0.0001, 0.05, 1, seconds_outside=15
    )

    assert estimate.cost == pytest.approx(all_counted.cost + 3 * 15 * 0.001)


def test_estimate_of_a_job_with_fewer_chunks_than_workers_holds_one_for_each_chunk() -> (
    None
):
    two_chunks = replace(SPEC, frame_start=1, frame_end=16)
    frames = ([12.0, 14.0, 16.0], 20.0)

    none_counted = estimate_from(two_chunks, *frames, 10, 0.001, 0.0001)
    both_counted = estimate_from(two_chunks, *frames, 10, 0.001, 0.0001, 0.0, 2)

    assert none_counted.cost == pytest.approx(both_counted.cost + 2 * 30 * 0.001)


def test_start_of_a_chunk_is_what_came_before_its_first_frame_beyond_one_frame() -> (
    None
):
    assert seconds_a_frame([30.0, 40.0, 50.0]) == 10
    assert start_of_a_chunk([30.0, 40.0, 50.0]) == 20
    assert start_of_a_chunk([12.434, 12.891, 13.467]) == pytest.approx(11.9175)
    assert start_of_a_chunk([0.2, 1.2, 2.2]) == 0


@pytest.mark.parametrize("later_start", [0.0, 2.5, 20.0])
def test_estimate_takes_each_chunk_after_the_first_of_a_worker_to_start_as_it_is_told(
    later_start: float,
) -> None:
    thirty_chunks_on_four_workers = (SPEC, [30.0, 40.0, 50.0], 65.0, 4, 0.001, 0.0001)

    starts_at_once = estimate_from(*thirty_chunks_on_four_workers)
    estimate = estimate_from(*thirty_chunks_on_four_workers, later_start=later_start)

    more = (30 - 4) * later_start
    assert estimate.cost == pytest.approx(
        starts_at_once.cost + more * 0.001 + more / 4 * 0.0001, abs=0.0001
    )
    assert estimate.seconds == pytest.approx(starts_at_once.seconds + more / 4, abs=1)


def test_start_of_a_later_chunk_is_read_from_the_frame_times_of_one_of_them(
    storage: LocalFolderStorage,
) -> None:
    first, second, third = Chunk(11, 18), Chunk(19, 26), Chunk(27, 34)
    keep_frame_times(storage, JOB_ID, first, [30.0, 40.0, 50.0])

    assert start_of_a_later_chunk(storage, JOB_ID, []) is None
    assert start_of_a_later_chunk(storage, JOB_ID, [second, third]) is None
    storage.put(frame_times_key(JOB_ID, second), b"not json")
    storage.put(f"jobs/{JOB_ID}/frame-times/something-else", b"[1, 2, 3]")
    assert start_of_a_later_chunk(storage, JOB_ID, [second, third]) is None
    keep_frame_times(storage, JOB_ID, third, [4.5, 6.0, 7.5])

    assert start_of_a_later_chunk(storage, JOB_ID, [second, third]) == 3
    assert start_of_a_later_chunk(storage, JOB_ID, [first]) == 20


@pytest.mark.parametrize("write", [0.0, 0.66, 3.0])
def test_estimate_counts_for_every_chunk_what_a_frame_waits_from_written_to_stored(
    write: float,
) -> None:
    thirty_chunks_on_four_workers = (SPEC, [30.0, 40.0, 50.0], 65.0, 4, 0.001, 0.0001)

    stored_at_once = estimate_from(*thirty_chunks_on_four_workers)
    estimate = estimate_from(*thirty_chunks_on_four_workers, write=write)

    more = 30 * write
    assert estimate.cost == pytest.approx(
        stored_at_once.cost + more * 0.001 + more / 4 * 0.0001, abs=0.0001
    )
    assert estimate.seconds == pytest.approx(stored_at_once.seconds + more / 4, abs=1)


def test_chunk_keeps_how_long_a_frame_waited_beside_its_frame_times(
    storage: LocalFolderStorage,
) -> None:
    first, second, third = Chunk(11, 18), Chunk(19, 26), Chunk(27, 34)
    assert longest_write(storage, JOB_ID) == 0

    keep_frame_times(storage, JOB_ID, first, [30.0, 40.0, 50.0], 0.6601)
    keep_frame_times(storage, JOB_ID, second, [3.0, 4.0, 5.0], 2.25)
    keep_frame_times(storage, JOB_ID, third, [3.0, 4.0, 5.0])

    assert json.loads(storage.get(frame_times_key(JOB_ID, first))) == {
        "written_after": [30.0, 40.0, 50.0],
        "stored_within": 0.66,
    }
    assert first_frame_times(storage, JOB_ID) == [30.0, 40.0, 50.0]
    assert longest_write(storage, JOB_ID) == 2.25
    assert start_of_a_later_chunk(storage, JOB_ID, [third]) == 2


@pytest.mark.parametrize(
    ("stored", "times", "write"),
    [
        (b"[3.0, 4.0, 5.0]", [3.0, 4.0, 5.0], 0.0),
        (b'{"written_after": [3.0, 4.0, 5.0]}', [3.0, 4.0, 5.0], 0.0),
        (b'{"written_after": [3, 4, 5], "stored_within": -1}', [3, 4, 5], 0.0),
        (b'{"written_after": [3, 4, 5], "stored_within": "long"}', None, 0.0),
        (b'{"stored_within": 2.0}', None, 0.0),
        (b'{"written_after": [3.0], "stored_within": 2.0}', [3.0], 2.0),
        (b'{"written_after": [], "stored_within": 2.0}', None, 0.0),
    ],
    ids=[
        "times-alone",
        "no-wait",
        "wait-below-none",
        "wait-not-a-number",
        "no-times",
        "one-time",
        "no-time",
    ],
)
def test_frame_times_of_a_worker_that_tells_no_wait_are_read_and_the_rest_passed_over(
    storage: LocalFolderStorage, stored: bytes, times: list[float] | None, write: float
) -> None:
    storage.put(frame_times_key(JOB_ID, Chunk(11, 18)), stored)

    assert first_frame_times(storage, JOB_ID) == times
    assert longest_write(storage, JOB_ID) == write


def test_estimate_above_the_limit_says_what_the_job_would_cost_and_how_to_go_on() -> (
    None
):
    estimate = Estimate(seconds=823, cost=3.1743, frames=3, seconds_per_frame=10.0)

    assert str(above_the_limit(estimate, 1.0)) == (
        "The first 3 frames took 10 seconds each. At that rate the whole job costs "
        "about $3.17, which is above its cost limit of $1.00, so the job was "
        "stopped. To render the whole job, submit the snapshot again with a "
        "higher limit: `berd submit --max-cost`, or BERD_MAX_COST."
    )


def test_estimate_above_the_limit_of_a_job_with_a_gpu_names_the_gpu() -> None:
    estimate = Estimate(seconds=823, cost=3.1743, frames=3, seconds_per_frame=2.7)

    assert str(above_the_limit(estimate, 1.0, ["RTX-PRO-6000"])).startswith(
        "The first 3 frames took 2.7 seconds each on workers with the GPU "
        "RTX-PRO-6000. At that rate the whole job costs about $3.17, which is "
        "above its cost limit of $1.00, so the job was stopped."
    )


def test_estimate_above_the_limit_names_each_card_the_workers_of_the_job_had() -> None:
    estimate = Estimate(seconds=823, cost=3.1743, frames=3, seconds_per_frame=2.7)

    assert str(above_the_limit(estimate, 1.0, ["RTX-PRO-6000", "A10"])).startswith(
        "The first 3 frames took 2.7 seconds each on workers with the GPUs "
        "RTX-PRO-6000 and A10. At that rate the whole job costs about $3.17, "
    )


def split_to_its_workers(frame_count: int, workers: int) -> JobSpec:
    return replace(
        SPEC,
        frame_start=1,
        frame_end=frame_count,
        chunk_size=None,
        max_workers=workers,
    )


def test_chunk_of_a_job_split_to_its_workers_tells_its_start_apart_from_its_frame() -> (
    None
):
    """With the two frames or more that an estimate takes the time between."""
    assert FEWEST_FRAMES_IN_A_CHUNK == 2

    for workers in range(1, 65):
        for frame_count in range(FEWEST_FRAMES_IN_A_CHUNK, 501):
            chunks = split_to_its_workers(frame_count, workers).chunks()

            assert min(frames_to_tell(chunk) for chunk in chunks) >= 2

    assert start_of_a_chunk([30.0, 40.0]) == 20.0
    assert start_of_a_chunk([30.0]) == 0.0


def test_job_split_to_its_workers_that_has_no_frame_at_the_look_costs_more_than_its_limit() -> (
    None
):
    """Each worker at work has had its part of the share, and a frame costs as much or more."""
    for workers in range(1, 65):
        for frame_count in range(1, 501):
            chunks = split_to_its_workers(frame_count, workers).chunks()
            out = min(workers, len(chunks))

            for at_work in range(1, out + 1):
                of_each_worker = share_with_all_workers(at_work) / at_work
                assert frame_count * of_each_worker >= 1 or out == 1, (
                    frame_count,
                    workers,
                    at_work,
                )


def test_job_split_to_its_workers_has_as_many_at_work_as_the_estimate_and_the_look_allow() -> (
    None
):
    for workers in range(2, 65):
        for frame_count in range(1, 501):
            out = len(split_to_its_workers(frame_count, workers).chunks())
            if out < workers:
                one_more = out + 1
                costs_its_limit = (
                    frame_count * share_with_all_workers(one_more) >= one_more
                )
                has_two_frames_each = frame_count >= FEWEST_FRAMES_IN_A_CHUNK * one_more

                assert not (costs_its_limit and has_two_frames_each), (
                    frame_count,
                    workers,
                )


def test_frame_times_a_worker_keeps_are_the_ones_the_job_process_finds(
    storage: LocalFolderStorage,
) -> None:
    assert TEST_FRAMES == 3
    assert first_frame_times(storage, JOB_ID) is None

    keep_frame_times(storage, JOB_ID, Chunk(19, 26), [30.01234, 40.5, 50.98765])

    assert frame_times_key(JOB_ID, Chunk(19, 26)) == (
        f"jobs/{JOB_ID}/frame-times/frames_0019_0026.json"
    )
    assert first_frame_times(storage, JOB_ID) == [30.012, 40.5, 50.988]


@pytest.mark.parametrize("stored", [b"", b"{}", b"[]", b'["a", "b"]', b"not json"])
def test_frame_times_that_cannot_be_read_are_passed_over_for_the_next(
    storage: LocalFolderStorage, stored: bytes
) -> None:
    storage.put(frame_times_key(JOB_ID, Chunk(11, 18)), stored)
    assert first_frame_times(storage, JOB_ID) is None

    keep_frame_times(storage, JOB_ID, Chunk(19, 26), [3.0, 4.0, 5.0])

    assert first_frame_times(storage, JOB_ID) == [3.0, 4.0, 5.0]


def test_estimate_survives_a_round_trip_through_estimate_json() -> None:
    estimate = Estimate(seconds=823, cost=3.1743, frames=3, seconds_per_frame=10.0)

    assert json.loads(estimate.to_json()) == {
        "seconds": 823,
        "cost": 3.1743,
        "frames": 3,
        "seconds_per_frame": 10.0,
    }
    assert Estimate.from_json(estimate.to_json()) == estimate
    assert Estimate.from_json(estimate.to_json().encode()) == estimate


def test_status_of_a_job_tells_its_estimate_once_there_is_one(
    storage: LocalFolderStorage,
) -> None:
    job_id = open_job(storage, SPEC)
    before = job_status(storage, job_id)
    estimate = Estimate(seconds=823, cost=3.1743, frames=3, seconds_per_frame=10.0)

    storage.put(estimate_key(job_id), estimate.to_json().encode())
    after = job_status(storage, job_id)

    assert (before.estimated_seconds, before.estimated_cost) == (None, None)
    assert (after.estimated_seconds, after.estimated_cost) == (823, 3.1743)
    assert after == before


def test_estimate_keeps_what_was_left_when_it_was_written_and_reads_more_than_it_knows() -> (
    None
):
    estimate = Estimate(
        seconds=823, cost=3.1743, frames=3, seconds_per_frame=10.0, left=758.4
    )

    assert json.loads(estimate.to_json()) == {
        "seconds": 823,
        "cost": 3.1743,
        "frames": 3,
        "seconds_per_frame": 10.0,
        "left": 758.4,
    }
    assert Estimate.from_json(estimate.to_json()).left == 758.4
    with_more = json.dumps(json.loads(estimate.to_json()) | {"of_a_later_berd": 1})
    assert Estimate.from_json(with_more) == estimate
    assert Estimate.from_json(with_more).left == 758.4


def test_status_of_a_job_that_renders_counts_on_from_what_its_estimate_left(
    storage: LocalFolderStorage,
) -> None:
    job_id = open_job(storage, SPEC)
    estimate = Estimate(
        seconds=823, cost=3.1743, frames=3, seconds_per_frame=10.0, left=758.4
    )
    storage.put(estimate_key(job_id), estimate.to_json().encode())
    (written,) = [stored.modified for stored in storage.list(estimate_key(job_id))]

    at_once = job_status(storage, job_id, written)
    a_minute_later = job_status(storage, job_id, written + timedelta(seconds=60))
    long_after = job_status(storage, job_id, written + timedelta(hours=1))

    assert at_once.seconds_left == 758
    assert a_minute_later.seconds_left == 698
    assert long_after.seconds_left == 0
    assert a_minute_later.state is JobState.RENDERING


def test_status_of_a_job_whose_estimate_does_not_say_what_was_left_is_as_before(
    storage: LocalFolderStorage,
) -> None:
    job_id = open_job(storage, SPEC)
    estimate = Estimate(seconds=823, cost=3.1743, frames=3, seconds_per_frame=10.0)
    storage.put(estimate_key(job_id), estimate.to_json().encode())

    status = job_status(storage, job_id)

    assert (status.estimated_seconds, status.seconds_left) == (823, None)


@pytest.mark.parametrize("stored", [b"", b"[]", b'{"seconds": 823}', b"not json"])
def test_estimate_that_cannot_be_read_is_left_out_of_the_status(
    storage: LocalFolderStorage, stored: bytes
) -> None:
    job_id = open_job(storage, SPEC)
    storage.put(estimate_key(job_id), stored)

    status = job_status(storage, job_id)

    assert (status.estimated_seconds, status.estimated_cost) == (None, None)


@pytest.mark.parametrize(
    ("seconds", "said"),
    [
        (133.976, "134"),
        (1004.38, "1004"),
        (1234567.8, "1234568"),
        (100.0, "100"),
        (99.96, "100"),
        (12.449, "12.4"),
        (12.0, "12"),
        (10.0, "10"),
        (9.996, "10"),
        (2.716, "2.72"),
        (0.5, "0.5"),
        (0.234, "0.23"),
        (0.007, "0.01"),
        (0.004, "under 0.01"),
        (0.0, "0"),
    ],
)
def test_stop_at_the_estimate_says_the_seconds_of_a_frame_to_three_figures(
    seconds: float, said: str
) -> None:
    estimate = Estimate(seconds=600, cost=5.4, frames=3, seconds_per_frame=seconds)
    one = Estimate(seconds=600, cost=5.4, frames=1, seconds_per_frame=seconds)

    assert str(above_the_limit(estimate, 1.0)).startswith(
        f"The first 3 frames took {said} seconds each. At that rate"
    )
    assert str(above_the_limit(one, 1.0)).startswith(
        f"The first frame took {said} seconds. At that rate"
    )
