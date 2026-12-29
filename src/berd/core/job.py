import hashlib
import heapq
import json
import math
import re
import secrets
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import datetime, timedelta
from enum import StrEnum
from operator import attrgetter
from typing import Self

DEFAULT_CHUNK_SIZE = 8
FEWEST_FRAMES_IN_A_CHUNK = 2
FRAMES_FOR_EACH_OF_FEW_WORKERS = 4
FRAMES_BEYOND_ONE_FOR_EACH_WORKER = 12
MAX_FRAME = 1_048_574
JOB_ID_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
DEVICE_RECORD_NAME = re.compile(r"frames_(\d+)_(\d+)\.([0-9a-f]{8})\.json")
MARK_OF_A_CHUNK = re.compile(r"frames_(\d+)_(\d+)")
FRAMES_ASKED = re.compile(r"([0-9]{1,7})(?:-([0-9]{1,7}))?")
RESOLUTION_ASKED = re.compile(r"([0-9]{1,4})%|([0-9]{1,5})x([0-9]{1,5})")
SAMPLES_ASKED = re.compile(r"[0-9]{1,8}")
MOST_SAMPLES = 16_777_216
SMALLEST_SIDE = 4
LARGEST_SIDE = 65536
SIDES = f"{SMALLEST_SIDE} to {LARGEST_SIDE} pixels wide and high"
CPU = "CPU"
GPU_COMPUTE = "GPU"
NO_GPU = (
    "The scene is set to GPU compute, but Cycles had no GPU to use "
    "and rendered on the CPU."
)
SET_TO_THE_GPU = (
    "The scene is set to the CPU, and the job was given a GPU, "
    "so it rendered on the GPU."
)
NO_TIME = timedelta()
VIDEO_SECONDS = 5.0
VIDEO_SECONDS_A_FRAME = 0.03


class JobError(ValueError):
    pass


def frames_asked(asked: str) -> tuple[int, int]:
    """The first and the last frame a submit asks for: one frame, as 37, or a range, as 1-24.

    Two whole numbers at the most, and nothing else: what is asked for goes
    into the `job.json` a worker reads.
    """
    numbers = FRAMES_ASKED.fullmatch(asked)
    if not numbers:
        raise JobError(
            f"Frames are one frame, as 37, or a range of frames, as 1-24, got {asked!r}"
        )
    first, last = int(numbers[1]), int(numbers[2] or numbers[1])
    if first > last:
        raise JobError(
            f"The frames {first}-{last} end before they begin. "
            f"Name the first frame first, as {last}-{first}"
        )
    return first, last


def resolution_asked(asked: str) -> tuple[int, int] | int:
    """The resolution a submit asks for: a share of the scene's, as 50%, or one of its own, as 1280x720.

    A share comes back as its percentage, and a resolution as its width and height.
    Whole numbers and nothing else: what is asked for becomes the two numbers
    in the `job.json` a worker reads.
    """
    numbers = RESOLUTION_ASKED.fullmatch(asked)
    if not numbers:
        raise JobError(
            "A resolution is a share of the scene's, as 50%, or a width and a "
            f"height in pixels, as 1280x720, got {asked!r}"
        )
    if numbers[1]:
        if int(numbers[1]) < 1:
            raise JobError(f"{asked} of a frame is no frame. Ask for 1% or more")
        return int(numbers[1])
    width, height = int(numbers[2]), int(numbers[3])
    if not is_a_frame(width, height):
        raise JobError(f"A frame is {SIDES}, and {width} by {height} is not")
    return width, height


def samples_asked(asked: str) -> int:
    """The samples a submit asks for, as 250.

    One whole number and nothing else: what is asked for becomes the number
    in the `job.json` a worker reads.
    """
    if not SAMPLES_ASKED.fullmatch(asked):
        raise JobError(f"Samples are one whole number, as 250, got {asked!r}")
    if not are_samples(int(asked)):
        raise JobError(not_samples(int(asked)))
    return int(asked)


def are_samples(samples: object) -> bool:
    """Whether Cycles renders a frame with this number of samples."""
    return type(samples) is int and 1 <= samples <= MOST_SAMPLES


def not_samples(samples: object) -> str:
    return f"A job renders with 1 to {MOST_SAMPLES} samples, not with {samples!r}"


