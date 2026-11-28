import json
import queue
import subprocess
import tempfile
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable, Collection, Iterable, Iterator, Sequence
from pathlib import Path

from blendercloud import blender_scripts
from blendercloud.core.job import (
    CPU,
    Chunk,
    Device,
    JobError,
    JobSpec,
    cancel_key,
    device_record,
    device_record_key,
    frame_key,
    frame_name,
    job_prefix,
    rendered_frames,
    spec_key,
)
from blendercloud.core.snapshot import fetch_snapshot
from blendercloud.core.snapshot import scene_key as scene_key
from blendercloud.core.storage import Storage
from blendercloud.worker.cycles_log import path_tracing_device
from blendercloud.worker.png import PngError, png_size

RENDER_SCRIPT = Path(blender_scripts.__file__).with_name("render_frames.py")
FRAME_MARKER = "blendercloud-frame "
DEVICE_MARKER = "blendercloud-device "
LOG_TAIL_LINES = 20
CLOCK_SECONDS = 5.0

JOB_READ = "the job is read from storage"
SCENE_FETCHED = "the scene is fetched"
BLENDER_STARTS = "Blender starts"
FIRST_FRAME_STORED = "the first frame is stored"

OnFrame = Callable[[int, Path, str | None, Sequence[Device]], None]


def tell_nobody(what: str) -> None:
    pass


class RenderError(Exception):
    pass


class JobEndedError(JobError):
    pass


def has_ended(job_id: str) -> JobEndedError:
    return JobEndedError(
        f"Job {job_id} has ended, and a job that has ended renders no frames"
    )


def render_chunk(
    storage: Storage,
    job_id: str,
    chunk: Chunk,
    *,
    blender: Path | str = "blender",
    on_frame: Callable[[int], object] = lambda frame: None,
    tell: Callable[[str], object] = tell_nobody,
    ended_by: Collection[str] = (),
    on_clock: Callable[[], object] | None = None,
    every: float = CLOCK_SECONDS,
    gpu_backend: str | None = None,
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
    keys = [stored.key for stored in storage.list(job_prefix(job_id))]
    tell(JOB_READ)
    if cancel_key(job_id) in keys:
        raise JobError(
            f"Job {job_id} is cancelled, and a cancelled job renders no frames"
        )
    if any(key in keys for key in ended_by):
        raise has_ended(job_id)
    done = rendered_frames(job_id, spec, keys)
    frames = [frame for frame in chunk.frames if frame not in done]
    if not frames:
        return []
    incoming = f"{job_prefix(job_id)}incoming/{uuid.uuid4().hex}/"
    stored = []

    def store(
        frame: int, image: Path, scene_device: str | None, devices: Sequence[Device]
    ) -> None:
        if gpu_backend:
            require_the_gpu(gpu_backend, frame, scene_device, devices)
        if not stored and devices:
            record = device_record(scene_device, devices)
            storage.put(device_record_key(job_id, chunk, record), record)
        store_frame(storage, job_id, frame, image, incoming)
        stored.append(frame)
        on_frame(frame)
        if len(stored) == 1:
            tell(FIRST_FRAME_STORED)

    with tempfile.TemporaryDirectory() as directory:
        scene = fetch_snapshot(storage, spec.snapshot_id, Path(directory) / "snapshot")
        tell(SCENE_FETCHED)
        tell(BLENDER_STARTS)
        run_blender(
            [
                str(blender),
                "--background",
                "--log",
                "cycles",
                "--log-level",
                "info",
                "--python-exit-code",
                "1",
                "--python",
                str(RENDER_SCRIPT),
                "--",
                *(["--gpu-backend", gpu_backend] if gpu_backend else []),
                spec.blender_version,
                str(scene),
                str(Path(directory) / "frames"),
                *map(str, frames),
            ],
            store,
            on_clock,
            every,
        )
    if stored != frames:
        raise RenderError(
            f"Blender finished after frames {stored}, it was asked for {frames}"
        )
    return stored


def require_the_gpu(
    backend: str, frame: int, scene_device: str | None, devices: Sequence[Device]
) -> None:
    """Refuses a frame of a job with a GPU that the GPU did not render.

    A Cycles frame has to come from `backend`. A frame Blender drew, of a scene
    without a device setting, has to come from a card and not from software.
    """
    rendered_on = ", ".join(f'{device.type} "{device.name}"' for device in devices)
    if scene_device:
        if not any(device.type == backend for device in devices):
            raise RenderError(
                f"The job renders on a GPU with {backend}, and Cycles rendered "
                f"frame {frame} on {rendered_on or 'a device it did not report'}. "
                "The frame is not stored."
            )
    elif devices and all(device.type == CPU for device in devices):
        raise RenderError(
            f"The job was given a GPU, and Blender drew frame {frame} in software, "
            f"on {rendered_on}, and not with the card. The frame is not stored."
        )


class Tick:
    pass


TICK = Tick()
END_OF_OUTPUT = object()


def lines_and_ticks(
    output: Iterable[str], every: float, clock: Callable[[], float] = time.monotonic
) -> Iterator[str | Tick]:
    """The lines of an output as they come, and a tick each time `every` seconds passed.

    Another thread reads the output, so a tick comes also while no line does.
    """
    lines: queue.SimpleQueue = queue.SimpleQueue()

    def read() -> None:
        try:
            for line in output:
                lines.put(line)
        except BaseException as error:
            lines.put(error)
        else:
            lines.put(END_OF_OUTPUT)

    threading.Thread(target=read, daemon=True).start()
    ticked = clock()
    while True:
        try:
            line = lines.get(timeout=max(0.0, ticked + every - clock()))
        except queue.Empty:
            line = None
        if clock() - ticked >= every:
            yield TICK
            ticked = clock()
        if line is END_OF_OUTPUT:
            return
        if isinstance(line, BaseException):
            raise line
        if line is not None:
            yield line


def run_blender(
    command: list[str],
    on_frame: OnFrame,
    on_clock: Callable[[], object] | None = None,
    every: float = CLOCK_SECONDS,
) -> None:
    log = deque(maxlen=LOG_TAIL_LINES)
    devices: list[Device] = []
    with subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
    ) as blender:
        output = blender.stdout
        if on_clock is not None:
            output = lines_and_ticks(blender.stdout, every)
        try:
            for line in output:
                if isinstance(line, Tick):
                    on_clock()
                    continue
                _, marker, report = line.partition(FRAME_MARKER)
                if marker:
                    rendered = json.loads(report)
                    on_frame(
                        rendered["frame"],
                        Path(rendered["path"]),
                        rendered["scene_device"],
                        devices,
                    )
                    devices = []
                else:
                    log.append(line)
                    if device := reported_device(line):
                        devices.append(device)
        except BaseException:
            blender.kill()
            raise
    if blender.returncode != 0:
        raise RenderError(
            f"Blender exited with status {blender.returncode}:\n" + "".join(log).strip()
        )


def reported_device(line: str) -> Device | None:
    _, marker, report = line.partition(DEVICE_MARKER)
    if marker:
        return Device(**json.loads(report))
    return path_tracing_device(line)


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
