import struct
import zlib
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from blendercloud.core.job import (
    MAX_FRAME,
    JobError,
    JobSpec,
    JobState,
    JobStatus,
    cancel_key,
    error_key,
    frame_key,
    frame_name,
    job_prefix,
    spec_key,
    status_from_keys,
    video_key,
)
from blendercloud.core.local_storage import LocalFolderStorage
from blendercloud.core.storage import Storage
from blendercloud.worker.stitch import FRAME_PATTERN, StitchError, stitch

JOB_ID = "3f9a1c0b77e2"
SPEC = JobSpec(
    snapshot_id="launch-20261125",
    blender_version="5.2.5",
    frame_start=1,
    frame_end=6,
    frame_rate=24,
)
SIZE = (64, 48)
RED = (200, 30, 30)
COLOR_TOLERANCE = 6
NO_FFMPEG = "ffmpeg-must-not-start"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
FAILS_AFTER_ENCODING_SIX_FRAMES = """#!/bin/sh
for video; do :; done
: > "$video"
echo frame=6
echo "disk full" >&2
exit 1
"""


def png_chunk(kind: bytes, body: bytes) -> bytes:
    checksum = zlib.crc32(kind + body)
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", checksum)


def png_header(size: tuple[int, int]) -> bytes:
    return png_chunk(b"IHDR", struct.pack(">IIBBBBB", *size, 8, 2, 0, 0, 0))


def png(color: tuple[int, int, int], size: tuple[int, int] = SIZE) -> bytes:
    width, height = size
    row = b"\x00" + bytes(color) * width
    return (
        PNG_SIGNATURE
        + png_header(size)
        + png_chunk(b"IDAT", zlib.compress(row * height))
        + png_chunk(b"IEND", b"")
    )


def with_damaged_pixels(image: bytes) -> bytes:
    position = image.index(b"IDAT") + 8
    return image[:position] + bytes([image[position] ^ 0xFF]) + image[position + 1 :]


def shade(spec: JobSpec, frame: int) -> int:
    return 40 + 30 * (frame - spec.frame_start)


def gray(spec: JobSpec, frame: int) -> bytes:
    return png((shade(spec, frame),) * 3)


def near(value: int) -> set[int]:
    return set(range(value - COLOR_TOLERANCE, value + COLOR_TOLERANCE + 1))


def add_job(storage: Storage, spec: JobSpec = SPEC) -> JobSpec:
    storage.put(spec_key(JOB_ID), spec.to_json().encode())
    for frame in spec.frames:
        storage.put(frame_key(JOB_ID, frame), gray(spec, frame))
    return spec


def status(storage: Storage) -> JobStatus:
    spec = JobSpec.from_json(storage.get(spec_key(JOB_ID)))
    keys = [stored.key for stored in storage.list(job_prefix(JOB_ID))]
    error = None
    if error_key(JOB_ID) in keys:
        error = storage.get(error_key(JOB_ID)).decode()
    return status_from_keys(JOB_ID, spec, keys, error)


def assert_stitch_fails(storage: Storage, ffmpeg: Path | str, message: str) -> None:
    with pytest.raises(StitchError, match=message) as failure:
        stitch(storage, JOB_ID, ffmpeg=ffmpeg)

    failed = status(storage)
    assert (failed.state, failed.last_error) == (JobState.FAILED, str(failure.value))


@pytest.fixture
def storage(tmp_path: Path) -> Storage:
    return LocalFolderStorage(tmp_path / "storage")


@pytest.fixture
def stitched(storage: Storage, ffmpeg: Path, tmp_path: Path) -> Callable[[], Path]:
    def stitch_job() -> Path:
        key = stitch(storage, JOB_ID, ffmpeg=ffmpeg)
        assert key == video_key(JOB_ID)
        video = tmp_path / "stitched.mp4"
        storage.get_file(key, video)
        return video

    return stitch_job