def is_a_frame(width: object, height: object) -> bool:
    """Whether Blender renders a frame of this width and height."""
    return all(
        type(side) is int and SMALLEST_SIDE <= side <= LARGEST_SIDE
        for side in (width, height)
    )


@dataclass(frozen=True)
class Chunk:
    start: int
    end: int

    @property
    def frames(self) -> range:
        return range(self.start, self.end + 1)


def in_whole_rounds(frames: range, workers: int) -> list[Chunk]:
    """The frames in chunks that the workers of a job take in whole rounds.

    Every round has a chunk for each worker, so no worker is left without one
    while others still render a chunk of the last round. The chunks are of one
    size, give or take a frame, the longer ones first.

    A chunk has `DEFAULT_CHUNK_SIZE` frames at the most, so a worker that comes
    late or is slow holds few frames, and a chunk stays within the two hours it
    may take. The job has the fewest rounds that allows.

    A job with too few frames for its workers has fewer chunks than workers:
    see `workers_with_a_chunk`.
    """
    at_once = workers_with_a_chunk(len(frames), workers)
    rounds = -(-len(frames) // (at_once * DEFAULT_CHUNK_SIZE))
    count = at_once * rounds
    size, longer = divmod(len(frames), count)
    chunks = []
    start = frames.start
    for index in range(count):
        end = start + size - (0 if index < longer else 1)
        chunks.append(Chunk(start, end))
        start = end + 1
    return chunks


def workers_with_a_chunk(frames: int, workers: int) -> int:
    """How many of its workers a job of so many frames has a chunk for at a time.

    All of them, when the frames are enough for two things.

    A chunk has `FEWEST_FRAMES_IN_A_CHUNK` frames or more. From two frames a
    chunk tells the time of a frame apart from its start, which the estimate
    of a job on Modal goes by. A chunk of one frame cannot.

    And a job on Modal whose workers have no frame when their share of its
    cost limit is spent must cost more than the limit, since it then goes on
    with one worker. Each worker has had that share divided by the workers,
    and every frame costs as much or more. The share is a quarter for up to
    four workers, so the job has `FRAMES_FOR_EACH_OF_FEW_WORKERS` frames for
    each. For more workers the share leaves twelve times what each has had, so
    the job has `FRAMES_BEYOND_ONE_FOR_EACH_WORKER` frames more than workers.
    """
    for_the_look = max(
        frames // FRAMES_FOR_EACH_OF_FEW_WORKERS,
        frames - FRAMES_BEYOND_ONE_FOR_EACH_WORKER,
    )
    return max(1, min(workers, frames // FEWEST_FRAMES_IN_A_CHUNK, for_the_look))


@dataclass(frozen=True)
class JobSpec:
    """What a job renders, and how.

    `chunk_size` is how many frames a chunk has, but for the last. A job that
    names none, with `None`, has its frames split to fit its workers: see
    `in_whole_rounds`.

    `width` and `height` are the resolution of the frames in pixels. A job that
    names none, with `None` for both, renders at the resolution of its scene.

    `samples` is the number of samples of a frame. A job that names none, with
    `None`, renders with the samples of its scene.
    """

    snapshot_id: str
    blender_version: str
    frame_start: int
    frame_end: int
    frame_rate: float
    chunk_size: int | None = DEFAULT_CHUNK_SIZE
    max_workers: int = 1
    max_cost: float | None = None
    gpu: str | None = None
    width: int | None = None
    height: int | None = None
    samples: int | None = None

    def __post_init__(self) -> None:
        for name in ("snapshot_id", "blender_version"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value:
                raise JobError(f"{name} must be a non-empty string, got {value!r}")
        for name in ("frame_start", "frame_end", "max_workers"):
            value = getattr(self, name)
            if type(value) is not int:
                raise JobError(f"{name} must be an integer, got {value!r}")
        if self.chunk_size is not None and type(self.chunk_size) is not int:
            raise JobError(
                f"chunk_size must be an integer or null, got {self.chunk_size!r}"
            )
        if not 0 <= self.frame_start <= self.frame_end <= MAX_FRAME:
            raise JobError(
                f"Frames must satisfy 0 <= frame_start <= frame_end <= {MAX_FRAME}, "
                f"got {self.frame_start} to {self.frame_end}"
            )
        if (
            type(self.frame_rate) not in (int, float)
            or not 0 < self.frame_rate < math.inf
        ):
            raise JobError(
                f"frame_rate must be a positive number, got {self.frame_rate!r}"
            )
        for name in ("chunk_size", "max_workers"):
            value = getattr(self, name)
            if value is not None and value < 1:
                raise JobError(f"{name} must be at least 1, got {value}")
        if self.max_cost is not None and (
            type(self.max_cost) not in (int, float) or not 0 < self.max_cost < math.inf
        ):
            raise JobError(
                f"max_cost must be a positive number of dollars, got {self.max_cost!r}"
            )
        if self.gpu is not None and (not isinstance(self.gpu, str) or not self.gpu):
            raise JobError(f"gpu must be the name of a GPU or null, got {self.gpu!r}")
        named = (self.width, self.height)
        if named != (None, None) and not is_a_frame(*named):
            raise JobError(
                f"width and height must be whole numbers from {SMALLEST_SIDE} to "
                f"{LARGEST_SIDE}, or both null, got {self.width!r} and {self.height!r}"
            )

        if self.samples is not None and not are_samples(self.samples):
            raise JobError(
                f"samples must be a whole number from 1 to {MOST_SAMPLES} or null, "
                f"got {self.samples!r}"
            )

    @property
    def frames(self) -> range:
        return range(self.frame_start, self.frame_end + 1)

    @property
    def resolution(self) -> tuple[int, int] | None:
        """The width and height of the frames, of a job that does not take its scene's."""
        if self.width is None or self.height is None:
            return None
        return self.width, self.height

    def chunks(self) -> list[Chunk]:
        if self.chunk_size is None:
            return in_whole_rounds(self.frames, self.max_workers)
        return [
            Chunk(start, min(start + self.chunk_size - 1, self.frame_end))
            for start in range(self.frame_start, self.frame_end + 1, self.chunk_size)
        ]

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2) + "\n"

    @classmethod
    def from_json(cls, text: str | bytes) -> Self:
        try:
            fields = json.loads(text)
        except ValueError as error:
            raise JobError(f"job.json is not valid JSON: {error}") from error
        if not isinstance(fields, dict):
            raise JobError(
                f"job.json must hold a JSON object, got {type(fields).__name__}"
            )
        try:
            return cls(**fields)
        except TypeError as error:
            raise JobError(f"job.json does not match the job spec: {error}") from error


class JobState(StrEnum):
    RENDERING = "rendering"
    STITCHING = "stitching"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


RUNNING = (JobState.RENDERING, JobState.STITCHING)


@dataclass(frozen=True)
class Device:
    type: str
    name: str


@dataclass(frozen=True)
class RenderedOn:
    frame_start: int
    frame_end: int
    scene_device: str | None
    devices: list[Device]
    note: str | None


@dataclass(frozen=True)
class WaitingForAWorker:
    """Chunks that were handed out and that no worker has started on.

    `seconds` is how long the one that waits longest has waited.
    """

    chunks: int
    seconds: int


@dataclass(frozen=True)
class Workers:
    """The workers of a job that hands out its chunks.

    `rendering` is how many render now, and `asked` how many the job may have
    at once: the workers its submit asked for, or its chunks when those are
    fewer, since a worker renders a chunk. Fewer render than were asked for
    while Modal has no more to give, and once fewer chunks are left than the
    job has workers.
    """

    rendering: int
    asked: int


@dataclass(frozen=True)
class JobStatus:
    state: JobState
    frames_done: int
    frames_total: int
    last_error: str | None = None
    seconds_running: int | None = field(default=None, compare=False)
    seconds_left: int | None = field(default=None, compare=False)
    rendered_on: list[RenderedOn] = field(default_factory=list, compare=False)
    estimated_seconds: int | None = field(default=None, compare=False)
    estimated_cost: float | None = field(default=None, compare=False)
    estimated_from: str | None = field(default=None, compare=False)
    gpu: str | None = field(default=None, compare=False)
    max_cost: float | None = field(default=None, compare=False)
    counted_cost: float | None = field(default=None, compare=False)
    counted_at: str | None = field(default=None, compare=False)
    counted_final: bool | None = field(default=None, compare=False)
    waiting_for_a_worker: WaitingForAWorker | None = field(default=None, compare=False)
    workers: Workers | None = field(default=None, compare=False)


@dataclass(frozen=True)
class Estimate:
    """What a job on Modal worked out for the whole job.

    `seconds` count from the start of the job process, which a status cannot
    see. `left` is how many of them were left when the estimate was written,
    so that a status can count on from the time the estimate carries in storage.

    `first_frame` is true for an estimate made from the first frame of a
    worker, before any chunk has told its frame times. Such an estimate takes
    the start of the worker for part of every frame, so it is too high, and it
    stops no job.
    """

    seconds: int
    cost: float
    frames: int
    seconds_per_frame: float
    left: float | None = field(default=None, compare=False)
    first_frame: bool | None = None

    def to_json(self) -> str:
        told = {
            name: value for name, value in asdict(self).items() if value is not None
        }
        return json.dumps(told, indent=2) + "\n"

    @classmethod
    def from_json(cls, text: str | bytes) -> Self | None:
        try:
            told = json.loads(text)
            return cls(**{name: told[name] for name in told if name in KNOWN})
        except (ValueError, TypeError):
            return None

    def left_at(self, written: datetime, now: datetime) -> timedelta | None:
        """What is left of the job by the estimate, None for one that does not say."""
        if type(self.left) not in (int, float):
            return None
        return timedelta(seconds=self.left) - (now - written)


KNOWN = {named.name for named in fields(Estimate)}


FROM_A_FIRST_FRAME = "first_frame"
FROM_A_CHUNK = "chunk"


def new_job_id() -> str:
    return secrets.token_hex(6)


def job_prefix(job_id: str) -> str:
    if not isinstance(job_id, str) or not JOB_ID_PATTERN.fullmatch(job_id):
        raise JobError(
            f"Job id {job_id!r} must be 1 to 64 lowercase letters, digits, "
            "hyphens or underscores, starting with a letter or digit"
        )
    return f"jobs/{job_id}/"


def spec_key(job_id: str) -> str:
    return job_prefix(job_id) + "job.json"


def frames_prefix(job_id: str) -> str:
    return job_prefix(job_id) + "frames/"


def frame_name(frame: int) -> str:
    if type(frame) is not int or not 0 <= frame <= MAX_FRAME:
        raise JobError(f"Frame must be an integer from 0 to {MAX_FRAME}, got {frame!r}")
    return f"frame_{frame:04d}.png"


def frame_key(job_id: str, frame: int) -> str:
    return frames_prefix(job_id) + frame_name(frame)


def video_key(job_id: str) -> str:
    return job_prefix(job_id) + "video/render.mp4"


def cancel_key(job_id: str) -> str:
    return job_prefix(job_id) + "cancelled"


def error_key(job_id: str) -> str:
    return job_prefix(job_id) + "error.txt"


def estimate_key(job_id: str) -> str:
    return job_prefix(job_id) + "estimate.json"


def frame_times_prefix(job_id: str) -> str:
    return job_prefix(job_id) + "frame-times/"


def frame_times_key(job_id: str, chunk: Chunk) -> str:
    return f"{frame_times_prefix(job_id)}frames_{chunk.start:04d}_{chunk.end:04d}.json"


def first_frames_prefix(job_id: str) -> str:
    return job_prefix(job_id) + "first-frames/"


def first_frame_key(job_id: str, chunk: Chunk) -> str:
    return f"{first_frames_prefix(job_id)}frames_{chunk.start:04d}_{chunk.end:04d}.json"


def called_prefix(job_id: str) -> str:
    return job_prefix(job_id) + "called/"


def called_key(job_id: str, chunk: Chunk) -> str:
    return f"{called_prefix(job_id)}frames_{chunk.start:04d}_{chunk.end:04d}"


def started_prefix(job_id: str) -> str:
    return job_prefix(job_id) + "started/"


def started_key(job_id: str, chunk: Chunk) -> str:
    return f"{started_prefix(job_id)}frames_{chunk.start:04d}_{chunk.end:04d}"


def devices_prefix(job_id: str) -> str:
    return job_prefix(job_id) + "devices/"


def device_record(scene_device: str | None, devices: Sequence[Device]) -> bytes:
    record = {
        "scene_device": scene_device,
        "devices": [asdict(device) for device in devices],
        "note": device_note(scene_device, devices),
    }
    return (json.dumps(record, indent=2) + "\n").encode()


def device_note(scene_device: str | None, devices: Sequence[Device]) -> str | None:
    on_the_cpu = all(device.type == CPU for device in devices)
    if scene_device == GPU_COMPUTE and on_the_cpu:
        return NO_GPU
    if scene_device == CPU and not on_the_cpu:
        return SET_TO_THE_GPU
    return None


def device_record_key(job_id: str, chunk: Chunk, record: bytes) -> str:
    same_for_the_same_record = hashlib.sha256(record).hexdigest()[:8]
    return (
        f"{devices_prefix(job_id)}frames_{chunk.start:04d}_{chunk.end:04d}"
        f".{same_for_the_same_record}.json"
    )


def rendered_on(
    job_id: str, keys: Iterable[str], read: Callable[[str], bytes]
) -> list[RenderedOn]:
    prefix = devices_prefix(job_id)
    chunks: dict[str, list[Chunk]] = {}
    stored_at: dict[str, str] = {}
    for key in sorted(keys):
        name = DEVICE_RECORD_NAME.fullmatch(key[len(prefix) :])
        if key.startswith(prefix) and name:
            chunks.setdefault(name[3], []).append(Chunk(int(name[1]), int(name[2])))
            stored_at[name[3]] = key
    found = []
    for record, key in stored_at.items():
        described = read_device_record(key, read(key))
        found += [
            RenderedOn(frames.start, frames.end, *described)
            for frames in joined(chunks[record])
        ]
    return sorted(found, key=attrgetter("frame_start", "frame_end"))


def joined(chunks: Iterable[Chunk]) -> list[Chunk]:
    ranges: list[Chunk] = []
    for chunk in sorted(chunks, key=attrgetter("start", "end")):
        if ranges and chunk.start <= ranges[-1].end + 1:
            ranges[-1] = Chunk(ranges[-1].start, max(ranges[-1].end, chunk.end))
        else:
            ranges.append(chunk)
    return ranges


def read_device_record(
    key: str, record: bytes
) -> tuple[str | None, list[Device], str | None]:
    try:
        fields = json.loads(record)
        devices = [Device(**device) for device in fields["devices"]]
        return fields["scene_device"], devices, fields["note"]
    except (ValueError, KeyError, TypeError) as error:
        raise JobError(f"{key} is not a record of devices: {error!r}") from error


def rendered_frames(job_id: str, spec: JobSpec, keys: Iterable[str]) -> set[int]:
    present = set(keys)
    prefix = frames_prefix(job_id)
    return {frame for frame in spec.frames if prefix + frame_name(frame) in present}


def status_from_keys(
    job_id: str, spec: JobSpec, keys: Iterable[str], error: str | None = None
) -> JobStatus:
    present = set(keys)
    frames_total = len(spec.frames)
    if video_key(job_id) in present and cancel_key(job_id) not in present:
        return JobStatus(JobState.DONE, frames_total, frames_total)
    frames_done = len(rendered_frames(job_id, spec, present))
    if cancel_key(job_id) in present:
        return JobStatus(JobState.CANCELLED, frames_done, frames_total)
    if error_key(job_id) in present:
        return JobStatus(JobState.FAILED, frames_done, frames_total, error)
    if frames_done == frames_total:
        return JobStatus(JobState.STITCHING, frames_done, frames_total)
    return JobStatus(JobState.RENDERING, frames_done, frames_total)


def ended_by_its_keys(job_id: str, keys: Iterable[str]) -> bool:
    ends = {video_key(job_id), error_key(job_id), cancel_key(job_id)}
    return not ends.isdisjoint(keys)


def waiting_for_a_worker(
    job_id: str, written: Mapping[str, datetime], now: datetime
) -> WaitingForAWorker | None:
    """The chunks of a job that were called and have no mark of a worker's start."""
    called, started = called_prefix(job_id), started_prefix(job_id)
    since = [
        at
        for key, at in written.items()
        if key.startswith(called) and started + key.removeprefix(called) not in written
    ]
    if not since:
        return None
    longest = (now - min(since)).total_seconds()
    return WaitingForAWorker(len(since), max(0, round(longest)))


def workers_of(job_id: str, spec: JobSpec, keys: Iterable[str]) -> Workers | None:
    """The workers of a job whose chunks were called: how many render, how many were asked for.

    A worker renders a chunk from its mark of a start until every frame of the
    chunk is stored. A job that called no chunk, as one on this machine, has none.
    """
    present = set(keys)
    called, started = called_prefix(job_id), started_prefix(job_id)
    if not any(key.startswith(called) for key in present):
        return None
    frames = frames_prefix(job_id)
    rendering = 0
    for key in present:
        mark = MARK_OF_A_CHUNK.fullmatch(key.removeprefix(started))
        if mark:
            of_the_chunk = range(int(mark[1]), int(mark[2]) + 1)
            left = [f for f in of_the_chunk if frames + frame_name(f) not in present]
            rendering += bool(left)
    return Workers(rendering, min(spec.max_workers, len(spec.chunks())))


def with_times(
    status: JobStatus,
    job_id: str,
    spec: JobSpec,
    written: Mapping[str, datetime],
    now: datetime,
) -> JobStatus:
    submitted = written.get(spec_key(job_id))
    if submitted is None:
        return status
    ended = now if status.state in RUNNING else max(written.values())
    left = None
    stored = frame_times(job_id, spec, written)
    video = timedelta(seconds=video_seconds(len(spec.frames)))
    if status.state is JobState.RENDERING:
        frames = time_left(spec, stored, now)
        left = None if frames is None else frames + video
    elif status.state is JobState.STITCHING and any(stored):
        last_frame = max(frames[-1] for frames in stored if frames)
        left = max(NO_TIME, video - (now - last_frame))
    return replace(
        status,
        seconds_running=whole_seconds(ended - submitted),
        seconds_left=None if left is None else whole_seconds(left),
    )


def frame_times(
    job_id: str, spec: JobSpec, written: Mapping[str, datetime]
) -> list[list[datetime]]:
    return [
        sorted(
            written[key]
            for frame in chunk.frames
            if (key := frame_key(job_id, frame)) in written
        )
        for chunk in spec.chunks()
    ]


def video_seconds(frames: int) -> float:
    """From the last frame of a job to its end: the video, and closing the job."""
    return VIDEO_SECONDS + frames * VIDEO_SECONDS_A_FRAME


def time_between_frames(runs: Iterable[list[datetime]]) -> timedelta | None:
    """The time of a frame, from the chunks whose frames were not all stored at one time."""
    spans = [
        (frames[-1] - frames[0], len(frames) - 1)
        for frames in runs
        if frames and frames[-1] > frames[0]
    ]
    time = sum((span for span, _ in spans), NO_TIME)
    steps = sum(steps for _, steps in spans)
    return time / steps if time and steps else None


def time_left(
    spec: JobSpec, done: list[list[datetime]], now: datetime
) -> timedelta | None:
    chunks = list(zip(spec.chunks(), done, strict=True))
    if spec.chunk_size == 1:
        every_frame = sorted(frame for frames in done for frame in frames)
        between = time_between_frames([every_frame])
        return between and between * (len(chunks) - len(every_frame))
    per_frame = time_between_frames(done)
    if per_frame is None:
        return None
    workers = [
        max(
            NO_TIME,
            per_frame * (len(chunk.frames) - len(frames))
            - max(NO_TIME, now - frames[-1]),
        )
        for chunk, frames in chunks
        if 0 < len(frames) < len(chunk.frames)
    ]
    workers += [NO_TIME] * (spec.max_workers - len(workers))
    heapq.heapify(workers)
    for chunk, frames in chunks:
        if not frames:
            free = heapq.heappop(workers)
            heapq.heappush(workers, free + per_frame * len(chunk.frames))
    return max(workers)


def left_by_the_estimate_too(
    status: JobStatus, estimate: Estimate, written: datetime | None, now: datetime
) -> JobStatus:
    """The longer of what the frames say is left of a job that renders and what its estimate says.

    The frames tell the time between two frames, and leave out what a chunk
    takes before its first frame and after its last. The estimate counts both.
    """
    if status.state is not JobState.RENDERING or written is None:
        return status
    by_the_estimate = estimate.left_at(written, now)
    if by_the_estimate is None:
        return status
    seconds = max(whole_seconds(by_the_estimate), status.seconds_left or 0)
    return replace(status, seconds_left=seconds)


def whole_seconds(time: timedelta) -> int:
    return max(0, round(time.total_seconds()))
