import heapq
import json
import math
from collections.abc import Iterable
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from berd.core.job import (
    DEFAULT_CHUNK_SIZE,
    MAX_FRAME,
    NO_GPU,
    SET_TO_THE_GPU,
    VIDEO_SECONDS,
    VIDEO_SECONDS_A_FRAME,
    Chunk,
    Device,
    Estimate,
    JobError,
    JobSpec,
    JobState,
    JobStatus,
    RenderedOn,
    WaitingForAWorker,
    Workers,
    are_samples,
    called_key,
    cancel_key,
    device_record,
    device_record_key,
    devices_prefix,
    error_key,
    frame_key,
    frame_name,
    frames_asked,
    frames_prefix,
    is_a_frame,
    job_prefix,
    left_by_the_estimate_too,
    new_job_id,
    rendered_frames,
    rendered_on,
    resolution_asked,
    samples_asked,
    spec_key,
    started_key,
    status_from_keys,
    video_key,
    video_seconds,
    waiting_for_a_worker,
    with_times,
    workers_of,
    workers_with_a_chunk,
)

JOB_ID = "3f9a1c0b77e2"
SUBMITTED = datetime(2026, 11, 26, 14, 0, tzinfo=UTC)
SPEC = JobSpec(
    snapshot_id="launch-20261125",
    blender_version="5.2.5",
    frame_start=1,
    frame_end=24,
    frame_rate=24,
)
CPU = Device("CPU", "Apple M5 Max")
METAL = Device("METAL", "Apple M5 Max (GPU - 32 cores)")
OPTIX = Device("OPTIX", "NVIDIA RTX PRO 6000")


@pytest.fixture
def files() -> dict[str, bytes]:
    return {spec_key(JOB_ID): SPEC.to_json().encode()}


def after(seconds: float) -> datetime:
    return SUBMITTED + timedelta(seconds=seconds)


def add_frames(files: dict[str, bytes], frames: Iterable[int]) -> None:
    files.update({frame_key(JOB_ID, frame): b"png" for frame in frames})


def add_device_record(
    files: dict[str, bytes], chunk: Chunk, scene_device: str | None, *devices: Device
) -> None:
    record = device_record(scene_device, devices)
    files[device_record_key(JOB_ID, chunk, record)] = record


def rendered_on_in(files: dict[str, bytes]) -> list[RenderedOn]:
    return rendered_on(JOB_ID, files, files.__getitem__)


def status_in(files: dict[str, bytes]) -> JobStatus:
    spec = JobSpec.from_json(files[spec_key(JOB_ID)])
    keys = [key for key in files if key.startswith(job_prefix(JOB_ID))]
    error = files.get(error_key(JOB_ID))
    return status_from_keys(
        JOB_ID, spec, keys, None if error is None else error.decode()
    )


def test_job_json_holds_the_spec_fields() -> None:
    assert json.loads(SPEC.to_json()) == {
        "snapshot_id": "launch-20261125",
        "blender_version": "5.2.5",
        "frame_start": 1,
        "frame_end": 24,
        "frame_rate": 24,
        "chunk_size": 8,
        "max_workers": 1,
        "max_cost": None,
        "gpu": None,
        "width": None,
        "height": None,
        "samples": None,
    }


def test_spec_survives_a_round_trip_through_job_json() -> None:
    spec = replace(
        SPEC,
        frame_start=10,
        frame_end=99,
        frame_rate=29.97,
        chunk_size=5,
        max_workers=4,
        max_cost=1.5,
        gpu="RTX-PRO-6000",
        width=1280,
        height=720,
        samples=250,
    )

    assert JobSpec.from_json(spec.to_json()) == spec
    assert JobSpec.from_json(spec.to_json().encode()) == spec


def test_job_that_names_no_chunk_size_says_so_in_job_json_and_is_read_back() -> None:
    spec = replace(SPEC, chunk_size=None, max_workers=4)

    assert json.loads(spec.to_json())["chunk_size"] is None
    assert JobSpec.from_json(spec.to_json()) == spec


def test_job_that_names_a_resolution_has_it_as_two_whole_numbers_in_job_json() -> None:
    spec = replace(SPEC, width=1351, height=1013)

    told = json.loads(spec.to_json())
    assert (told["width"], told["height"]) == (1351, 1013)
    assert spec.resolution == (1351, 1013)
    assert JobSpec.from_json(spec.to_json()).resolution == (1351, 1013)


def test_job_json_without_a_resolution_is_a_job_at_the_resolution_of_its_scene() -> (
    None
):
    fields = asdict(SPEC)
    del fields["width"], fields["height"]

    spec = JobSpec.from_json(json.dumps(fields))

    assert spec == SPEC
    assert spec.resolution is None


@pytest.mark.parametrize(
    "size",
    [
        {"width": 1280},
        {"height": 720},
        {"width": 3, "height": 720},
        {"width": 1280, "height": 0},
        {"width": 65537, "height": 720},
        {"width": -1280, "height": 720},
        {"width": 1280.0, "height": 720},
        {"width": "1280", "height": "720"},
        {"width": True, "height": True},
        {"width": [1280, 720], "height": 720},
        {"width": "../frames", "height": 720},
    ],
)
def test_spec_rejects_a_resolution_that_is_not_the_width_and_height_of_a_frame(
    size: dict[str, Any],
) -> None:
    with pytest.raises(JobError, match="width and height must be whole numbers"):
        replace(SPEC, **size)
    with pytest.raises(JobError, match="width and height must be whole numbers"):
        JobSpec.from_json(json.dumps({**asdict(SPEC), **size}))


def test_job_that_names_samples_has_them_as_one_whole_number_in_job_json() -> None:
    spec = replace(SPEC, samples=250)

    assert json.loads(spec.to_json())["samples"] == 250
    assert JobSpec.from_json(spec.to_json()).samples == 250


def test_job_json_without_samples_is_a_job_with_the_samples_of_its_scene() -> None:
    fields = asdict(SPEC)
    del fields["samples"]

    spec = JobSpec.from_json(json.dumps(fields))

    assert spec == SPEC
    assert spec.samples is None


@pytest.mark.parametrize(
    "samples", [0, -1, 16_777_217, 250.0, "250", True, [250], "../samples"]
)
def test_spec_rejects_samples_that_are_no_number_of_samples(samples: object) -> None:
    with pytest.raises(JobError, match="samples must be a whole number from 1 to"):
        replace(SPEC, samples=samples)
    with pytest.raises(JobError, match="samples must be a whole number from 1 to"):
        JobSpec.from_json(json.dumps({**asdict(SPEC), "samples": samples}))