def test_stitch_makes_a_video_of_every_frame_in_order(
    storage: Storage,
    stitched: Callable[[], Path],
    probe_video: Callable[[Path], dict[str, Any]],
    read_pixels: Callable[[Path], bytes],
) -> None:
    spec = add_job(storage)

    video = stitched()

    assert status(storage) == JobStatus(JobState.DONE, 6, 6)
    assert probe_video(video) == {
        "codec_name": "h264",
        "pix_fmt": "yuv420p",
        "width": 64,
        "height": 48,
        "r_frame_rate": "24/1",
        "nb_read_frames": "6",
        "color_space": "bt709",
    }
    pixels = read_pixels(video)
    frame_bytes = len(pixels) // len(spec.frames)
    for index, frame in enumerate(spec.frames):
        shown = pixels[index * frame_bytes : (index + 1) * frame_bytes]
        assert set(shown) <= near(shade(spec, frame))


@pytest.mark.parametrize(
    ("frame_rate", "video_rate"),
    [
        (30, "30/1"),
        (12.5, "25/2"),
        (29.97, "2997/100"),
        (30 / 1.001, "30000/1001"),
    ],
)
def test_video_plays_at_the_frame_rate_of_the_job(
    storage: Storage,
    stitched: Callable[[], Path],
    probe_video: Callable[[Path], dict[str, Any]],
    frame_rate: float,
    video_rate: str,
) -> None:
    add_job(storage, replace(SPEC, frame_rate=frame_rate))

    assert probe_video(stitched())["r_frame_rate"] == video_rate


@pytest.mark.parametrize("frame", [0, 7, 9999, 10000, MAX_FRAME])
def test_ffmpeg_pattern_names_frames_as_storage_does(frame: int) -> None:
    assert FRAME_PATTERN % frame == frame_name(frame)


def test_frame_numbers_beyond_four_digits_are_stitched_in_order(
    storage: Storage,
    stitched: Callable[[], Path],
    read_pixels: Callable[[Path], bytes],
) -> None:
    spec = add_job(storage, replace(SPEC, frame_start=9998, frame_end=10001))

    pixels = read_pixels(stitched())

    frame_bytes = len(pixels) // len(spec.frames)
    for index, frame in enumerate(spec.frames):
        shown = pixels[index * frame_bytes : (index + 1) * frame_bytes]
        assert set(shown) <= near(shade(spec, frame))


def test_colors_survive_the_encoding(
    storage: Storage,
    stitched: Callable[[], Path],
    read_pixels: Callable[[Path], bytes],
) -> None:
    add_job(storage)
    for frame in SPEC.frames:
        storage.put(frame_key(JOB_ID, frame), png(RED))

    pixels = read_pixels(stitched())

    for channel, expected in enumerate(RED):
        assert set(pixels[channel::3]) <= near(expected)


def test_frames_with_odd_dimensions_are_padded_to_even_ones(
    storage: Storage,
    stitched: Callable[[], Path],
    probe_video: Callable[[Path], dict[str, Any]],
) -> None:
    add_job(storage)
    for frame in SPEC.frames:
        storage.put(frame_key(JOB_ID, frame), png(RED, (63, 47)))

    video = probe_video(stitched())

    assert (video["width"], video["height"], video["nb_read_frames"]) == (64, 48, "6")


@pytest.mark.parametrize("frames", [SPEC.frames, (1, 2, 4, 6)])
def test_stitch_of_a_cancelled_job_is_refused_and_starts_no_ffmpeg(
    storage: Storage, frames: Sequence[int]
) -> None:
    storage.put(spec_key(JOB_ID), SPEC.to_json().encode())
    for frame in frames:
        storage.put(frame_key(JOB_ID, frame), gray(SPEC, frame))
    storage.put(cancel_key(JOB_ID), b"")
    before = [stored.key for stored in storage.list()]

    with pytest.raises(JobError) as refused:
        stitch(storage, JOB_ID, ffmpeg=NO_FFMPEG)

    assert str(refused.value) == (
        f"Job {JOB_ID} is cancelled, and a cancelled job gets no video"
    )
    assert [stored.key for stored in storage.list()] == before
    assert status(storage) == JobStatus(JobState.CANCELLED, len(frames), 6)


