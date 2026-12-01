import subprocess
import tempfile
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from pathlib import Path

from berd.core.job import (
    JobError,
    JobSpec,
    cancel_key,
    error_key,
    frame_key,
    frame_name,
    frames_prefix,
    rendered_frames,
    spec_key,
    video_key,
)
from berd.core.storage import ObjectNotFoundError, Storage
from berd.worker.png import PngError, png_size

FRAME_PATTERN = "frame_%04d.png"
VIDEO_NAME = "video.mp4"
VIDEO_FILTER = (
    "scale=out_color_matrix=bt709:out_range=tv,"
    "format=yuv420p,"
    "pad=ceil(iw/2)*2:ceil(ih/2)*2"
)
ENCODER_OPTIONS = [
    "-c:v",
    "libx264",
    "-crf",
    "18",
    "-colorspace",
    "bt709",
    "-color_primaries",
    "bt709",
    "-color_trc",
    "bt709",
    "-color_range",
    "tv",
    "-movflags",
    "+faststart",
]
MAX_FRAME_RATE_DENOMINATOR = 1001
MAX_LISTED = 10
LOG_TAIL_LINES = 20
PROGRESS_FRAME_PREFIX = "frame="
FETCHED_AT_ONCE = 8
VIDEO_STARTS = "the video starts"
FRAMES_FETCHED = "the frames are fetched"
VIDEO_ENCODED = "the video is encoded"
VIDEO_STORED = "the video is stored"


class StitchError(Exception):
    pass


def tell_nobody(what: str) -> None:
    pass


def nothing() -> None:
    pass


class FetchedFrames:
    """Frames of a job in a folder on this machine, fetched a few at a time."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.sizes: dict[int, tuple[int, int]] = {}
        self.unusable: dict[int, PngError] = {}

    def fetch(self, storage: Storage, job_id: str, frames: Iterable[int]) -> None:
        def fetch(frame: int) -> tuple[int, tuple[int, int] | PngError]:
            data = storage.get(frame_key(job_id, frame))
            try:
                size = png_size(data)
            except PngError as error:
                return frame, error
            (self.directory / frame_name(frame)).write_bytes(data)
            return frame, size

        wanted = [frame for frame in frames if frame not in self.sizes]
        with ThreadPoolExecutor(FETCHED_AT_ONCE) as pool:
            for frame, fetched in pool.map(fetch, wanted):
                if isinstance(fetched, PngError):
                    self.unusable[frame] = fetched
                else:
                    self.sizes[frame] = fetched
                    self.unusable.pop(frame, None)


def stitch(
    storage: Storage,
    job_id: str,
    *,
    ffmpeg: Path | str = "ffmpeg",
    tell: Callable[[str], object] = tell_nobody,
    fetched: FetchedFrames | None = None,
    before_the_video: Callable[[], object] = nothing,
) -> str:
    """Checks the frames of a job and encodes them into its video.

    `before_the_video` is called when the video is encoded and not yet
    stored: whoever finishes a job claims it there, before its video is.
    """
    spec = JobSpec.from_json(storage.get(spec_key(job_id)))
    if is_cancelled(storage, job_id):
        raise JobError(f"Job {job_id} is cancelled, and a cancelled job gets no video")
    tell(VIDEO_STARTS)
    try:
        with tempfile.TemporaryDirectory() as directory:
            fetched = fetched or FetchedFrames(Path(directory))
            fetch_frames(storage, job_id, spec, fetched)
            tell(FRAMES_FETCHED)
            video = Path(directory) / VIDEO_NAME
            encode(ffmpeg, spec, fetched.directory, video)
            tell(VIDEO_ENCODED)
            before_the_video()
            storage.put_file(video_key(job_id), video)
            tell(VIDEO_STORED)
    except StitchError as error:
        storage.put(error_key(job_id), str(error).encode())
        raise
    return video_key(job_id)


def is_cancelled(storage: Storage, job_id: str) -> bool:
    try:
        storage.get(cancel_key(job_id))
    except ObjectNotFoundError:
        return False
    return True


def fetch_frames(
    storage: Storage, job_id: str, spec: JobSpec, fetched: FetchedFrames
) -> None:
    keys = [stored.key for stored in storage.list(frames_prefix(job_id))]
    present = rendered_frames(job_id, spec, keys)
    missing = [str(frame) for frame in spec.frames if frame not in present]
    if missing:
        raise StitchError(
            f"{len(missing)} of {len(spec.frames)} frames are missing: "
            + listed(missing)
        )
    fetched.fetch(storage, job_id, spec.frames)
    problems = []
    video_size = None
    for frame in spec.frames:
        if frame in fetched.unusable:
            problems.append(f"frame {frame} {fetched.unusable[frame]}")
            continue
        size = fetched.sizes[frame]
        video_size = video_size or size
        if size != video_size:
            problems.append(
                f"frame {frame} is {size[0]}x{size[1]} "
                f"where earlier frames are {video_size[0]}x{video_size[1]}"
            )
    if problems:
        raise StitchError(
            f"{len(problems)} of {len(spec.frames)} frames cannot be used: "
            + listed(problems)
        )


def encode(ffmpeg: Path | str, spec: JobSpec, directory: Path, video: Path) -> None:
    rate = Fraction(spec.frame_rate).limit_denominator(MAX_FRAME_RATE_DENOMINATOR)
    completed = subprocess.run(
        [
            str(ffmpeg),
            "-loglevel",
            "error",
            "-nostdin",
            "-xerror",
            "-progress",
            "pipe:1",
            "-framerate",
            f"{rate.numerator}/{rate.denominator}",
            "-start_number",
            str(spec.frame_start),
            "-i",
            str(directory / FRAME_PATTERN),
            "-vf",
            VIDEO_FILTER,
            *ENCODER_OPTIONS,
            str(video),
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )
    progress = [
        line.removeprefix(PROGRESS_FRAME_PREFIX)
        for line in completed.stdout.splitlines()
        if line.startswith(PROGRESS_FRAME_PREFIX)
    ]
    encoded = progress[-1] if progress else "0"
    if completed.returncode != 0 or encoded != str(len(spec.frames)):
        log = completed.stderr.strip().splitlines()[-LOG_TAIL_LINES:]
        raise StitchError(
            f"ffmpeg exited with status {completed.returncode} after encoding "
            f"{encoded} of {len(spec.frames)} frames:\n" + "\n".join(log)
        )


def listed(items: Sequence[str]) -> str:
    shown = ", ".join(items[:MAX_LISTED])
    if len(items) > MAX_LISTED:
        return f"{shown} and {len(items) - MAX_LISTED} more"
    return shown
