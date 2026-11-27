import json
import math
import re
import secrets
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Self

DEFAULT_CHUNK_SIZE = 8
MAX_FRAME = 1_048_574
JOB_ID_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")


class JobError(ValueError):
    pass


@dataclass(frozen=True)
class Chunk:
    start: int
    end: int

    @property
    def frames(self) -> range:
        return range(self.start, self.end + 1)


@dataclass(frozen=True)
class JobSpec:
    snapshot_id: str
    blender_version: str
    frame_start: int
    frame_end: int
    frame_rate: float
    chunk_size: int = DEFAULT_CHUNK_SIZE
    max_workers: int = 1
    max_cost: float | None = None

    def __post_init__(self) -> None:
        for name in ("snapshot_id", "blender_version"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value:
                raise JobError(f"{name} must be a non-empty string, got {value!r}")
        for name in ("frame_start", "frame_end", "chunk_size", "max_workers"):
            value = getattr(self, name)
            if type(value) is not int:
                raise JobError(f"{name} must be an integer, got {value!r}")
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
            if getattr(self, name) < 1:
                raise JobError(f"{name} must be at least 1, got {getattr(self, name)}")
        if self.max_cost is not None and (
            type(self.max_cost) not in (int, float) or not 0 < self.max_cost < math.inf
        ):
            raise JobError(
                f"max_cost must be a positive number of dollars, got {self.max_cost!r}"
            )

    @property
    def frames(self) -> range:
        return range(self.frame_start, self.frame_end + 1)

    def chunks(self) -> list[Chunk]:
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
class JobStatus:
    state: JobState
    frames_done: int
    frames_total: int
    last_error: str | None = None
    seconds_running: int | None = field(default=None, compare=False)
    seconds_left: int | None = field(default=None, compare=False)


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


def rendered_frames(job_id: str, spec: JobSpec, keys: Iterable[str]) -> set[int]:
    present = set(keys)
    prefix = frames_prefix(job_id)
    return {frame for frame in spec.frames if prefix + frame_name(frame) in present}


def status_from_keys(
    job_id: str, spec: JobSpec, keys: Iterable[str], error: str | None = None
) -> JobStatus:
    present = set(keys)
    frames_total = len(spec.frames)
    if video_key(job_id) in present:
        return JobStatus(JobState.DONE, frames_total, frames_total)
    frames_done = len(rendered_frames(job_id, spec, present))
    if cancel_key(job_id) in present:
        return JobStatus(JobState.CANCELLED, frames_done, frames_total)
    if error_key(job_id) in present:
        return JobStatus(JobState.FAILED, frames_done, frames_total, error)
    if frames_done == frames_total:
        return JobStatus(JobState.STITCHING, frames_done, frames_total)
    return JobStatus(JobState.RENDERING, frames_done, frames_total)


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
    frames = [
        written[key]
        for frame in spec.frames
        if (key := frame_key(job_id, frame)) in written
    ]
    left = None
    if status.state is JobState.RENDERING and frames:
        per_frame = (max(frames) - submitted) / len(frames)
        left = whole_seconds(per_frame * (status.frames_total - len(frames)))
    return replace(
        status, seconds_running=whole_seconds(ended - submitted), seconds_left=left
    )


def whole_seconds(time: timedelta) -> int:
    return max(0, round(time.total_seconds()))
