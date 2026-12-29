import functools
import io
import shutil
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from modal.exception import AuthError
from PIL import Image

from berd import job_cost
from berd.backends.base import CannotRunJobError, RenderBackend, job_status
from berd.blender_executable import BLENDER_VARIABLE, ENGINES_THAT_DRAW
from berd.blender_executable import chosen_blender as chosen_executable
from berd.core.job import (
    RUNNING,
    SIDES,
    JobError,
    JobSpec,
    JobState,
    JobStatus,
    are_samples,
    frame_key,
    frames_asked,
    frames_prefix,
    is_a_frame,
    not_samples,
    rendered_frames,
    resolution_asked,
    spec_key,
    video_key,
)
from berd.core.live_blender import (
    NOTHING_LISTENS,
    BlenderError,
    BlenderUnreachableError,
    LiveBlender,
)
from berd.core.look import Look, Mode
from berd.core.look import look as look_at_blender
from berd.core.modal_sign_in import not_signed_in
from berd.core.modal_storage import NoAnswerError
from berd.core.snapshot import (
    Manifest,
    PreflightError,
    read_manifest,
    save_snapshot,
    save_snapshot_of_file,
)
from berd.core.storage import InvalidKeyError, ObjectNotFoundError, Storage
from berd.workstation_blender import (
    NO_WORKSTATION,
    WorkstationBlender,
    chosen_blender,
)

ENGINES_WITH_SAMPLES = ("CYCLES", "BLENDER_EEVEE")
WORKBENCH = "BLENDER_WORKBENCH"
DEFAULT_LINK_LIFETIME = timedelta(hours=1)
PREVIEW_SIZES = range(512, 1025)
DEFAULT_PREVIEW_SIZE = PREVIEW_SIZES[-1]
JPEG_QUALITY = 85
MAX_WAIT_SECONDS = 30
WAITS = range(MAX_WAIT_SECONDS + 1)
WAIT_POLL_SECONDS = 0.5
SAVE_AGAIN = "No snapshot was saved, and saving again is safe: it makes a new snapshot."


class OperationError(Exception):
    pass


@dataclass(frozen=True)
class Preview:
    job_id: str
    frame: int
    image: bytes
    width: int
    height: int


def naming_a_way_to_a_blender[**P, T](
    no_blender: str, no_workstation: str
) -> Callable[[Callable[P, T]], Callable[P, T]]:
    def naming(work: Callable[P, T]) -> Callable[P, T]:
        @functools.wraps(work)
        def named(*arguments: P.args, **options: P.kwargs) -> T:
            try:
                return work(*arguments, **options)
            except AuthError as error:
                raise OperationError(not_signed_in(error)) from error
            except BlenderUnreachableError as error:
                told = str(error)
                if told.startswith(NOTHING_LISTENS):
                    raise OperationError(told + no_blender) from error
                if told.startswith(NO_WORKSTATION):
                    raise OperationError(told + no_workstation) from error
                raise

        return named

    return naming


def look(mode: Mode) -> Look:
    return look_at_blender(mode, chosen_blender())


def run_python(code: str) -> dict[str, Any]:
    try:
        return {"result": chosen_blender().run(code)}
    except BlenderError as error:
        traceback = "\n".join(getattr(error, "__notes__", [])).strip()
        raise OperationError(traceback or str(error)) from error


def snapshot(
    storage: Storage,
    blender: LiveBlender | WorkstationBlender | None = None,
    *,
    scene: Path | None = None,
    project: Path | None = None,
    force: bool = False,
) -> dict[str, Any]:
    if scene is None and blender is None:
        try:
            blender = chosen_blender()
        except ValueError as error:
            raise OperationError(str(error)) from error
    here = project and project.expanduser()
    try:
        if scene is not None:
            saved = save_snapshot_of_file(
                storage,
                scene.expanduser(),
                blender_for_a_scene_file(),
                project=here,
                force=force,
            )
        elif isinstance(blender, WorkstationBlender):
            saved = blender.save_snapshot(storage, project=project, force=force)
        else:
            saved = save_snapshot(storage, blender, project=here, force=force)
    except NoAnswerError as error:
        raise OperationError(f"{error} {SAVE_AGAIN}") from error
    return summary(saved)


def blender_for_a_scene_file() -> Path | str:
    blender = chosen_executable()
    if shutil.which(str(blender)) is None:
        raise OperationError(
            f"Blender was not found as {str(blender)!r}, and a snapshot of a scene "
            "file is made by a Blender on this machine. Run `berd blender install`, "
            "which installs the Blender berd is pinned to, or set "
            f"{BLENDER_VARIABLE} to a Blender executable."
        )
    return blender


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


def frames_of_the_job(manifest: Manifest, asked: str | None) -> tuple[int, int]:
    """The frames a job renders: those of the scene, or the ones asked for among them."""
    of_the_scene = manifest.frame_start, manifest.frame_end
    if not asked:
        return of_the_scene
    try:
        first, last = frames_asked(asked)
    except JobError as error:
        raise OperationError(f"{error}.") from error
    if not of_the_scene[0] <= first <= last <= of_the_scene[1]:
        named = f"frame {first} is" if first == last else f"{first} to {last} are"
        raise OperationError(
            f"Snapshot {manifest.snapshot_id} has the frames {of_the_scene[0]} to "
            f"{of_the_scene[1]}, and {named} not among them. Ask for frames from "
            f"{of_the_scene[0]} to {of_the_scene[1]}, or name none, which renders "
            "them all."
        )
    return first, last


