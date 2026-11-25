import json
import subprocess
import tempfile
import uuid
from collections import deque
from collections.abc import Callable
from pathlib import Path

from blendercloud import blender_scripts
from blendercloud.core.job import (
    Chunk,
    JobError,
    JobSpec,
    frame_key,
    frame_name,
    frames_prefix,
    job_prefix,
    rendered_frames,
    spec_key,
)
from blendercloud.core.storage import Storage
from blendercloud.worker.png import PngError, png_size

RENDER_SCRIPT = Path(blender_scripts.__file__).with_name("render_frames.py")
FRAME_MARKER = "blendercloud-frame "
SCENE_NAME = "scene.blend"
LOG_TAIL_LINES = 20


class RenderError(Exception):
    pass


def scene_key(snapshot_id: str) -> str:
    return f"snapshots/{snapshot_id}/{SCENE_NAME}"


def fetch_scene(storage: Storage, snapshot_id: str, directory: Path) -> Path:
    directory.mkdir()
    scene = directory / SCENE_NAME
    storage.get_file(scene_key(snapshot_id), scene)
    return scene


def render_chunk(
    storage: Storage, job_id: str, chunk: Chunk, *, blender: Path | str = "blender"
) -> list[int]:
    spec = JobSpec.from_json(storage.get(spec_key(job_id)))
    if not (
        chunk.start <= chunk.end
        and chunk.start in spec.frames
        and chunk.end in spec.frames
    ):
        raise JobError(
            f"Frames {chunk.start} to {chunk.end} are not a range inside "
            f"the job's frames {spec.frame_start} to {spec.frame_end}"
        )
    keys = [stored.key for stored in storage.list(frames_prefix(job_id))]
    done = rendered_frames(job_id, spec, keys)
    frames = [frame for frame in chunk.frames if frame not in done]
    if not frames:
        return []
    incoming = f"{job_prefix(job_id)}incoming/{uuid.uuid4().hex}/"
    stored = []

    def store(frame: int, image: Path) -> None:
        store_frame(storage, job_id, frame, image, incoming)
        stored.append(frame)

    with tempfile.TemporaryDirectory() as directory:
        scene = fetch_scene(storage, spec.snapshot_id, Path(directory) / "snapshot")
        run_blender(
            [
                str(blender),
                "--background",
                "--python-exit-code",
                "1",
                "--python",
                str(RENDER_SCRIPT),
                "--",
                spec.blender_version,
                str(scene),
                str(Path(directory) / "frames"),
                *map(str, frames),
            ],
            store,
        )
    if stored != frames:
        raise RenderError(
            f"Blender finished after frames {stored}, it was asked for {frames}"
        )
    return stored


def run_blender(command: list[str], on_frame: Callable[[int, Path], None]) -> None:
    log = deque(maxlen=LOG_TAIL_LINES)
    with subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
    ) as blender:
        try:
            for line in blender.stdout:
                _, marker, report = line.partition(FRAME_MARKER)
                if marker:
                    rendered = json.loads(report)
                    on_frame(rendered["frame"], Path(rendered["path"]))
                else:
                    log.append(line)
        except BaseException:
            blender.kill()
            raise
    if blender.returncode != 0:
        raise RenderError(
            f"Blender exited with status {blender.returncode}:\n" + "".join(log).strip()
        )


def store_frame(
    storage: Storage, job_id: str, frame: int, image: Path, incoming: str
) -> None:
    if not image.is_file():
        raise RenderError(f"Blender wrote no image for frame {frame}")
    data = image.read_bytes()
    try:
        png_size(data)
    except PngError as error:
        raise RenderError(
            f"The image Blender wrote for frame {frame} {error}"
        ) from error
    temporary = incoming + frame_name(frame)
    storage.put(temporary, data)
    storage.rename(temporary, frame_key(job_id, frame))