def test_job_json_without_a_chunk_size_gets_the_default() -> None:
    fields = asdict(SPEC)
    del fields["chunk_size"]

    assert JobSpec.from_json(json.dumps(fields)) == SPEC


def test_job_json_without_limits_is_a_job_on_one_worker_with_no_cost_limit() -> None:
    fields = asdict(SPEC)
    del fields["max_workers"]
    del fields["max_cost"]

    spec = JobSpec.from_json(json.dumps(fields))

    assert (spec.max_workers, spec.max_cost) == (1, None)


def test_job_json_without_a_gpu_is_a_job_without_one() -> None:
    fields = asdict(SPEC)
    del fields["gpu"]

    assert JobSpec.from_json(json.dumps(fields)).gpu is None


@pytest.mark.parametrize(
    "changes",
    [
        {"snapshot_id": ""},
        {"blender_version": None},
        {"frame_start": -1},
        {"frame_start": 25},
        {"frame_end": MAX_FRAME + 1},
        {"frame_end": 24.0},
        {"frame_start": "1"},
        {"frame_start": True},
        {"frame_rate": 0},
        {"frame_rate": -24},
        {"frame_rate": "24"},
        {"frame_rate": True},
        {"frame_rate": math.inf},
        {"frame_rate": math.nan},
        {"chunk_size": 0},
        {"chunk_size": -1},
        {"chunk_size": 2.0},
        {"chunk_size": "8"},
        {"chunk_size": True},
        {"max_workers": 0},
        {"max_workers": 2.0},
        {"max_cost": 0},
        {"max_cost": -1.0},
        {"max_cost": "1"},
        {"max_cost": True},
        {"max_cost": math.inf},
        {"max_cost": math.nan},
        {"gpu": ""},
        {"gpu": True},
        {"gpu": 6000},
    ],
)
def test_spec_rejects_values_that_describe_no_render(changes: dict[str, Any]) -> None:
    with pytest.raises(JobError):
        replace(SPEC, **changes)


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        b"\xff",
        "[]",
        json.dumps({"snapshot_id": "launch-20261125"}),
        json.dumps({**asdict(SPEC), "frame_step": 2}),
        json.dumps({**asdict(SPEC), "frame_end": "24"}),
        json.dumps({**asdict(SPEC), "frame_rate": None}),
        json.dumps(
            {
                name: value
                for name, value in asdict(SPEC).items()
                if name != "frame_rate"
            }
        ),
    ],
)
def test_from_json_rejects_a_job_json_that_is_not_a_spec(text: str | bytes) -> None:
    with pytest.raises(JobError):
        JobSpec.from_json(text)


@pytest.mark.parametrize(
    ("frame_start", "frame_end", "chunk_size", "expected"),
    [
        (1, 24, 8, [Chunk(1, 8), Chunk(9, 16), Chunk(17, 24)]),
        (3, 22, 8, [Chunk(3, 10), Chunk(11, 18), Chunk(19, 22)]),
        (7, 7, 8, [Chunk(7, 7)]),
        (0, 2, 1, [Chunk(0, 0), Chunk(1, 1), Chunk(2, 2)]),
    ],
)
def test_chunks_split_the_frame_range(
    frame_start: int, frame_end: int, chunk_size: int, expected: list[Chunk]
) -> None:
    spec = replace(
        SPEC, frame_start=frame_start, frame_end=frame_end, chunk_size=chunk_size
    )

    assert spec.chunks() == expected


def test_chunks_cover_every_frame_once_and_only_the_last_is_short() -> None:
    for frame_start in (0, 1, 5):
        for frame_count in range(1, 21):
            for chunk_size in range(1, 11):
                spec = replace(
                    SPEC,
                    frame_start=frame_start,
                    frame_end=frame_start + frame_count - 1,
                    chunk_size=chunk_size,
                )
                chunks = spec.chunks()

                covered = [frame for chunk in chunks for frame in chunk.frames]
                assert covered == list(spec.frames)
                assert all(len(chunk.frames) == chunk_size for chunk in chunks[:-1])
                assert 1 <= len(chunks[-1].frames) <= chunk_size


def test_default_chunk_size_splits_300_frames_into_38_chunks() -> None:
    assert len(replace(SPEC, frame_end=300).chunks()) == 38


def frames_of(chunks: list[Chunk]) -> list[int]:
    return [len(chunk.frames) for chunk in chunks]


def ends_of_workers(chunks: list[Chunk], workers: int) -> list[int]:
    """When each worker that had a chunk ends, in frames, where all are alike.

    A worker takes the next chunk in line when it is free, as the workers of a
    job on Modal do, and a chunk takes as long as it has frames.
    """
    free_at = [0] * workers
    for chunk in chunks:
        heapq.heapreplace(free_at, free_at[0] + len(chunk.frames))
    return [end for end in free_at if end]


@pytest.mark.parametrize(
    ("frames", "workers", "expected"),
    [
        (124, 10, [7] * 4 + [6] * 16),
        (400, 50, [8] * 50),
        (401, 50, [5] + [4] * 99),
        (1000, 50, [7] * 100 + [6] * 50),
        (48, 4, [6] * 8),
        (80, 10, [8] * 10),
        (81, 10, [5] + [4] * 19),
        (250, 4, [8] * 26 + [7] * 6),
        (20, 1, [7, 7, 6]),
        (8, 1, [8]),
    ],
)
def test_job_that_names_no_chunk_size_has_a_chunk_for_each_worker_in_every_round(
    frames: int, workers: int, expected: list[int]
) -> None:
    spec = replace(SPEC, frame_end=frames, chunk_size=None, max_workers=workers)

    chunks = spec.chunks()

    assert frames_of(chunks) == expected
    assert len(chunks) % workers == 0


@pytest.mark.parametrize(
    ("frames", "workers", "expected"),
    [
        (124, 50, [3] * 24 + [2] * 26),
        (150, 50, [3] * 50),
        (100, 50, [2] * 50),
        (39, 10, [4] * 9 + [3]),
        (22, 10, [3, 3] + [2] * 8),
        (24, 12, [2] * 12),
    ],
)
def test_job_with_under_four_frames_for_each_worker_has_a_chunk_for_each_worker(
    frames: int, workers: int, expected: list[int]
) -> None:
    spec = replace(SPEC, frame_end=frames, chunk_size=None, max_workers=workers)

    assert frames_of(spec.chunks()) == expected