def resolution_of_the_job(
    manifest: Manifest, asked: str | None
) -> tuple[int, int] | None:
    """The resolution a job renders at, when it is another than the scene's.

    A share is of the resolution the manifest of the snapshot has for the
    scene, each side rounded down, as Blender does with its own percentage.
    """
    if not asked:
        return None
    try:
        resolution = resolution_asked(asked)
    except JobError as error:
        raise OperationError(f"{error}.") from error
    if not isinstance(resolution, int):
        return resolution
    of_the_scene = manifest.resolution
    width, height = (side * resolution // 100 for side in of_the_scene)
    if not is_a_frame(width, height):
        raise OperationError(
            f"{resolution}% of the {of_the_scene[0]} by {of_the_scene[1]} of snapshot "
            f"{manifest.snapshot_id} is {width} by {height}, and a frame is {SIDES}. "
            "Ask for another share, or for a width and a height, as 1280x720."
        )
    return width, height


def samples_of_the_job(manifest: Manifest, asked: int | None) -> int | None:
    """The samples a job renders with, when it is another number than the scene's.

    Cycles and EEVEE render with a number of samples. A snapshot that renders
    with another engine takes none.
    """
    if not asked:
        return None
    if not are_samples(asked):
        raise OperationError(f"{not_samples(asked)}.")
    if manifest.engine not in ENGINES_WITH_SAMPLES:
        engine = ENGINES_THAT_DRAW.get(manifest.engine, manifest.engine)
        why = (
            "Workbench has no such number"
            if manifest.engine == WORKBENCH
            else "berd knows the samples of no other engine"
        )
        raise OperationError(
            f"Snapshot {manifest.snapshot_id} renders with {engine}, and a job is "
            f"given a number of samples for Cycles and EEVEE only: {why}. "
            "Submit the snapshot without samples."
        )
    return asked


def submit(
    storage: Storage,
    backend: RenderBackend,
    snapshot_id: str,
    frames: str | None = None,
    resolution: str | None = None,
    samples: int | None = None,
) -> dict[str, Any]:
    """Starts a job that renders a snapshot.

    It renders every frame of the scene, or the `frames` asked for, at the
    resolution of the scene, or at the `resolution` asked for, with the samples
    of the scene, or with the `samples` asked for.
    """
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
    frame_start, frame_end = frames_of_the_job(manifest, frames)
    width, height = resolution_of_the_job(manifest, resolution) or (None, None)
    spec = JobSpec(
        snapshot_id=snapshot_id,
        blender_version=manifest.blender_version,
        frame_start=frame_start,
        frame_end=frame_end,
        frame_rate=manifest.frame_rate,
        chunk_size=None,
        width=width,
        height=height,
        samples=samples_of_the_job(manifest, samples),
    )
    try:
        backend.check(spec)
    except CannotRunJobError as error:
        raise OperationError(str(error)) from error
    job_id = backend.submit(spec)
    try:
        spec = JobSpec.from_json(storage.get(spec_key(job_id)))
    except NoAnswerError as error:
        raise OperationError(
            f"Job {job_id} is submitted and renders, and Modal did not answer when "
            f"the job was read back. Do not submit again: ask for the status of "
            f"job {job_id}."
        ) from error
    return {
        "job_id": job_id,
        "snapshot_id": spec.snapshot_id,
        "frame_start": spec.frame_start,
        "frame_end": spec.frame_end,
        "frame_rate": spec.frame_rate,
        "resolution": list(spec.resolution or manifest.resolution),
        "samples": spec.samples,
        "max_workers": spec.max_workers,
        "max_cost": spec.max_cost,
        "gpu": spec.gpu,
    }


def status(storage: Storage, job_id: str, wait_seconds: int = 0) -> dict[str, Any]:
    if wait_seconds not in WAITS:
        raise OperationError(
            f"A wait is {WAITS[0]} to {MAX_WAIT_SECONDS} seconds, not {wait_seconds}. "
            "To wait longer, call again."
        )
    deadline = time.monotonic() + wait_seconds
    with known_job(job_id):
        first = found = job_status(storage, job_id)
        while not ends_wait(first, found) and (left := deadline - time.monotonic()) > 0:
            time.sleep(min(WAIT_POLL_SECONDS, left))
            found = job_status(storage, job_id)
    return described(job_id, job_cost.with_its_count(storage, job_id, found))


def ends_wait(first: JobStatus, found: JobStatus) -> bool:
    return (
        found.state not in RUNNING
        or found.state is not first.state
        or estimate_of(found) != estimate_of(first)
    )


def estimate_of(status: JobStatus) -> tuple[int | None, float | None]:
    return status.estimated_seconds, status.estimated_cost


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