def test_missing_frames_block_the_stitch(storage: Storage) -> None:
    storage.put(spec_key(JOB_ID), SPEC.to_json().encode())
    for frame in (1, 2, 4, 6):
        storage.put(frame_key(JOB_ID, frame), gray(SPEC, frame))

    assert_stitch_fails(storage, NO_FFMPEG, "2 of 6 frames are missing: 3, 5$")


def test_long_list_of_missing_frames_is_cut_short(storage: Storage) -> None:
    storage.put(spec_key(JOB_ID), replace(SPEC, frame_end=300).to_json().encode())

    assert_stitch_fails(
        storage,
        NO_FFMPEG,
        "300 of 300 frames are missing: 1, 2, 3, 4, 5, 6, 7, 8, 9, 10 and 290 more$",
    )


@pytest.mark.parametrize(
    ("bad_frame", "message"),
    [
        (b"", "is not a PNG image"),
        (b"rendered earlier", "is not a PNG image"),
        (PNG_SIGNATURE, "is a PNG image cut short"),
        (png(RED)[:-1], "is a PNG image cut short"),
        (png(RED)[:50], "is a PNG image cut short"),
        (with_damaged_pixels(png(RED)), "is a PNG image with damaged data"),
        (
            PNG_SIGNATURE + png_chunk(b"IDAT", b"") + png_chunk(b"IEND", b""),
            "is a PNG image without a header",
        ),
        (
            PNG_SIGNATURE + png_header(SIZE) + png_chunk(b"IEND", b""),
            "is a PNG image without pixels",
        ),
        (png(RED, (32, 32)), "is 32x32 where earlier frames are 64x48"),
    ],
)
def test_bad_frame_blocks_the_stitch(
    storage: Storage, bad_frame: bytes, message: str
) -> None:
    add_job(storage)
    storage.put(frame_key(JOB_ID, 3), bad_frame)

    assert_stitch_fails(
        storage, NO_FFMPEG, f"1 of 6 frames cannot be used: frame 3 {message}$"
    )


def test_every_bad_frame_is_named(storage: Storage) -> None:
    add_job(storage)
    storage.put(frame_key(JOB_ID, 2), b"")
    storage.put(frame_key(JOB_ID, 5), png(RED, (32, 32)))

    assert_stitch_fails(
        storage,
        NO_FFMPEG,
        "2 of 6 frames cannot be used: frame 2 is not a PNG image, "
        "frame 5 is 32x32 where earlier frames are 64x48$",
    )


def test_frame_only_ffmpeg_finds_broken_blocks_the_stitch(
    storage: Storage, ffmpeg: Path
) -> None:
    add_job(storage)
    undecodable = (
        PNG_SIGNATURE
        + png_header(SIZE)
        + png_chunk(b"IDAT", b"not compressed pixels")
        + png_chunk(b"IEND", b"")
    )
    storage.put(frame_key(JOB_ID, 3), undecodable)

    assert_stitch_fails(storage, ffmpeg, "after encoding [0-5] of 6 frames")


def test_ffmpeg_that_fails_after_encoding_every_frame_blocks_the_stitch(
    storage: Storage, tmp_path: Path
) -> None:
    add_job(storage)
    stand_in = tmp_path / "ffmpeg"
    stand_in.write_text(FAILS_AFTER_ENCODING_SIX_FRAMES)
    stand_in.chmod(0o755)

    assert_stitch_fails(
        storage,
        stand_in,
        "exited with status 1 after encoding 6 of 6 frames:\ndisk full$",
    )


def test_stitch_after_the_bad_frame_is_replaced_finishes_the_job(
    storage: Storage, stitched: Callable[[], Path]
) -> None:
    add_job(storage)
    storage.put(frame_key(JOB_ID, 3), b"")
    with pytest.raises(StitchError):
        stitched()
    storage.put(frame_key(JOB_ID, 3), gray(SPEC, 3))

    stitched()

    assert status(storage) == JobStatus(JobState.DONE, 6, 6)