@pytest.mark.parametrize(
    ("frames", "workers", "expected"),
    [
        (99, 50, [3] + [2] * 48),
        (62, 50, [2] * 31),
        (25, 50, [3] + [2] * 11),
        (23, 50, [3] + [2] * 10),
        (21, 10, [3] * 3 + [2] * 6),
        (18, 10, [3] * 6),
        (17, 10, [4, 4, 3, 3, 3]),
        (16, 10, [4, 4, 4, 4]),
        (15, 4, [5, 5, 5]),
        (10, 4, [5, 5]),
        (8, 4, [4, 4]),
        (7, 4, [7]),
        (3, 50, [3]),
        (2, 4, [2]),
        (1, 10, [1]),
    ],
)
def test_job_with_too_few_frames_for_its_workers_has_chunks_for_fewer_workers(
    frames: int, workers: int, expected: list[int]
) -> None:
    spec = replace(SPEC, frame_end=frames, chunk_size=None, max_workers=workers)

    assert frames_of(spec.chunks()) == expected


@pytest.mark.parametrize(
    ("workers", "frames"),
    [
        (1, 1),
        (2, 8),
        (3, 12),
        (4, 16),
        (5, 17),
        (6, 18),
        (10, 22),
        (11, 23),
        (12, 24),
        (13, 26),
        (31, 62),
        (50, 100),
    ],
)
def test_job_has_a_chunk_for_each_worker_from_so_many_frames_on(
    workers: int, frames: int
) -> None:
    assert workers_with_a_chunk(frames, workers) == workers
    assert workers_with_a_chunk(frames, 64) == workers
    assert workers_with_a_chunk(frames - 1, workers) == max(1, workers - 1)
    assert workers_with_a_chunk(MAX_FRAME + 1, workers) == workers


