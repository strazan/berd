import json
from dataclasses import replace
from pathlib import Path

import pytest

from blendercloud.backends.base import job_status
from blendercloud.backends.job_estimate import (
    TEST_FRAMES,
    above_the_limit,
    estimate_from,
    first_frames,
)
from blendercloud.backends.job_process import open_job
from blendercloud.core.job import Chunk, Estimate, JobSpec, estimate_key
from blendercloud.core.local_storage import LocalFolderStorage

SPEC = JobSpec(
    snapshot_id="launch-20261127",
    blender_version="5.2.5",
    frame_start=11,
    frame_end=250,
    frame_rate=24,
)
WORKER_SECOND = 0.001
JOB_SECOND = 0.0001


def test_first_three_frames_of_a_job_are_rendered_before_the_rest() -> None:
    assert TEST_FRAMES == 3
    assert first_frames(SPEC) == Chunk(11, 13)
    assert first_frames(replace(SPEC, frame_end=14)) == Chunk(11, 13)


@pytest.mark.parametrize("frame_end", [11, 12, 13])
def test_job_of_three_frames_or_fewer_is_rendered_without_a_test(
    frame_end: int,
) -> None:
    assert first_frames(replace(SPEC, frame_end=frame_end)) is None


def test_whole_job_is_estimated_from_when_its_first_frames_were_stored() -> None:
    estimate = estimate_from(
        SPEC,
        stored_after=[30.0, 40.0, 50.0],
        call_seconds=65.0,
        workers=4,
        worker_second=WORKER_SECOND,
        job_second=JOB_SECOND,
        spent=0.07,
    )

    ten_seconds_a_frame = 10.0
    start_of_blender = 30.0 - ten_seconds_a_frame
    start_of_a_worker = 65.0 - 50.0
    rendering = 237 * ten_seconds_a_frame + 30 * start_of_blender
    left = start_of_a_worker + rendering / 4
    cost = 0.07 + (rendering + 4 * start_of_a_worker) * 0.001 + left * 0.0001
    assert estimate == Estimate(
        seconds=round(65 + left), cost=round(cost, 4), frames=3, seconds_per_frame=10.0
    )
    assert (estimate.seconds, estimate.cost) == (822, 3.1758)


def test_job_with_fewer_chunks_than_workers_is_estimated_on_as_many_as_it_has_chunks() -> (
    None
):
    two_chunks = replace(SPEC, frame_end=26)

    estimate = estimate_from(two_chunks, [5.0, 6.0, 7.0], 10.0, 10, 0.0, 0.0)

    start_of_blender, start_of_a_worker = 4.0, 3.0
    assert estimate.seconds == round(
        10 + start_of_a_worker + (13 * 1.0 + 2 * start_of_blender) / 2
    )


@pytest.mark.parametrize("stored_after", [[], [12.5]])
def test_nothing_is_estimated_from_fewer_than_two_frames(
    stored_after: list[float],
) -> None:
    assert estimate_from(SPEC, stored_after, 20.0, 4, 0.001, 0.0001) is None


def test_estimate_above_the_limit_says_what_the_job_would_cost_and_how_to_go_on() -> (
    None
):
    estimate = Estimate(seconds=823, cost=3.1743, frames=3, seconds_per_frame=10.0)

    assert str(above_the_limit(estimate, 1.0)) == (
        "The first 3 frames took 10 seconds each. At that rate the whole job costs "
        "about $3.17, which is above its cost limit of $1.00, so no more frames "
        "were rendered. To render the whole job, submit the snapshot again with a "
        "higher limit: `bcloud submit --max-cost`, or BLENDERCLOUD_MAX_COST."
    )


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


def test_status_of_a_job_tells_its_estimate_once_there_is_one(tmp_path: Path) -> None:
    storage = LocalFolderStorage(tmp_path / "storage")
    job_id = open_job(storage, SPEC)
    before = job_status(storage, job_id)
    estimate = Estimate(seconds=823, cost=3.1743, frames=3, seconds_per_frame=10.0)

    storage.put(estimate_key(job_id), estimate.to_json().encode())
    after = job_status(storage, job_id)

    assert (before.estimated_seconds, before.estimated_cost) == (None, None)
    assert (after.estimated_seconds, after.estimated_cost) == (823, 3.1743)
    assert after == before


@pytest.mark.parametrize("stored", [b"", b"[]", b'{"seconds": 823}', b"not json"])
def test_estimate_that_cannot_be_read_is_left_out_of_the_status(
    tmp_path: Path, stored: bytes
) -> None:
    storage = LocalFolderStorage(tmp_path / "storage")
    job_id = open_job(storage, SPEC)
    storage.put(estimate_key(job_id), stored)

    status = job_status(storage, job_id)

    assert (status.estimated_seconds, status.estimated_cost) == (None, None)
