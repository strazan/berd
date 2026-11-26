import io
import os
import re
import shutil
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from PIL import Image

from blendercloud.backends.base import RenderBackend, job_status
from blendercloud.backends.local import LocalBackend
from blendercloud.core.job import (
    JobSpec,
    JobState,
    JobStatus,
    frame_key,
    frames_prefix,
    rendered_frames,
    spec_key,
    video_key,
)
from blendercloud.core.live_blender import LiveBlender
from blendercloud.core.local_storage import LocalFolderStorage
from blendercloud.core.snapshot import (
    Manifest,
    PreflightError,
    read_manifest,
    save_snapshot,
)
from blendercloud.core.storage import InvalidKeyError, ObjectNotFoundError, Storage
from blendercloud.worker.cli import BLENDER_VARIABLE, STORAGE_VARIABLE

FFMPEG_VARIABLE = "BLENDERCLOUD_FFMPEG"
DEFAULT_STORAGE_FOLDER = "blendercloud"
DEFAULT_LINK_LIFETIME = timedelta(hours=1)
PREVIEW_SIZES = range(512, 1025)
DEFAULT_PREVIEW_SIZE = PREVIEW_SIZES[-1]
JPEG_QUALITY = 85
VIDEO_ENCODER = "libx264"
MAX_WAIT_SECONDS = 30
WAITS = range(MAX_WAIT_SECONDS + 1)
WAIT_POLL_SECONDS = 0.5
RUNNING = (JobState.RENDERING, JobState.STITCHING)
TOOL_SECONDS = 60
BLENDER_VERSION = re.compile(r"^Blender (\d+\.\d+\.\d+)", re.MULTILINE)
LISTED_VIDEO_ENCODER = re.compile(rf"^\s*V\S*\s+{VIDEO_ENCODER}\s", re.MULTILINE)


class OperationError(Exception):
    pass


@dataclass(frozen=True)
class Preview:
    job_id: str
    frame: int
    image: bytes
    width: int
    height: int


def local_storage(folder: Path | str | None = None) -> LocalFolderStorage:
    folder = (
        folder
        or os.environ.get(STORAGE_VARIABLE)
        or Path.home() / DEFAULT_STORAGE_FOLDER
    )
    return LocalFolderStorage(Path(folder).expanduser())


def local_backend(
    storage: Storage,
    blender: Path | str | None = None,
    ffmpeg: Path | str | None = None,
) -> LocalBackend:
    return LocalBackend(
        storage,
        blender=blender or os.environ.get(BLENDER_VARIABLE) or "blender",
        ffmpeg=ffmpeg or os.environ.get(FFMPEG_VARIABLE) or "ffmpeg",
    )


def snapshot(
    storage: Storage,
    blender: LiveBlender | None = None,
    *,
    project: Path | None = None,
    force: bool = False,
) -> dict[str, Any]:
    if blender is None:
        try:
            blender = LiveBlender.from_environment()
        except ValueError as error:
            raise OperationError(str(error)) from error
    return summary(save_snapshot(storage, blender, project=project, force=force))


def summary(manifest: Manifest) -> dict[str, Any]:
    fields = asdict(manifest)
    del fields["files"]
    return fields


def not_ready(error: PreflightError, way_out: str) -> OperationError:
    lines = [
        "The scene is not ready to render on a worker.",
        *(f"{finding.severity}: {finding.message}" for finding in error.findings),
        way_out,
    ]
    return OperationError("\n".join(lines))


def submit(storage: Storage, backend: LocalBackend, snapshot_id: str) -> dict[str, Any]:
    try:
        manifest = read_manifest(storage, snapshot_id)
    except (ObjectNotFoundError, InvalidKeyError) as error:
        raise OperationError(
            f"There is no snapshot {snapshot_id}. Save a snapshot of the scene first."
        ) from error
    if manifest.frame_step != 1:
        raise OperationError(
            f"Snapshot {snapshot_id} has a frame step of {manifest.frame_step}, "
            "and a job renders every frame of its range. "
            "Set the frame step of the scene to 1 and save a new snapshot."
        )
    spec = JobSpec(
        snapshot_id=snapshot_id,
        blender_version=manifest.blender_version,
        frame_start=manifest.frame_start,
        frame_end=manifest.frame_end,
        frame_rate=manifest.frame_rate,
    )
    check_tools(backend, spec.blender_version)
    return {
        "job_id": backend.submit(spec),
        "snapshot_id": spec.snapshot_id,
        "frame_start": spec.frame_start,
        "frame_end": spec.frame_end,
        "frame_rate": spec.frame_rate,
    }


def check_tools(backend: LocalBackend, blender_version: str) -> None:
    blender, ffmpeg = str(backend.blender), str(backend.ffmpeg)
    if shutil.which(blender) is None:
        raise OperationError(
            f"Blender was not found as {blender!r}. "
            f"Set {BLENDER_VARIABLE} to the Blender executable."
        )
    found = BLENDER_VERSION.search(answer_of(blender, "--version"))
    if found is None:
        raise OperationError(
            f"{blender} did not report a Blender version. "
            f"Set {BLENDER_VARIABLE} to the Blender executable."
        )
    if found[1] != blender_version:
        raise OperationError(
            f"{blender} is Blender {found[1]}, and the snapshot was saved with "
            f"Blender {blender_version}. A snapshot renders with the version that "
            f"saved it. Set {BLENDER_VARIABLE} to a Blender {blender_version}."
        )
    if shutil.which(ffmpeg) is None:
        raise OperationError(
            f"ffmpeg was not found as {ffmpeg!r}. "
            f"Install ffmpeg, or set {FFMPEG_VARIABLE} to its executable."
        )
    if not LISTED_VIDEO_ENCODER.search(answer_of(ffmpeg, "-hide_banner", "-encoders")):
        raise OperationError(
            f"{ffmpeg} does not list the encoder {VIDEO_ENCODER}, "
            "which the video is made with. "
            f"Set {FFMPEG_VARIABLE} to an ffmpeg that has it."
        )