def test_job_of_up_to_four_workers_or_of_four_frames_for_each_is_split_as_it_was() -> (
    None
):
    for frame_count in range(1, 501):
        for workers in range(1, 65):
            if workers <= 4 or frame_count >= 4 * workers:
                assert workers_with_a_chunk(frame_count, workers) == max(
                    1, min(workers, frame_count // 4)
                ), (frame_count, workers)


def test_chunks_that_fit_the_workers_cover_every_frame_once_in_whole_rounds() -> None:
    for frame_start in (0, 5):
        for frame_count in (*range(1, 201), 399, 400, 401, 1000):
            for workers in (*range(1, 11), 31, 50, 64):
                spec = replace(
                    SPEC,
                    frame_start=frame_start,
                    frame_end=frame_start + frame_count - 1,
                    chunk_size=None,
                    max_workers=workers,
                )
                chunks = spec.chunks()
                sizes = frames_of(chunks)
                at_once = workers_with_a_chunk(frame_count, workers)

                covered = [frame for chunk in chunks for frame in chunk.frames]
                assert covered == list(spec.frames)
                assert len(chunks) % at_once == 0
                assert sizes == sorted(sizes, reverse=True)
                assert sizes[0] - sizes[-1] <= 1
                assert sizes[0] <= DEFAULT_CHUNK_SIZE
                assert sizes[-1] >= min(2, frame_count)
                assert (len(chunks) - at_once) * DEFAULT_CHUNK_SIZE < frame_count


def test_workers_of_a_job_that_names_no_chunk_size_end_within_a_frame_of_each_other() -> (
    None
):
    for frame_count in (*range(1, 401), 1000, 5000):
        for workers in (*range(1, 11), 31, 50, 64):
            spec = replace(
                SPEC, frame_end=frame_count, chunk_size=None, max_workers=workers
            )

            ends = ends_of_workers(spec.chunks(), workers)

            assert max(ends) - min(ends) <= 1, (frame_count, workers)
            assert len(ends) == workers_with_a_chunk(frame_count, workers)


def test_workers_of_a_job_with_chunks_of_one_size_can_end_a_chunk_apart() -> None:
    of_eight = replace(SPEC, frame_end=48, chunk_size=8, max_workers=4)
    of_two = replace(SPEC, frame_end=124, chunk_size=2, max_workers=10)

    assert ends_of_workers(of_eight.chunks(), 4) == [8, 8, 16, 16]
    assert sorted(ends_of_workers(of_two.chunks(), 10)) == [12] * 8 + [14] * 2
    assert (
        sorted(ends_of_workers(replace(of_two, chunk_size=None).chunks(), 10))
        == [12] * 6 + [13] * 4
    )


@pytest.mark.parametrize(
    ("asked", "first", "last"),
    [
        ("37", 37, 37),
        ("1-24", 1, 24),
        ("0", 0, 0),
        ("5-5", 5, 5),
        ("007-0010", 7, 10),
        ("0-1048574", 0, MAX_FRAME),
    ],
)
def test_frames_a_submit_asks_for_are_one_frame_or_a_range(
    asked: str, first: int, last: int
) -> None:
    assert frames_asked(asked) == (first, last)


@pytest.mark.parametrize(
    "asked",
    [
        "",
        " 37",
        "37 ",
        "1 - 24",
        "1-",
        "-24",
        "-1-24",
        "1-24-48",
        "1,24",
        "1..24",
        "1.5",
        "+37",
        "1e3",
        "0x10",
        "all",
        "\uff11\uff12",
        "12345678",
        "1-12345678",
        "../jobs",
        "37; rm -rf /",
        "37\n",
    ],
)
def test_frames_that_are_not_one_or_two_whole_numbers_are_refused(asked: str) -> None:
    with pytest.raises(JobError) as refused:
        frames_asked(asked)

    assert str(refused.value) == (
        f"Frames are one frame, as 37, or a range of frames, as 1-24, got {asked!r}"
    )


def test_frames_that_end_before_they_begin_are_refused_with_the_range_the_other_way() -> (
    None
):
    with pytest.raises(JobError) as refused:
        frames_asked("24-1")

    assert str(refused.value) == (
        "The frames 24-1 end before they begin. Name the first frame first, as 1-24"
    )


@pytest.mark.parametrize(
    ("asked", "size"),
    [
        ("50%", 50),
        ("1%", 1),
        ("100%", 100),
        ("200%", 200),
        ("050%", 50),
        ("9999%", 9999),
        ("1280x720", (1280, 720)),
        ("4x4", (4, 4)),
        ("65536x65536", (65536, 65536)),
        ("01280x00720", (1280, 720)),
    ],
)
def test_resolution_a_submit_asks_for_is_a_share_of_the_scene_or_a_width_and_a_height(
    asked: str, size: tuple[int, int] | int
) -> None:
    assert resolution_asked(asked) == size


@pytest.mark.parametrize(
    "asked",
    [
        "",
        "50",
        " 50%",
        "50% ",
        "50 %",
        "%50",
        "50%%",
        "-50%",
        "+50%",
        "50.5%",
        "12345%",
        "half",
        "1280",
        "1280x",
        "x720",
        "1280X720",
        "1280*720",
        "1280 x 720",
        "1280x720x3",
        "1280x-720",
        "1280.0x720",
        "123456x720",
        "1e3x720",
        "0x500x0x2d0",
        "\uff15\uff10%",
        "1280\u00d7720",
        "50%x720",
        "../snapshots",
        "50%; rm -rf /",
        "1280x720\n",
    ],
)
def test_resolution_that_is_no_share_and_no_width_and_height_is_refused(
    asked: str,
) -> None:
    with pytest.raises(JobError) as refused:
        resolution_asked(asked)

    assert str(refused.value) == (
        "A resolution is a share of the scene's, as 50%, or a width and a height in "
        f"pixels, as 1280x720, got {asked!r}"
    )


@pytest.mark.parametrize("asked", ["0%", "00%", "0000%"])
def test_share_that_leaves_nothing_of_a_frame_is_refused(asked: str) -> None:
    with pytest.raises(JobError) as refused:
        resolution_asked(asked)

    assert str(refused.value) == f"{asked} of a frame is no frame. Ask for 1% or more"


@pytest.mark.parametrize(
    ("asked", "named"),
    [
        ("3x720", "3 by 720"),
        ("1280x3", "1280 by 3"),
        ("0x0", "0 by 0"),
        ("65537x720", "65537 by 720"),
        ("1280x99999", "1280 by 99999"),
    ],
)
def test_resolution_that_blender_renders_no_frame_of_is_refused(
    asked: str, named: str
) -> None:
    with pytest.raises(JobError) as refused:
        resolution_asked(asked)

    assert str(refused.value) == (
        f"A frame is 4 to 65536 pixels wide and high, and {named} is not"
    )


@pytest.mark.parametrize(
    ("width", "height", "is_one"),
    [
        (4, 4, True),
        (65536, 65536, True),
        (1920, 1080, True),
        (3, 1080, False),
        (1920, 65537, False),
        (1920.0, 1080, False),
        ("1920", 1080, False),
        (True, True, False),
        (None, None, False),
    ],
)
def test_frame_is_four_to_65536_pixels_wide_and_high(
    width: object, height: object, is_one: bool
) -> None:
    assert is_a_frame(width, height) is is_one


@pytest.mark.parametrize(
    ("asked", "samples"),
    [("250", 250), ("1", 1), ("0064", 64), ("16777216", 16_777_216)],
)
def test_samples_a_submit_asks_for_are_one_whole_number(
    asked: str, samples: int
) -> None:
    assert samples_asked(asked) == samples


@pytest.mark.parametrize(
    "asked",
    [
        "",
        " 250",
        "250 ",
        "-250",
        "+250",
        "2.5",
        "250.0",
        "1e3",
        "0x40",
        "many",
        "250%",
        "250x250",
        "1-250",
        "2,500",
        "123456789",
        "\uff12\uff15\uff10",
        "../samples",
        "250; rm -rf /",
        "250\n",
    ],
)
def test_samples_that_are_not_one_whole_number_are_refused(asked: str) -> None:
    with pytest.raises(JobError) as refused:
        samples_asked(asked)

    assert str(refused.value) == (
        f"Samples are one whole number, as 250, got {asked!r}"
    )


@pytest.mark.parametrize(
    ("asked", "named"),
    [("0", 0), ("000", 0), ("16777217", 16_777_217), ("99999999", 99_999_999)],
)
def test_samples_outside_what_cycles_takes_are_refused(asked: str, named: int) -> None:
    with pytest.raises(JobError) as refused:
        samples_asked(asked)

    assert str(refused.value) == (
        f"A job renders with 1 to 16777216 samples, not with {named}"
    )


@pytest.mark.parametrize(
    ("samples", "are"),
    [
        (1, True),
        (250, True),
        (16_777_216, True),
        (0, False),
        (16_777_217, False),
        (-4, False),
        (250.0, False),
        ("250", False),
        (True, False),
        (None, False),
    ],
)
def test_samples_are_one_to_16777216(samples: object, are: bool) -> None:
    assert are_samples(samples) is are


def test_job_files_live_under_the_job_prefix() -> None:
    assert job_prefix(JOB_ID) == "jobs/3f9a1c0b77e2/"
    assert spec_key(JOB_ID) == "jobs/3f9a1c0b77e2/job.json"
    assert frames_prefix(JOB_ID) == "jobs/3f9a1c0b77e2/frames/"
    assert frame_key(JOB_ID, 7) == "jobs/3f9a1c0b77e2/frames/frame_0007.png"
    assert video_key(JOB_ID) == "jobs/3f9a1c0b77e2/video/render.mp4"
    assert cancel_key(JOB_ID) == "jobs/3f9a1c0b77e2/cancelled"
    assert error_key(JOB_ID) == "jobs/3f9a1c0b77e2/error.txt"
    assert devices_prefix(JOB_ID) == "jobs/3f9a1c0b77e2/devices/"


@pytest.mark.parametrize(
    ("frame", "name"),
    [
        (0, "frame_0000.png"),
        (7, "frame_0007.png"),
        (9999, "frame_9999.png"),
        (10000, "frame_10000.png"),
        (MAX_FRAME, "frame_1048574.png"),
    ],
)
def test_frame_names_pad_to_four_digits_and_widen_beyond(frame: int, name: str) -> None:
    assert frame_name(frame) == name


@pytest.mark.parametrize("frame", [-1, MAX_FRAME + 1, 1.0, "1", True])
def test_frame_name_rejects_what_is_not_a_frame_number(frame: Any) -> None:
    with pytest.raises(JobError):
        frame_name(frame)


@pytest.mark.parametrize(
    "job_id",
    ["", "..", "../3f9a1c0b77e2", "a/b", "Render", "-rf", "job id", "a" * 65, None],
)
def test_keys_reject_a_job_id_that_is_not_one_safe_path_segment(job_id: Any) -> None:
    with pytest.raises(JobError):
        job_prefix(job_id)


def test_new_job_ids_are_valid_and_distinct() -> None:
    job_ids = {new_job_id() for _ in range(100)}

    assert len(job_ids) == 100
    assert all(job_prefix(job_id) == f"jobs/{job_id}/" for job_id in job_ids)


def test_status_follows_a_job_from_submit_to_video(files: dict[str, bytes]) -> None:
    assert status_in(files) == JobStatus(JobState.RENDERING, 0, 24)

    add_frames(files, range(9, 17))
    assert status_in(files) == JobStatus(JobState.RENDERING, 8, 24)

    add_frames(files, SPEC.frames)
    assert status_in(files) == JobStatus(JobState.STITCHING, 24, 24)

    files[video_key(JOB_ID)] = b"mp4"
    assert status_in(files) == JobStatus(JobState.DONE, 24, 24)


def test_status_counts_only_finished_frames_of_this_job() -> None:
    keys = [
        frame_key(JOB_ID, 1),
        frame_key(JOB_ID, 2),
        frame_key(JOB_ID, 3) + ".part",
        frames_prefix(JOB_ID) + "frame_4.png",
        frame_key(JOB_ID, 25),
        frame_key("another-job", 5),
        video_key(JOB_ID) + ".part",
        video_key("another-job"),
    ]

    assert rendered_frames(JOB_ID, SPEC, keys) == {1, 2}
    assert status_from_keys(JOB_ID, SPEC, keys) == JobStatus(JobState.RENDERING, 2, 24)


def test_job_stays_done_after_its_frames_are_deleted(files: dict[str, bytes]) -> None:
    files[video_key(JOB_ID)] = b"mp4"

    assert status_in(files) == JobStatus(JobState.DONE, 24, 24)


def test_failed_job_reports_its_error(files: dict[str, bytes]) -> None:
    add_frames(files, SPEC.frames)
    files[error_key(JOB_ID)] = b"frame 12 does not decode"

    assert status_in(files) == JobStatus(
        JobState.FAILED, 24, 24, "frame 12 does not decode"
    )


def test_cancelled_job_keeps_its_frame_count(files: dict[str, bytes]) -> None:
    add_frames(files, range(1, 9))
    files[cancel_key(JOB_ID)] = b""

    assert status_in(files) == JobStatus(JobState.CANCELLED, 8, 24)


def test_cancel_outranks_a_failure_and_a_video(files: dict[str, bytes]) -> None:
    files[error_key(JOB_ID)] = b"worker stopped"
    files[cancel_key(JOB_ID)] = b""
    assert status_in(files) == JobStatus(JobState.CANCELLED, 0, 24)

    add_frames(files, SPEC.frames)
    files[video_key(JOB_ID)] = b"mp4"
    assert status_in(files) == JobStatus(JobState.CANCELLED, 24, 24)


def test_video_outranks_a_failure(files: dict[str, bytes]) -> None:
    files[error_key(JOB_ID)] = b"worker stopped"
    files[video_key(JOB_ID)] = b"mp4"

    assert status_in(files) == JobStatus(JobState.DONE, 24, 24)


def test_status_serializes_to_plain_json() -> None:
    status = JobStatus(JobState.RENDERING, 8, 24)

    assert json.loads(json.dumps(asdict(status))) == {
        "state": "rendering",
        "frames_done": 8,
        "frames_total": 24,
        "last_error": None,
        "seconds_running": None,
        "seconds_left": None,
        "rendered_on": [],
        "estimated_seconds": None,
        "estimated_cost": None,
        "estimated_from": None,
        "gpu": None,
        "max_cost": None,
        "counted_cost": None,
        "counted_at": None,
        "counted_final": None,
        "waiting_for_a_worker": None,
        "workers": None,
    }


def test_job_that_is_at_work_has_run_from_its_submit_until_now() -> None:
    written = {spec_key(JOB_ID): SUBMITTED, frame_key(JOB_ID, 1): after(40)}

    rendering = with_times(
        JobStatus(JobState.RENDERING, 1, 24), JOB_ID, SPEC, written, after(95.4)
    )
    stitching = with_times(
        JobStatus(JobState.STITCHING, 24, 24), JOB_ID, SPEC, written, after(950.6)
    )

    assert (rendering.seconds_running, stitching.seconds_running) == (95, 951)
    assert rendering == JobStatus(JobState.RENDERING, 1, 24)


def left(
    frames: dict[int, float], now: float, spec: JobSpec = SPEC, **limits: Any
) -> int | None:
    """The seconds the frames that are left take: `seconds_left` without the video."""
    written = {
        spec_key(JOB_ID): SUBMITTED,
        **{frame_key(JOB_ID, frame): after(time) for frame, time in frames.items()},
    }
    status = JobStatus(JobState.RENDERING, len(frames), len(spec.frames))
    seconds = with_times(
        status, JOB_ID, replace(spec, **limits), written, after(now)
    ).seconds_left
    return None if seconds is None else seconds - round(video_seconds(len(spec.frames)))


def test_rest_of_a_job_on_one_worker_is_its_frames_left_at_the_time_between_frames() -> (
    None
):
    seconds = left({1: 40, 3: 100, 2: 60}, now=130)

    half_a_minute_a_frame = (100 - 40) / 2
    rest_of_the_chunk = 5 * half_a_minute_a_frame - (130 - 100)
    assert seconds == rest_of_the_chunk + 16 * half_a_minute_a_frame == 600


def test_start_of_the_workers_does_not_count_as_time_spent_on_frames() -> None:
    six_chunks = replace(SPEC, frame_end=48)
    first_two_of_each = {
        frame: time
        for chunk in range(6)
        for frame, time in ((chunk * 8 + 1, 14), (chunk * 8 + 2, 18))
    }

    seconds = left(first_two_of_each, now=20, spec=six_chunks, max_workers=6)

    assert seconds == 6 * 4 - 2 == 22


def test_rest_is_not_estimated_until_one_worker_has_done_two_frames() -> None:
    first_of_each_chunk = {1: 14, 9: 15, 17: 13}

    assert left(first_of_each_chunk, now=16, max_workers=3) is None
    assert left({**first_of_each_chunk, 2: 20}, now=20, max_workers=3) == 7 * 6 - 5


@pytest.mark.parametrize(
    ("max_workers", "seconds"),
    [(2, 58 + 80), (3, 80), (10, 80)],
    ids=["two", "three", "more-than-chunks"],
)
def test_chunk_that_no_worker_has_started_waits_for_the_first_worker_that_is_free(
    max_workers: int, seconds: int
) -> None:
    two_chunks_at_work = {1: 10, 2: 20, 9: 12, 10: 22}

    assert left(two_chunks_at_work, now=22, max_workers=max_workers) == seconds


def test_last_chunk_takes_its_own_time_whatever_the_other_workers_did() -> None:
    all_but_six = {frame: 10 * frame for frame in range(1, 17)} | {17: 30, 18: 40}

    assert left(all_but_six, now=160, max_workers=3) == 0
    assert left(all_but_six, now=45, max_workers=3) == 6 * 10 - 5


def test_job_of_chunks_of_one_frame_is_estimated_from_the_time_between_its_frames() -> (
    None
):
    single_frames = replace(SPEC, chunk_size=1)

    assert left({1: 10, 2: 14, 3: 18}, now=19, spec=single_frames) == 21 * 4
    assert left({1: 10}, now=19, spec=single_frames) is None


def test_frames_written_in_the_same_second_tell_no_time_for_a_frame() -> None:
    assert left({1: 40, 2: 40, 3: 40}, now=41) is None


def test_chunk_whose_frames_were_all_stored_at_one_time_tells_no_time_for_a_frame() -> (
    None
):
    ten_seconds_a_frame = {1: 10, 2: 20, 3: 30}
    stored_in_one_write = {9: 25, 10: 25, 11: 25}

    seconds = left(ten_seconds_a_frame | stored_in_one_write, now=30, max_workers=3)

    last_chunk_on_the_worker_that_is_free = 8 * 10
    assert seconds == last_chunk_on_the_worker_that_is_free
    assert left(stored_in_one_write, now=30, max_workers=3) is None


def test_rest_of_a_job_that_renders_counts_the_video_after_its_last_frame() -> None:
    written = {
        spec_key(JOB_ID): SUBMITTED,
        frame_key(JOB_ID, 1): after(30),
        frame_key(JOB_ID, 2): after(60),
    }
    two_hundred_frames = replace(SPEC, frame_end=200)

    short = with_times(
        JobStatus(JobState.RENDERING, 2, 24), JOB_ID, SPEC, written, after(60)
    )
    long = with_times(
        JobStatus(JobState.RENDERING, 2, 200),
        JOB_ID,
        two_hundred_frames,
        written,
        after(60),
    )

    assert (VIDEO_SECONDS, VIDEO_SECONDS_A_FRAME) == (5.0, 0.03)
    assert video_seconds(24) == pytest.approx(5.72)
    assert short.seconds_left == round(30 * 22 + 5.72) == 666
    assert long.seconds_left == round(30 * 198 + 5 + 200 * 0.03) == 5951


@pytest.mark.parametrize(
    ("since_the_last_frame", "seconds_left"), [(0, 6), (2, 4), (5.72, 0), (300, 0)]
)
def test_job_that_is_stitching_has_what_is_left_of_the_time_of_its_video(
    since_the_last_frame: float, seconds_left: int
) -> None:
    written = {
        spec_key(JOB_ID): SUBMITTED,
        **{frame_key(JOB_ID, frame): after(10 * frame) for frame in SPEC.frames},
    }
    stitching = JobStatus(JobState.STITCHING, 24, 24)
    last_frame = 10 * 24

    status = with_times(
        stitching, JOB_ID, SPEC, written, after(last_frame + since_the_last_frame)
    )

    assert status.seconds_left == seconds_left


def test_estimate_counts_only_the_frames_of_the_job() -> None:
    written = {
        spec_key(JOB_ID): SUBMITTED,
        frame_key(JOB_ID, 1): after(30),
        frame_key(JOB_ID, 2): after(60),
        frame_key(JOB_ID, 99): after(90),
        f"{job_prefix(JOB_ID)}incoming/5f2c/frame_0003.png": after(95),
        f"{job_prefix(JOB_ID)}open": after(1),
    }

    status = with_times(
        JobStatus(JobState.RENDERING, 2, 24), JOB_ID, SPEC, written, after(60)
    )

    assert status.seconds_left == 30 * 22 + 6


@pytest.mark.parametrize(
    ("status", "frames"),
    [
        (JobStatus(JobState.RENDERING, 0, 24), range(0)),
        (JobStatus(JobState.RENDERING, 1, 24), range(1, 2)),
        (JobStatus(JobState.STITCHING, 24, 24), range(0)),
    ],
    ids=["no-frame-yet", "one-frame", "stitching-with-no-time-of-a-frame"],
)
def test_rest_is_not_estimated_before_the_second_frame_or_without_a_time_of_a_frame(
    status: JobStatus, frames: range
) -> None:
    written = {
        spec_key(JOB_ID): SUBMITTED,
        **{frame_key(JOB_ID, frame): after(10 * frame) for frame in frames},
    }

    assert with_times(status, JOB_ID, SPEC, written, after(300)).seconds_left is None


@pytest.mark.parametrize(
    ("status", "marker"),
    [
        (JobStatus(JobState.DONE, 24, 24), video_key(JOB_ID)),
        (JobStatus(JobState.FAILED, 1, 24, "worker stopped"), error_key(JOB_ID)),
        (JobStatus(JobState.CANCELLED, 1, 24), f"{job_prefix(JOB_ID)}closed"),
    ],
    ids=["done", "failed", "cancelled"],
)
def test_job_that_has_ended_ran_until_the_last_thing_was_written_for_it(
    status: JobStatus, marker: str
) -> None:
    written = {
        spec_key(JOB_ID): SUBMITTED,
        cancel_key(JOB_ID): SUBMITTED,
        frame_key(JOB_ID, 1): after(40),
        marker: after(250),
    }

    ended = with_times(status, JOB_ID, SPEC, written, after(100_000))

    assert (ended.seconds_running, ended.seconds_left) == (250, None)


@pytest.mark.parametrize(
    "written",
    [{}, {frame_key(JOB_ID, 1): SUBMITTED, video_key(JOB_ID): SUBMITTED}],
    ids=["no-times", "no-time-of-the-submit"],
)
def test_status_has_no_times_when_storage_does_not_tell_when_the_job_was_submitted(
    written: dict[str, datetime],
) -> None:
    status = JobStatus(JobState.RENDERING, 1, 24)

    timed = with_times(status, JOB_ID, SPEC, written, after(100))

    assert (timed.seconds_running, timed.seconds_left) == (None, None)


def test_times_count_from_the_submit_whatever_carries_an_older_time() -> None:
    written = {
        spec_key(JOB_ID): SUBMITTED,
        f"{job_prefix(JOB_ID)}open": after(-20),
        frame_key(JOB_ID, 1): after(40),
        frame_key(JOB_ID, 2): after(80),
    }

    status = with_times(
        JobStatus(JobState.RENDERING, 2, 24), JOB_ID, SPEC, written, after(100)
    )

    assert (status.seconds_running, status.seconds_left) == (100, 40 * 22 - 20 + 6)


def test_job_has_run_for_no_time_when_the_clock_is_behind_the_storage() -> None:
    written = {spec_key(JOB_ID): SUBMITTED}
    status = JobStatus(JobState.RENDERING, 0, 24)

    assert with_times(status, JOB_ID, SPEC, written, after(-30)).seconds_running == 0


def test_device_record_holds_the_scene_setting_and_the_devices_of_cycles() -> None:
    assert json.loads(device_record("GPU", [METAL])) == {
        "scene_device": "GPU",
        "devices": [{"type": "METAL", "name": "Apple M5 Max (GPU - 32 cores)"}],
        "note": None,
    }


def test_device_record_says_so_when_a_gpu_scene_rendered_on_the_cpu() -> None:
    record = json.loads(device_record("GPU", [CPU]))

    assert record["devices"] == [{"type": "CPU", "name": "Apple M5 Max"}]
    assert record["note"] == NO_GPU


@pytest.mark.parametrize(
    ("scene_device", "devices"),
    [("CPU", [CPU]), ("GPU", [METAL]), ("GPU", [METAL, CPU]), ("GPU", [CPU, OPTIX])],
)
def test_device_record_has_no_note_when_the_scene_got_the_device_it_is_set_to(
    scene_device: str, devices: list[Device]
) -> None:
    assert json.loads(device_record(scene_device, devices))["note"] is None


@pytest.mark.parametrize(
    "drawn_by",
    [
        Device("OPENGL", "NVIDIA RTX PRO 6000 Blackwell Server Edition/PCIe/SSE2"),
        Device("CPU", "llvmpipe (LLVM 19.1.7, 256 bits)"),
    ],
)
def test_device_record_of_a_scene_without_a_device_setting_names_what_drew_it(
    drawn_by: Device,
) -> None:
    assert json.loads(device_record(None, [drawn_by])) == {
        "scene_device": None,
        "devices": [{"type": drawn_by.type, "name": drawn_by.name}],
        "note": None,
    }


@pytest.mark.parametrize("devices", [[OPTIX], [OPTIX, CPU]])
def test_device_record_says_so_when_a_cpu_scene_rendered_on_a_gpu(
    devices: list[Device],
) -> None:
    assert json.loads(device_record("CPU", devices))["note"] == SET_TO_THE_GPU


def test_device_record_is_stored_under_the_frames_of_its_chunk() -> None:
    on_metal, on_the_cpu = device_record("GPU", [METAL]), device_record("GPU", [CPU])

    first = device_record_key(JOB_ID, Chunk(1, 8), on_metal)
    second = device_record_key(JOB_ID, Chunk(9, 16), on_metal)
    other = device_record_key(JOB_ID, Chunk(1, 8), on_the_cpu)

    start, name, same_for_the_same_record = first.rpartition("frames_0001_0008.")
    assert (start, name) == (devices_prefix(JOB_ID), "frames_0001_0008.")
    assert second == f"{start}frames_0009_0016.{same_for_the_same_record}"
    assert other.startswith(f"{start}frames_0001_0008.") and other != first
    assert first.endswith(".json")


def test_chunks_with_the_same_record_are_told_as_one_range_from_one_read(
    files: dict[str, bytes],
) -> None:
    for chunk in SPEC.chunks():
        add_device_record(files, chunk, "GPU", METAL)
    read = []

    def reading(key: str) -> bytes:
        read.append(key)
        return files[key]

    assert rendered_on(JOB_ID, files, reading) == [
        RenderedOn(1, 24, "GPU", [METAL], None)
    ]
    assert len(read) == 1


def test_chunks_that_rendered_on_different_cards_are_told_each_with_its_card(
    files: dict[str, bytes],
) -> None:
    first, second, third = SPEC.chunks()
    slower = Device("OPTIX", "NVIDIA A10")
    add_device_record(files, first, "GPU", OPTIX)
    add_device_record(files, second, "GPU", slower)
    add_device_record(files, third, "GPU", OPTIX)

    assert rendered_on_in(files) == [
        RenderedOn(first.start, first.end, "GPU", [OPTIX], None),
        RenderedOn(second.start, second.end, "GPU", [slower], None),
        RenderedOn(third.start, third.end, "GPU", [OPTIX], None),
    ]


def test_status_as_plain_json_names_the_devices_of_each_range() -> None:
    status = JobStatus(
        JobState.DONE, 24, 24, rendered_on=[RenderedOn(1, 24, "GPU", [CPU], NO_GPU)]
    )

    assert json.loads(json.dumps(asdict(status)))["rendered_on"] == [
        {
            "frame_start": 1,
            "frame_end": 24,
            "scene_device": "GPU",
            "devices": [{"type": "CPU", "name": "Apple M5 Max"}],
            "note": NO_GPU,
        }
    ]


def test_ranges_rendered_on_different_devices_are_told_apart_in_frame_order(
    files: dict[str, bytes],
) -> None:
    add_device_record(files, Chunk(17, 24), "GPU", OPTIX)
    add_device_record(files, Chunk(9, 16), "GPU", CPU)
    add_device_record(files, Chunk(1, 8), "GPU", OPTIX)

    assert rendered_on_in(files) == [
        RenderedOn(1, 8, "GPU", [OPTIX], None),
        RenderedOn(9, 16, "GPU", [CPU], NO_GPU),
        RenderedOn(17, 24, "GPU", [OPTIX], None),
    ]


def test_first_frames_and_the_chunk_they_lie_in_are_told_as_one_range(
    files: dict[str, bytes],
) -> None:
    add_device_record(files, Chunk(1, 3), "CPU", CPU)
    add_device_record(files, Chunk(1, 8), "CPU", CPU)
    add_device_record(files, Chunk(9, 16), "CPU", CPU)

    assert rendered_on_in(files) == [RenderedOn(1, 16, "CPU", [CPU], None)]


def test_chunk_without_a_record_yet_splits_the_range(files: dict[str, bytes]) -> None:
    add_device_record(files, Chunk(1, 8), "CPU", CPU)
    add_device_record(files, Chunk(17, 24), "CPU", CPU)

    assert rendered_on_in(files) == [
        RenderedOn(1, 8, "CPU", [CPU], None),
        RenderedOn(17, 24, "CPU", [CPU], None),
    ]


def test_chunk_that_two_attempts_rendered_on_different_devices_is_told_for_both(
    files: dict[str, bytes],
) -> None:
    add_device_record(files, Chunk(1, 8), "GPU", OPTIX)
    add_device_record(files, Chunk(9, 16), "GPU", CPU)
    add_device_record(files, Chunk(9, 16), "GPU", OPTIX)

    assert rendered_on_in(files) == [
        RenderedOn(1, 16, "GPU", [OPTIX], None),
        RenderedOn(9, 16, "GPU", [CPU], NO_GPU),
    ]


def test_only_the_device_records_of_the_job_are_read(files: dict[str, bytes]) -> None:
    add_frames(files, range(1, 9))
    files[f"{devices_prefix(JOB_ID)}frames_0001_0008.0a1b2c3d.json.part"] = b"{}"
    files[f"{devices_prefix('8d41e6a2c905')}frames_0001_0008.0a1b2c3d.json"] = b"{}"

    assert rendered_on_in(files) == []


@pytest.mark.parametrize(
    "record",
    [b"not json", b"[]", b"{}", b'{"scene_device": "GPU", "devices": [{}], "note": 1}'],
)
def test_object_at_a_record_key_that_is_no_record_is_an_error_that_names_it(
    files: dict[str, bytes], record: bytes
) -> None:
    key = device_record_key(JOB_ID, Chunk(1, 8), record)
    files[key] = record

    with pytest.raises(JobError, match=key):
        rendered_on_in(files)


ESTIMATE = Estimate(seconds=400, cost=0.2, frames=3, seconds_per_frame=0.2, left=350.0)


@pytest.mark.parametrize(
    ("by_the_frames", "since_the_estimate", "seconds_left"),
    [(207, 0, 350), (207, 100, 250), (207, 300, 207), (None, 100, 250), (0, 400, 0)],
    ids=[
        "the-estimate-is-longer",
        "it-counts-down",
        "the-frames-are-longer",
        "no-time-of-a-frame-yet",
        "both-are-over",
    ],
)
def test_job_that_renders_has_the_longer_of_what_its_frames_and_its_estimate_leave(
    by_the_frames: int | None, since_the_estimate: float, seconds_left: int
) -> None:
    rendering = JobStatus(JobState.RENDERING, 16, 2000, seconds_left=by_the_frames)

    status = left_by_the_estimate_too(
        rendering, ESTIMATE, after(50), after(50 + since_the_estimate)
    )

    assert status.seconds_left == seconds_left


@pytest.mark.parametrize(
    ("status", "estimate", "written"),
    [
        (JobStatus(JobState.STITCHING, 24, 24, seconds_left=3), ESTIMATE, after(50)),
        (JobStatus(JobState.DONE, 24, 24), ESTIMATE, after(50)),
        (JobStatus(JobState.RENDERING, 2, 24, seconds_left=40), ESTIMATE, None),
        (
            JobStatus(JobState.RENDERING, 2, 24, seconds_left=40),
            replace(ESTIMATE, left=None),
            after(50),
        ),
        (
            JobStatus(JobState.RENDERING, 2, 24, seconds_left=40),
            replace(ESTIMATE, left="soon"),
            after(50),
        ),
    ],
    ids=[
        "stitching",
        "done",
        "no-time-of-the-estimate",
        "no-left",
        "left-not-a-number",
    ],
)
def test_time_left_is_as_the_frames_say_where_the_estimate_does_not_apply(
    status: JobStatus, estimate: Estimate, written: datetime | None
) -> None:
    told = left_by_the_estimate_too(status, estimate, written, after(60))

    assert told.seconds_left == status.seconds_left


def test_chunks_that_were_called_and_not_started_wait_for_a_worker() -> None:
    first, second, third = Chunk(1, 8), Chunk(9, 16), Chunk(17, 24)
    written = {
        spec_key(JOB_ID): SUBMITTED,
        called_key(JOB_ID, first): after(2),
        called_key(JOB_ID, second): after(3),
        called_key(JOB_ID, third): after(40),
        started_key(JOB_ID, second): after(20),
    }

    waiting = waiting_for_a_worker(JOB_ID, written, after(166))

    assert waiting == WaitingForAWorker(chunks=2, seconds=164)


@pytest.mark.parametrize("started", [(Chunk(1, 8), Chunk(9, 16)), ()])
def test_no_chunk_waits_for_a_worker_when_every_called_one_started_or_none_was_called(
    started: tuple[Chunk, ...],
) -> None:
    written = {spec_key(JOB_ID): SUBMITTED}
    for chunk in started:
        written[called_key(JOB_ID, chunk)] = after(2)
        written[started_key(JOB_ID, chunk)] = after(9)

    assert waiting_for_a_worker(JOB_ID, written, after(166)) is None


def test_wait_for_a_worker_is_no_time_when_the_clock_is_behind_the_storage() -> None:
    written = {called_key(JOB_ID, Chunk(1, 8)): after(2)}

    assert waiting_for_a_worker(JOB_ID, written, after(-30)) == WaitingForAWorker(1, 0)


def test_workers_of_a_job_are_those_that_started_on_a_chunk_and_have_frames_of_it_left(
    files: dict[str, bytes],
) -> None:
    done, half_done, started = Chunk(1, 8), Chunk(9, 16), Chunk(17, 24)
    for chunk in (done, half_done, started):
        files[called_key(JOB_ID, chunk)] = b""
        files[started_key(JOB_ID, chunk)] = b"a container"
    add_frames(files, [*done.frames, 9, 10, 11])

    of_fifty_workers = replace(SPEC, frame_end=124, chunk_size=None, max_workers=50)

    assert workers_of(JOB_ID, of_fifty_workers, files) == Workers(rendering=2, asked=50)


def test_chunk_that_was_called_and_has_no_worker_yet_is_no_worker_that_renders(
    files: dict[str, bytes],
) -> None:
    for chunk in SPEC.chunks():
        files[called_key(JOB_ID, chunk)] = b""
    files[started_key(JOB_ID, SPEC.chunks()[0])] = b"a container"

    assert workers_of(JOB_ID, replace(SPEC, max_workers=3), files) == Workers(1, 3)


@pytest.mark.parametrize(
    ("frames", "chunk_size", "asked"),
    [(124, None, 50), (62, None, 31), (7, None, 1), (24, 8, 3), (400, 8, 50)],
)
def test_job_with_fewer_chunks_than_its_submit_asked_workers_for_asks_for_a_worker_for_each_chunk(
    files: dict[str, bytes], frames: int, chunk_size: int | None, asked: int
) -> None:
    spec = replace(SPEC, frame_end=frames, chunk_size=chunk_size, max_workers=50)
    files[called_key(JOB_ID, spec.chunks()[0])] = b""

    assert len(spec.chunks()) >= asked
    assert workers_of(JOB_ID, spec, files) == Workers(rendering=0, asked=asked)


def test_workers_are_counted_by_the_marks_of_their_chunks_whatever_the_chunks_of_the_job(
    files: dict[str, bytes],
) -> None:
    files[called_key(JOB_ID, Chunk(1, 3))] = b""
    for chunk in (Chunk(1, 3), Chunk(4, 5), Chunk(6, 24)):
        files[started_key(JOB_ID, chunk)] = b"a container"
    add_frames(files, [1, 2, 3, 4])

    assert Chunk(4, 5) not in SPEC.chunks()
    assert workers_of(JOB_ID, SPEC, files).rendering == 2


def test_job_that_called_no_chunk_has_no_workers_to_tell_of(
    files: dict[str, bytes],
) -> None:
    add_frames(files, [1, 2])

    assert workers_of(JOB_ID, SPEC, files) is None


def test_keys_of_the_chunks_that_were_called_lie_beside_those_that_started() -> None:
    assert called_key(JOB_ID, Chunk(1, 8)) == f"jobs/{JOB_ID}/called/frames_0001_0008"
    assert started_key(JOB_ID, Chunk(1, 8)) == f"jobs/{JOB_ID}/started/frames_0001_0008"
