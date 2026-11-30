import json
import queue
import subprocess
import tempfile
import threading
import time
from collections import deque
from collections.abc import (
    Callable,
    Collection,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from dataclasses import dataclass
from pathlib import Path

from berd import blender_scripts
from berd.core.job import (
    CPU,
    Chunk,
    Device,
    JobError,
    JobSpec,
    cancel_key,
    device_record,
    device_record_key,
    frame_key,
    job_prefix,
    rendered_frames,
    spec_key,
)
from berd.core.snapshot import fetch_snapshot
from berd.core.snapshot import scene_key as scene_key
from berd.core.storage import Storage
from berd.worker.cycles_log import path_tracing_device
from berd.worker.png import PngError, png_size

RENDER_SCRIPT = Path(blender_scripts.__file__).with_name("render_frames.py")
FRAME_MARKER = "berd-frame "
DEVICE_MARKER = "berd-device "
LOG_TAIL_LINES = 20
CLOCK_SECONDS = 5.0

JOB_READ = "the job is read from storage"
SCENE_FETCHED = "the scene is fetched"
BLENDER_STARTS = "Blender starts"
FIRST_FRAME_STORED = "the first frame is stored"


@dataclass(frozen=True)
class Rendered:
    frame: int
    image: Path
    scene_device: str | None
    devices: Sequence[Device]
    at: float


OnFrames = Callable[[Sequence[Rendered]], None]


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
    on_frame: Callable[[int, float], object] = lambda frame, rendered_at: None,
    tell: Callable[[str], object] = tell_nobody,
    ended_by: Collection[str] = (),
    on_clock: Callable[[], object] | None = None,
    every: float = CLOCK_SECONDS,
    gpu_backend: str | None = None,
    clock: Callable[[], float] = time.monotonic,
    beside_the_frames: Callable[[], Mapping[str, bytes]] = dict,
) -> list[int]:
    """Renders the frames of a chunk that storage lacks, and stores them.

    Blender renders on while a frame is stored, so the frames that came in the
    meantime are stored together. `on_frame` gets each stored frame with the
    time of `clock` at which Blender had written it.

    `beside_the_frames` gives objects of the caller that are to be stored. They
    go with the next write of frames when frames wait for one, and in a write
    of their own as soon as none does.
    """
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
    stored: list[int] = []
    written_at: list[float] = []
    stored_at: list[float] = []

    def store(rendered: Sequence[Rendered]) -> None:
        together: dict[str, bytes] = {}
        whole: list[Rendered] = []
        refused = None
        for came in rendered:
            try:
                if gpu_backend:
                    require_the_gpu(
                        gpu_backend, came.frame, came.scene_device, came.devices
                    )
                image = whole_image(came.frame, came.image)
            except RenderError as error:
                refused = error
                break
            if not stored and not whole and came.devices:
                record = device_record(came.scene_device, came.devices)
                together[device_record_key(job_id, chunk, record)] = record
            together[frame_key(job_id, came.frame)] = image
            whole.append(came)
        if whole:
            storage.put_all({**together, **beside_the_frames()})
            stored_at.append(clock())
        for came in whole:
            stored.append(came.frame)
            written_at.append(came.at)
            on_frame(came.frame, came.at)
        if whole and len(stored) == len(whole):
            tell(FIRST_FRAME_STORED)
        if refused:
            raise refused

    def store_what_is_beside() -> None:
        beside = beside_the_frames()
        if beside:
            storage.put_all(beside)

    with tempfile.TemporaryDirectory() as directory:
        scene = fetch_snapshot(storage, spec.snapshot_id, Path(directory) / "snapshot")
        tell(SCENE_FETCHED)
        tell(BLENDER_STARTS)
        started = clock()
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
                *(
                    ["--resolution", *map(str, spec.resolution)]
                    if spec.resolution
                    else []
                ),
                *(["--samples", str(spec.samples)] if spec.samples else []),
                spec.blender_version,
                str(scene),
                str(Path(directory) / "frames"),
                *map(str, frames),
            ],
            store,
            on_clock,
            every,
            clock,
            store_what_is_beside,
        )
    if stored != frames:
        raise RenderError(
            f"Blender finished after frames {stored}, it was asked for {frames}"
        )
    store_what_is_beside()
    several = len(stored) > 1
    tell(
        f"Blender wrote the {counted(len(stored), 'frame')} in "
        f"{written_at[-1] - started:.2f} seconds, and "
        f"{'they' if several else 'it'} went to storage in "
        f"{counted(len(stored_at), 'write')}, the last one "
        f"{stored_at[-1] - written_at[-1]:.2f} seconds after it was written"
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


class NothingWaits:
    pass


TICK = Tick()
NOTHING_WAITS = NothingWaits()
END_OF_OUTPUT = object()
Line = tuple[float, str]


class LinesAndTicks:
    """The lines of an output as they come, each with the time it was read.

    Another thread reads the output. So a tick comes each time `every` seconds
    passed, also while no line does, and a line has the time it came at, also
    when it is taken up later. `NOTHING_WAITS` comes when every line read so
    far was passed on.
    """

    def __init__(
        self,
        output: Iterable[str],
        every: float | None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._lines: queue.SimpleQueue = queue.SimpleQueue()
        self._every = every
        self._clock = clock
        self._came = self._come()
        threading.Thread(target=self._read, args=(output,), daemon=True).start()

    def __iter__(self) -> Iterator[Line | Tick | NothingWaits]:
        return self

    def __next__(self) -> Line | Tick | NothingWaits:
        return next(self._came)

    def nothing_waits(self) -> bool:
        """Whether no line that was read is waiting to be passed on, at this moment."""
        return self._lines.empty()

    def _read(self, output: Iterable[str]) -> None:
        try:
            for line in output:
                self._lines.put((self._clock(), line))
        except BaseException as error:
            self._lines.put(error)
        else:
            self._lines.put(END_OF_OUTPUT)

    def _come(self) -> Iterator[Line | Tick | NothingWaits]:
        every, clock = self._every, self._clock
        ticked = clock()
        passed_on_all = True
        while True:
            if self._lines.empty() and not passed_on_all:
                passed_on_all = True
                yield NOTHING_WAITS
            try:
                patience = None if every is None else max(0.0, ticked + every - clock())
                came = self._lines.get(timeout=patience)
            except queue.Empty:
                came = None
            if every is not None and clock() - ticked >= every:
                yield TICK
                ticked = clock()
            if came is END_OF_OUTPUT:
                if not passed_on_all:
                    yield NOTHING_WAITS
                return
            if isinstance(came, BaseException):
                raise came
            if came is not None:
                passed_on_all = False
                yield came


def run_blender(
    command: list[str],
    on_frames: OnFrames,
    on_clock: Callable[[], object] | None = None,
    every: float = CLOCK_SECONDS,
    clock: Callable[[], float] = time.monotonic,
    when_nothing_waits: Callable[[], object] = lambda: None,
) -> None:
    """Runs Blender and hands on the frames it reports, those that wait together.

    `when_nothing_waits` is called each time the frames that waited are handed
    on and Blender has written no further line.
    """
    log = deque(maxlen=LOG_TAIL_LINES)
    devices: list[Device] = []
    waiting: list[Rendered] = []
    with subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
    ) as blender:
        output = LinesAndTicks(blender.stdout, every if on_clock else None, clock)
        try:
            for came in output:
                if isinstance(came, Tick):
                    on_clock()
                    continue
                if isinstance(came, NothingWaits):
                    if waiting:
                        on_frames(waiting)
                        waiting = []
                    if output.nothing_waits():
                        when_nothing_waits()
                    continue
                at, line = came
                _, marker, report = line.partition(FRAME_MARKER)
                if marker:
                    rendered = json.loads(report)
                    waiting.append(
                        Rendered(
                            rendered["frame"],
                            Path(rendered["path"]),
                            rendered["scene_device"],
                            devices,
                            at,
                        )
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


def counted(number: int, of: str) -> str:
    return f"{number} {of}" if number == 1 else f"{number} {of}s"


def whole_image(frame: int, image: Path) -> bytes:
    if not image.is_file():
        raise RenderError(f"Blender wrote no image for frame {frame}")
    data = image.read_bytes()
    try:
        png_size(data)
    except PngError as error:
        raise RenderError(
            f"The image Blender wrote for frame {frame} {error}"
        ) from error
    return data