def answer_of(tool: str, *arguments: str) -> str:
    try:
        return subprocess.run(
            [tool, *arguments],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            encoding="utf-8",
            errors="replace",
            timeout=TOOL_SECONDS,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def status(storage: Storage, job_id: str, wait_seconds: int = 0) -> dict[str, Any]:
    if wait_seconds not in WAITS:
        raise OperationError(
            f"A wait is {WAITS[0]} to {MAX_WAIT_SECONDS} seconds, not {wait_seconds}. "
            "To wait longer, call again."
        )
    deadline = time.monotonic() + wait_seconds
    with known_job(job_id):
        first = found = job_status(storage, job_id)
        while not moved_on(first, found) and (left := deadline - time.monotonic()) > 0:
            time.sleep(min(WAIT_POLL_SECONDS, left))
            found = job_status(storage, job_id)
    return described(job_id, found)


def moved_on(first: JobStatus, found: JobStatus) -> bool:
    return found.state not in RUNNING or (found.state, found.frames_done) != (
        first.state,
        first.frames_done,
    )


def cancel(backend: RenderBackend, job_id: str) -> dict[str, Any]:
    with known_job(job_id):
        backend.cancel(job_id)
        return described(job_id, backend.status(job_id))


def fetch_preview(
    storage: Storage,
    job_id: str,
    frame: int | None = None,
    size: int = DEFAULT_PREVIEW_SIZE,
) -> Preview:
    if size not in PREVIEW_SIZES:
        raise OperationError(
            f"A preview is {PREVIEW_SIZES[0]} to {PREVIEW_SIZES[-1]} pixels "
            f"on its longer side, not {size}."
        )
    with known_job(job_id):
        spec = JobSpec.from_json(storage.get(spec_key(job_id)))
    keys = [stored.key for stored in storage.list(frames_prefix(job_id))]
    rendered = rendered_frames(job_id, spec, keys)
    if frame is None:
        if not rendered:
            raise OperationError(f"No frame of job {job_id} is rendered yet.")
        frame = max(rendered)
    elif frame not in spec.frames:
        raise OperationError(
            f"Job {job_id} renders frames {spec.frame_start} to {spec.frame_end}, "
            f"and {frame} is not one of them."
        )
    elif frame not in rendered:
        raise OperationError(
            f"Frame {frame} of job {job_id} is not rendered yet: "
            f"{len(rendered)} of {len(spec.frames)} frames are done."
        )
    image, (width, height) = downscaled(storage.get(frame_key(job_id, frame)), size)
    return Preview(job_id=job_id, frame=frame, image=image, width=width, height=height)


def fetch_video(
    storage: Storage, job_id: str, expires_in: timedelta = DEFAULT_LINK_LIFETIME
) -> dict[str, Any]:
    with known_job(job_id):
        spec = JobSpec.from_json(storage.get(spec_key(job_id)))
        found = job_status(storage, job_id)
    if found.state is not JobState.DONE:
        raise OperationError(f"Job {job_id} has no video: {without_video(found)}")
    key = video_key(job_id)
    link = storage.link(key, expires_in)
    expires_at = datetime.now(UTC) + expires_in
    (size,) = (stored.size for stored in storage.list(key) if stored.key == key)
    return {
        "job_id": job_id,
        "link": link,
        "size": size,
        "duration": round(len(spec.frames) / spec.frame_rate, 3),
        "expires_at": expires_at.isoformat(timespec="seconds"),
    }


def without_video(found: JobStatus) -> str:
    progress = f"{found.frames_done} of {found.frames_total} frames"
    if found.state is JobState.FAILED:
        return f"it failed after {progress}. {found.last_error}"
    if found.state is JobState.CANCELLED:
        return f"it was cancelled after {progress}."
    return f"it is {found.state}, {progress} are done."


@contextmanager
def known_job(job_id: str) -> Iterator[None]:
    try:
        yield
    except ObjectNotFoundError as error:
        raise OperationError(f"There is no job {job_id}.") from error


def described(job_id: str, found: JobStatus) -> dict[str, Any]:
    return {"job_id": job_id, **asdict(found), "state": found.state.value}


def downscaled(png: bytes, size: int) -> tuple[bytes, tuple[int, int]]:
    with Image.open(io.BytesIO(png)) as frame:
        frame.load()
        if frame.mode.startswith("I;16"):
            frame = frame.point(lambda value: value / 256).convert("L")
        if "A" in frame.getbands():
            frame = frame.convert("RGBA")
            black = Image.new("RGBA", frame.size, (0, 0, 0, 255))
            frame = Image.alpha_composite(black, frame)
        if frame.mode != "L":
            frame = frame.convert("RGB")
        frame.thumbnail((size, size), Image.Resampling.LANCZOS)
        jpeg = io.BytesIO()
        frame.save(jpeg, format="JPEG", quality=JPEG_QUALITY)
        return jpeg.getvalue(), frame.size
