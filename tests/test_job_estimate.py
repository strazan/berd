import json
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from berd.backends.base import job_status
from berd.backends.cost_limit import outside_chunks
from berd.backends.job_estimate import (
    TEST_FRAMES,
    AtWork,
    Renders,
    above_the_limit,
    above_the_limit_by_card,
    as_told_from_a_first_frame,
    cost_by_card,
    estimate_from,
    first_frame_times,
    first_frame_to_keep,
    first_frames_of_chunks,
    frame_times_of_chunks,
    frames_to_tell,
    free_for_good,
    has_a_frame,
    keep_frame_times,
    longest_write,
    seconds_a_frame,
    seconds_to_the_last_chunk,
    seconds_until_the_end,
    share_with_all_workers,
    start_of_a_chunk,
    start_of_a_later_chunk,
    the_whole_costs,
    what_a_frame_took_by_card,
    what_the_frames_took,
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
    first_frame_key,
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


def test_frame_times_of_chunks_are_read_with_the_call_each_worker_named(
    storage: LocalFolderStorage,
) -> None:
    first, second, third = Chunk(11, 18), Chunk(19, 26), Chunk(27, 34)
    keep_frame_times(storage, JOB_ID, first, [30.0, 40.0, 50.0], call="fc-1")
    storage.put(frame_times_key(JOB_ID, second), b"not json")
    storage.put(f"jobs/{JOB_ID}/frame-times/something-else", b"[1, 2, 3]")
    keep_frame_times(storage, JOB_ID, third, [4.5, 6.0, 7.5])

    assert frame_times_of_chunks(storage, JOB_ID, [first, second, third]) == {
        first: ([30.0, 40.0, 50.0], "fc-1"),
        third: ([4.5, 6.0, 7.5], None),
    }
    assert frame_times_of_chunks(storage, JOB_ID, [third]) == {
        third: ([4.5, 6.0, 7.5], None)
    }
    assert frame_times_of_chunks(storage, JOB_ID, []) == {}
    assert frame_times_of_chunks(storage, "another-job", [first]) == {}


def test_frame_times_of_a_chunk_that_is_not_asked_for_are_not_read(
    storage: LocalFolderStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = Chunk(11, 18), Chunk(19, 26)
    keep_frame_times(storage, JOB_ID, first, [30.0, 40.0, 50.0])
    keep_frame_times(storage, JOB_ID, second, [4.5, 6.0, 7.5])
    read: list[str] = []
    get = storage.get

    def reads(key: str) -> bytes:
        read.append(key)
        return get(key)

    monkeypatch.setattr(storage, "get", reads)

    frame_times_of_chunks(storage, JOB_ID, [second])

    assert read == [frame_times_key(JOB_ID, second)]


def test_frame_times_name_the_call_of_the_worker_that_tells_and_are_read_as_before(
    storage: LocalFolderStorage,
) -> None:
    chunk = Chunk(11, 18)
    keep_frame_times(storage, JOB_ID, chunk, [30.0, 40.0, 50.0], 0.5, call="fc-7")

    assert json.loads(storage.get(frame_times_key(JOB_ID, chunk))) == {
        "written_after": [30.0, 40.0, 50.0],
        "stored_within": 0.5,
        "call": "fc-7",
    }
    assert first_frame_times(storage, JOB_ID) == [30.0, 40.0, 50.0]
    assert longest_write(storage, JOB_ID) == 0.5


def test_call_that_is_no_text_is_no_call_of_the_frame_times(
    storage: LocalFolderStorage,
) -> None:
    chunk = Chunk(11, 18)
    told = {"written_after": [30.0, 40.0, 50.0], "call": ["fc-7"]}
    storage.put(frame_times_key(JOB_ID, chunk), json.dumps(told).encode())

    assert frame_times_of_chunks(storage, JOB_ID, [chunk]) == {
        chunk: ([30.0, 40.0, 50.0], None)
    }


def test_first_frame_a_worker_keeps_says_after_how_many_seconds_and_names_its_call() -> (
    None
):
    chunk = Chunk(11, 18)

    [(key, kept)] = first_frame_to_keep(JOB_ID, chunk, 101.7284, "fc-7").items()
    [(_, without_a_call)] = first_frame_to_keep(JOB_ID, chunk, 101.7284).items()

    assert key == first_frame_key(JOB_ID, chunk)
    assert key == f"jobs/{JOB_ID}/first-frames/frames_0011_0018.json"
    assert json.loads(kept) == {"written_after": 101.728, "call": "fc-7"}
    assert json.loads(without_a_call) == {"written_after": 101.728}


def test_first_frames_of_chunks_are_read_with_the_call_each_worker_named(
    storage: LocalFolderStorage,
) -> None:
    first, second, third, fourth = (Chunk(n, n + 1) for n in (1, 3, 5, 7))
    storage.put_all(first_frame_to_keep(JOB_ID, first, 101.7, "fc-1"))
    storage.put_all(first_frame_to_keep(JOB_ID, second, 41.6))
    storage.put(first_frame_key(JOB_ID, third), b"not json")
    storage.put(f"jobs/{JOB_ID}/first-frames/something-else", b'{"written_after": 1}')
    keep_frame_times(storage, JOB_ID, fourth, [30.0, 40.0], call="fc-4")
    all_four = [first, second, third, fourth]

    assert first_frames_of_chunks(storage, JOB_ID, all_four) == {
        first: (101.7, "fc-1"),
        second: (41.6, None),
    }
    assert first_frames_of_chunks(storage, JOB_ID, [second]) == {second: (41.6, None)}
    assert first_frames_of_chunks(storage, JOB_ID, []) == {}
    assert first_frames_of_chunks(storage, "another-job", all_four) == {}
    assert first_frame_times(storage, JOB_ID) == [30.0, 40.0]


@pytest.mark.parametrize(
    "stored",
    [
        b"[101.7]",
        b'{"written_after": "101.7"}',
        b'{"written_after": [101.7]}',
        b'{"written_after": 0}',
        b'{"written_after": -3.5}',
        b'{"written_after": true}',
        b'{"call": "fc-1"}',
    ],
)
def test_first_frame_that_is_no_number_of_seconds_above_none_is_not_read(
    storage: LocalFolderStorage, stored: bytes
) -> None:
    chunk = Chunk(1, 2)
    storage.put(first_frame_key(JOB_ID, chunk), stored)

    assert first_frames_of_chunks(storage, JOB_ID, [chunk]) == {}


def test_call_that_is_no_text_is_no_call_of_a_first_frame(
    storage: LocalFolderStorage,
) -> None:
    chunk = Chunk(1, 2)
    told = {"written_after": 101.7, "call": ["fc-1"]}
    storage.put(first_frame_key(JOB_ID, chunk), json.dumps(told).encode())

    assert first_frames_of_chunks(storage, JOB_ID, [chunk]) == {chunk: (101.7, None)}


def test_first_frame_of_a_chunk_that_is_not_asked_for_is_not_read(
    storage: LocalFolderStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = Chunk(1, 2), Chunk(3, 4)
    storage.put_all(first_frame_to_keep(JOB_ID, first, 101.7))
    storage.put_all(first_frame_to_keep(JOB_ID, second, 41.6))
    read: list[str] = []
    get = storage.get

    def reads(key: str) -> bytes:
        read.append(key)
        return get(key)

    monkeypatch.setattr(storage, "get", reads)

    first_frames_of_chunks(storage, JOB_ID, [second])

    assert read == [first_frame_key(JOB_ID, second)]


def test_first_frame_tells_a_frame_as_its_time_less_the_start_the_first_chunk_measured() -> (
    None
):
    on_the_first_card = [41.6, 76.0]
    start = 41.6 - 34.4

    told = as_told_from_a_first_frame(104.9, on_the_first_card)

    assert told is not None
    assert seconds_a_frame(told) == pytest.approx(104.9 - start)
    assert start_of_a_chunk(told) == pytest.approx(start)
    assert as_told_from_a_first_frame(start, on_the_first_card) is None
    assert as_told_from_a_first_frame(start - 2.0, on_the_first_card) is None
    assert as_told_from_a_first_frame(104.9, [12.0]) == pytest.approx([104.9, 209.8])


def test_seconds_until_the_end_are_none_where_no_chunk_is_known_to_render() -> None:
    first, second = Chunk(1, 8), Chunk(9, 16)
    told = [12.0, 22.0, 32.0]

    assert seconds_until_the_end(16, told, rendering=[]) is None
    assert seconds_until_the_end(16, told, [Renders(first, [])], again=[second]) is None
    assert seconds_until_the_end(
        16, told, [Renders(first, [(32.0, None)])], waiting=[second]
    ) == pytest.approx((2.0 + 80.0 - 32.0) + 80.0 + video_seconds(16))


def test_seconds_until_the_end_take_a_chunk_that_waits_at_the_card_of_the_worker_free_first() -> (
    None
):
    first, second, third = Chunk(1, 8), Chunk(9, 16), Chunk(17, 24)
    fast, slow = [12.0, 22.0, 32.0], [35.0, 65.0, 95.0]
    rendering = [Renders(first, [(32.0, "L40S")]), Renders(second, [(32.0, "A10")])]

    left = seconds_until_the_end(
        24, fast, rendering, waiting=[third], told_by_card={"L40S": fast, "A10": slow}
    )

    fast_ends_in, slow_ends_in = 2.0 + 80.0 - 32.0, 5.0 + 240.0 - 32.0
    the_fast_one_takes_the_third = fast_ends_in + 80.0
    assert the_fast_one_takes_the_third < slow_ends_in
    assert left == pytest.approx(slow_ends_in + video_seconds(24))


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
    assert (before.estimated_from, after.estimated_from) == (None, "chunk")
    assert after == before


def test_status_of_a_job_says_that_its_estimate_is_from_a_first_frame(
    storage: LocalFolderStorage,
) -> None:
    job_id = open_job(storage, SPEC)
    estimate = Estimate(
        seconds=823, cost=3.1743, frames=1, seconds_per_frame=130.0, first_frame=True
    )

    storage.put(estimate_key(job_id), estimate.to_json().encode())
    status = job_status(storage, job_id)

    assert (status.estimated_seconds, status.estimated_cost) == (823, 3.1743)
    assert status.estimated_from == "first_frame"


def test_estimate_says_in_storage_that_it_is_from_a_first_frame_and_nothing_where_it_is_not() -> (
    None
):
    from_a_chunk = Estimate(seconds=823, cost=3.1743, frames=3, seconds_per_frame=10.0)
    from_a_first_frame = replace(from_a_chunk, first_frame=True)

    assert "first_frame" not in json.loads(from_a_chunk.to_json())
    assert json.loads(from_a_first_frame.to_json())["first_frame"] is True
    assert Estimate.from_json(from_a_first_frame.to_json()) == from_a_first_frame
    assert from_a_first_frame != from_a_chunk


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


def test_last_chunk_ends_with_the_worker_that_has_longest_to_go() -> None:
    at_work = [[AtWork(40.0, 10.0)], [AtWork(95.0, 10.0)], [AtWork(12.0, 10.0)]]

    assert seconds_to_the_last_chunk(at_work, waiting=[]) == 95.0
    assert seconds_to_the_last_chunk([], waiting=[4, 4]) == 0.0


def test_chunk_that_waits_goes_to_the_worker_that_is_free_first() -> None:
    at_work = [[AtWork(40.0, 10.0)], [AtWork(95.0, 10.0)]]

    one = seconds_to_the_last_chunk(at_work, waiting=[4], start=2.0, write=1.0)
    three = seconds_to_the_last_chunk(at_work, waiting=[4, 4, 4], start=2.0, write=1.0)

    a_chunk = 2.0 + 4 * 10.0 + 1.0
    assert one == 95.0
    assert three == max(40.0 + 2 * a_chunk, 95.0 + a_chunk) == 138.0


def test_chunks_that_wait_go_out_in_their_order() -> None:
    at_work = [[AtWork(10.0, 10.0)], [AtWork(30.0, 10.0)]]

    long_one_first = seconds_to_the_last_chunk(at_work, waiting=[8, 2])
    short_one_first = seconds_to_the_last_chunk(at_work, waiting=[2, 8])

    assert (long_one_first, short_one_first) == (90.0, 110.0)


def test_worker_on_a_faster_card_takes_more_of_the_chunks_that_wait() -> None:
    fast_and_slow = [[AtWork(0.0, 10.0)], [AtWork(0.0, 100.0)]]
    two_slow = [[AtWork(0.0, 100.0)], [AtWork(0.0, 100.0)]]

    assert seconds_to_the_last_chunk(fast_and_slow, waiting=[1] * 12) == 110.0
    assert seconds_to_the_last_chunk(two_slow, waiting=[1] * 12) == 600.0


def test_chunk_two_workers_render_ends_with_the_first_of_them_and_frees_both() -> None:
    on_two_cards = [[AtWork(300.0, 100.0), AtWork(60.0, 20.0)]]

    assert seconds_to_the_last_chunk(on_two_cards, waiting=[]) == 60.0
    assert seconds_to_the_last_chunk(on_two_cards, waiting=[1, 1]) == 160.0


ONE_ROUND_ON_FIFTY = replace(
    SPEC, frame_start=1, frame_end=124, chunk_size=None, max_workers=50
)


def test_estimated_seconds_are_when_the_last_chunk_ends_not_the_mean_of_the_workers() -> (
    None
):
    chunks = ONE_ROUND_ON_FIFTY.chunks()
    of_three = [chunk for chunk in chunks if len(chunk.frames) == 3]
    of_two = [chunk for chunk in chunks if len(chunk.frames) == 2]
    told = [109.0, 204.0]
    since = 206.0

    def estimate(**schedule: object) -> Estimate:
        return estimate_from(
            ONE_ROUND_ON_FIFTY,
            told,
            elapsed=226.0,
            workers=50,
            worker_second=0.0004,
            job_second=0.00003,
            at_work=50 * since,
            **schedule,
        )

    by_the_mean = estimate()
    by_the_last_chunk = estimate(
        rendering=[Renders(chunk, [(since, "A10")]) for chunk in chunks]
    )

    assert (len(of_two), len(of_three)) == (26, 24)
    a_chunk_of_three = (109.0 - 95.0) + 3 * 95.0
    to_the_last = a_chunk_of_three - since
    assert by_the_last_chunk.seconds == round(226 + to_the_last + video_seconds(124))
    assert by_the_last_chunk.seconds == 328
    assert by_the_mean.seconds == 278
    assert by_the_last_chunk.cost == pytest.approx(by_the_mean.cost, abs=0.002)


def test_estimated_seconds_count_the_workers_that_render_and_not_those_asked_for() -> (
    None
):
    ten_asked = replace(SPEC, frame_start=1, frame_end=80, chunk_size=8, max_workers=10)
    chunks = ten_asked.chunks()
    told = [20.0, 30.0, 40.0]

    def estimate(rendering: int) -> Estimate:
        return estimate_from(
            ten_asked,
            told,
            elapsed=50.0,
            workers=10,
            worker_second=0.0004,
            job_second=0.00003,
            rendering=[Renders(chunk, [(40.0, None)]) for chunk in chunks[:rendering]],
            waiting=chunks[rendering:],
            later_start=2.0,
        )

    first_chunk_ends_in = 10.0 + 8 * 10.0 - 40.0
    a_later_chunk = 2.0 + 8 * 10.0
    video = video_seconds(80)
    assert estimate(10).seconds == round(50 + first_chunk_ends_in + video)
    assert estimate(5).seconds == round(
        50 + first_chunk_ends_in + a_later_chunk + video
    )
    assert estimate(2).seconds == round(
        50 + first_chunk_ends_in + 4 * a_later_chunk + video
    )
    assert estimate(2).cost == estimate(5).cost == estimate(10).cost


def test_estimate_takes_each_worker_at_what_a_chunk_on_its_card_told() -> None:
    two = replace(SPEC, frame_start=1, frame_end=16, chunk_size=8, max_workers=2)
    first, second = two.chunks()
    fast, slow = [12.0, 22.0, 32.0], [35.0, 65.0, 95.0]

    def estimate(told_by_card: dict[str | None, list[float]]) -> Estimate:
        return estimate_from(
            two,
            fast,
            elapsed=40.0,
            workers=2,
            worker_second=0.0004,
            job_second=0.00003,
            rendering=[
                Renders(first, [(32.0, "RTX-PRO-6000")]),
                Renders(second, [(32.0, "A10")]),
            ],
            told_by_card=told_by_card,
        )

    video = video_seconds(16)
    as_the_first_chunk = 2.0 + 8 * 10.0 - 32.0
    on_the_slower_card = 5.0 + 8 * 30.0 - 32.0
    assert estimate({}).seconds == round(40 + as_the_first_chunk + video)
    assert estimate({"RTX-PRO-6000": fast}).seconds == round(
        40 + as_the_first_chunk + video
    )
    assert estimate({"RTX-PRO-6000": fast, "A10": slow}).seconds == round(
        40 + on_the_slower_card + video
    )


def test_chunk_whose_worker_is_not_known_to_have_started_is_not_one_that_renders() -> (
    None
):
    two = replace(SPEC, frame_start=1, frame_end=16, chunk_size=8, max_workers=2)
    first, second = two.chunks()

    estimate = estimate_from(
        two,
        [12.0, 22.0, 32.0],
        elapsed=40.0,
        workers=2,
        worker_second=0.0004,
        job_second=0.00003,
        rendering=[Renders(first, [(32.0, None)]), Renders(second, [])],
        waiting=[second],
    )

    first_ends_in = 2.0 + 8 * 10.0 - 32.0
    assert estimate.seconds == round(40 + first_ends_in + 8 * 10.0 + video_seconds(16))


def test_chunk_that_takes_longer_than_the_estimate_says_ends_now_and_no_sooner() -> (
    None
):
    two = replace(SPEC, frame_start=1, frame_end=24, chunk_size=8, max_workers=2)
    first, second, third = two.chunks()

    estimate = estimate_from(
        two,
        [12.0, 22.0, 32.0],
        elapsed=500.0,
        workers=2,
        worker_second=0.0004,
        job_second=0.00003,
        rendering=[Renders(first, [(480.0, None)]), Renders(second, [(32.0, None)])],
        waiting=[third],
        later_start=2.0,
    )

    overdue_ends_now = 0.0
    the_chunk_that_waits = 2.0 + 8 * 10.0
    assert estimate.seconds == round(
        500 + overdue_ends_now + the_chunk_that_waits + video_seconds(24)
    )


def test_chunk_that_renders_ends_after_the_write_of_its_last_frames() -> None:
    one = replace(SPEC, frame_start=1, frame_end=8, chunk_size=8, max_workers=1)
    [chunk] = one.chunks()

    def estimate(write: float) -> Estimate:
        return estimate_from(
            one,
            [12.0, 22.0, 32.0],
            elapsed=40.0,
            workers=1,
            worker_second=0.0004,
            job_second=0.00003,
            rendering=[Renders(chunk, [(32.0, None)])],
            write=write,
        )

    assert estimate(6.0).seconds == estimate(0.0).seconds + 6


def test_each_worker_is_free_for_good_after_the_last_chunk_it_takes_and_keeps_its_price() -> (
    None
):
    fast, slow = AtWork(10.0, 10.0, 0.0009), AtWork(30.0, 100.0, 0.0004)

    assert free_for_good([], waiting=[2, 2]) == []
    assert sorted(free_for_good([[fast], [slow]], waiting=[])) == [
        (10.0, 0.0009),
        (30.0, 0.0004),
    ]
    assert sorted(
        free_for_good([[fast], [slow]], waiting=[2, 2, 2], start=1.0, write=0.5)
    ) == [(10.0 + 2 * 21.5, 0.0009), (30.0 + 201.5, 0.0004)]


TWO_ON_TWO_CARDS = replace(
    SPEC, frame_start=1, frame_end=24, chunk_size=8, max_workers=2
)
FAST_TOLD, SLOW_TOLD = [12.0, 22.0, 32.0], [35.0, 65.0, 95.0]
A_SECOND = {"RTX-PRO-6000": 0.0009, "A10": 0.0004}


def by_card(**changed: Any) -> float | None:
    first, second, third = TWO_ON_TWO_CARDS.chunks()
    given: dict[str, Any] = {
        "spec": TWO_ON_TWO_CARDS,
        "stored_after": FAST_TOLD,
        "rendering": [
            Renders(first, [(32.0, "RTX-PRO-6000")]),
            Renders(second, [(32.0, "A10")]),
        ],
        "told_by_card": {"RTX-PRO-6000": FAST_TOLD, "A10": SLOW_TOLD},
        "a_second_by_card": A_SECOND,
        "worker_second": 0.00065,
        "job_second": 0.0001,
        "workers": 2,
        "spent": 0.05,
        "containers": 2,
        "waiting": [third],
        "later_start": 3.0,
        "write": 1.0,
    }
    return cost_by_card(**{**given, **changed})


def test_cost_by_card_takes_each_worker_at_the_time_and_the_price_of_its_card() -> None:
    fast_ends_in = 2.0 + 8 * 10.0 + 1.0 - 32.0
    slow_ends_in = 5.0 + 8 * 30.0 + 1.0 - 32.0
    the_third_on_the_fast_one = 3.0 + 8 * 10.0 + 1.0
    assert fast_ends_in + the_third_on_the_fast_one < slow_ends_in

    assert by_card() == pytest.approx(
        0.05
        + (fast_ends_in + the_third_on_the_fast_one) * 0.0009
        + slow_ends_in * 0.0004
        + (slow_ends_in + video_seconds(24)) * 0.0001
    )


def test_cost_by_card_takes_a_card_that_has_told_nothing_as_the_first_chunk() -> None:
    slow_as_the_fast = 2.0 + 8 * 10.0 + 1.0 - 32.0
    the_third = 3.0 + 8 * 10.0 + 1.0

    assert by_card(told_by_card={"RTX-PRO-6000": FAST_TOLD}) == pytest.approx(
        0.05
        + (slow_as_the_fast + the_third) * 0.0009
        + slow_as_the_fast * 0.0004
        + (slow_as_the_fast + the_third + video_seconds(24)) * 0.0001
    )


def test_cost_by_card_is_none_where_no_chunk_is_known_to_render() -> None:
    first, second, _ = TWO_ON_TWO_CARDS.chunks()

    assert by_card(rendering=[]) is None
    assert by_card(rendering=[Renders(first, [])], again=[second]) is None


def test_cost_by_card_takes_a_chunk_that_starts_again_at_the_price_of_a_worker() -> (
    None
):
    first, second, _ = TWO_ON_TWO_CARDS.chunks()
    one_renders = [Renders(first, [(32.0, "RTX-PRO-6000")])]
    fast_ends_in = 2.0 + 8 * 10.0 + 1.0 - 32.0
    again_ends_in = 2.0 + 8 * 10.0 + 1.0

    cost = by_card(rendering=one_renders, again=[second], waiting=[])

    assert cost == pytest.approx(
        0.05
        + fast_ends_in * 0.0009
        + again_ends_in * 0.00065
        + (again_ends_in + video_seconds(24)) * 0.0001
    )


def test_cost_by_card_holds_the_start_and_the_stay_of_each_worker_the_count_has_not_seen() -> (
    None
):
    held_for_one = outside_chunks(1, 0.00065)

    assert by_card(containers=1) == pytest.approx(by_card() + held_for_one)
    assert by_card(containers=0) == pytest.approx(by_card() + 2 * held_for_one)
    assert by_card(containers=5) == by_card()
    as_many_as_chunks = by_card(workers=3, containers=3)
    assert by_card(workers=9, containers=3) == as_many_as_chunks
    assert by_card(workers=9, containers=0) == pytest.approx(
        as_many_as_chunks + 3 * held_for_one
    )
    assert by_card(containers=1, seconds_outside=15.0) == pytest.approx(
        by_card() + outside_chunks(1, 0.00065, 15.0)
    )


def test_cost_by_card_counts_the_job_process_for_the_time_with_all_the_workers_asked_for() -> (
    None
):
    first, second, third = TWO_ON_TWO_CARDS.chunks()
    one_renders = [Renders(first, [(32.0, "RTX-PRO-6000")])]
    fast_ends_in = 2.0 + 8 * 10.0 + 1.0 - 32.0
    a_later_chunk = 3.0 + 8 * 10.0 + 1.0
    of_the_workers = (fast_ends_in + 2 * a_later_chunk) * 0.0009

    on_the_one_it_has = by_card(
        rendering=one_renders, waiting=[second, third], workers=1, containers=1
    )
    with_two_asked_for = by_card(
        rendering=one_renders, waiting=[second, third], workers=2, containers=2
    )

    assert on_the_one_it_has == pytest.approx(
        0.05
        + of_the_workers
        + (fast_ends_in + 2 * a_later_chunk + video_seconds(24)) * 0.0001
    )
    assert with_two_asked_for == pytest.approx(
        0.05
        + of_the_workers
        + (fast_ends_in + a_later_chunk + video_seconds(24)) * 0.0001
    )


def test_job_at_its_cost_limit_says_what_the_whole_costs_and_at_which_rate() -> None:
    from_a_chunk = Estimate(seconds=400, cost=0.4321, frames=3, seconds_per_frame=12.4)
    from_one_frame = replace(from_a_chunk, frames=1, seconds_per_frame=130.0)
    by_card = {"L40S": [41.6, 76.0], "A10": [101.7, 200.3]}

    assert the_whole_costs(what_the_frames_took(from_a_chunk), 0.4321) == (
        "The first 3 frames took 12.4 seconds each. At that rate the whole job "
        "costs about $0.43."
    )
    assert the_whole_costs(what_the_frames_took(from_a_chunk, ["A10"]), 5.0) == (
        "The first 3 frames took 12.4 seconds each on workers with the GPU A10. "
        "At that rate the whole job costs about $5.00."
    )
    assert the_whole_costs(
        what_the_frames_took(from_one_frame, ["A10"]), 7.891, at_most=True
    ) == (
        "The first frame took 130 seconds on workers with the GPU A10, with the "
        "start of its worker. At that rate the whole job costs at most about $7.89."
    )
    assert the_whole_costs(what_a_frame_took_by_card(by_card), 5.4321) == (
        "A frame took 34.4 seconds on workers with the GPU L40S and 98.6 seconds "
        "on workers with the GPU A10. At that rate the whole job costs about $5.43."
    )


def test_job_stopped_at_its_cost_by_card_says_what_a_frame_took_on_each_card() -> None:
    stopped = above_the_limit_by_card(
        5.4321, 5.0, {"L40S": [41.6, 76.0], "A10": [101.7, 200.3]}
    )

    assert str(stopped) == (
        "A frame took 34.4 seconds on workers with the GPU L40S and 98.6 seconds on "
        "workers with the GPU A10. At that rate the whole job costs about $5.43, "
        "which is above its cost limit of $5.00, so the job was stopped. To render "
        "the whole job, submit the snapshot again with a higher limit: "
        "`berd submit --max-cost`, or BERD_MAX_COST."
    )
    three = above_the_limit_by_card(
        5.4321, 5.0, {"L40S": [10.0, 20.0], "A10": [10.0, 40.0], "T4": [10.0, 70.0]}
    )
    assert str(three).startswith(
        "A frame took 10 seconds on workers with the GPU L40S, 30 seconds on workers "
        "with the GPU A10 and 60 seconds on workers with the GPU T4. At that rate"
    )
