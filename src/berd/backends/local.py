import multiprocessing
import os
import pickle
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from functools import partial
from multiprocessing.connection import Connection
from multiprocessing.process import BaseProcess
from pathlib import Path
from types import FrameType

from berd.backends.base import CannotRunJobError, job_status
from berd.backends.job_process import (
    JobCancelledError,
    JobFailedError,
    cancel_job,
    chunk_failed,
    is_cancelled,
    new_staged_video_key,
    open_job,
    run_job,
    stitch_failed,
    stitch_staged,
)
from berd.blender_executable import (
    BLENDER_VARIABLE,
    ENGINES_THAT_DRAW,
    LIBRARIES_STEP,
    chosen_blender,
    is_asked_whether_it_draws,
    why_it_cannot_draw,
)
from berd.core.job import JobSpec, JobStatus, spec_key
from berd.core.snapshot import read_manifest
from berd.core.storage import InvalidKeyError, ObjectNotFoundError, Storage
from berd.worker.render_chunk import render_chunk

RUN_JOB = """
import pickle
import sys

backend, job_id = pickle.load(sys.stdin.buffer)
backend.run(job_id)
"""
POLL_SECONDS = 0.25
STOP_GRACE_SECONDS = 10
STOPPED_BY_SIGNAL_STATUS = 128
FFMPEG_VARIABLE = "BERD_FFMPEG"
VIDEO_ENCODER = "libx264"
TOOL_SECONDS = 60
NO_GPU_TO_GIVE_HERE = (
    "A job is given a GPU where it renders on Modal, and this job would render on "
    "this machine, because its storage is a folder. Submit it without a GPU: on "
    "this machine a scene that is set to GPU compute renders on the GPU of the "
    "machine by itself. Or name a Modal Volume as the storage."
)
BLENDER_VERSION = re.compile(r"^Blender (\d+\.\d+\.\d+)", re.MULTILINE)
LISTED_VIDEO_ENCODER = re.compile(rf"^\s*V\S*\s+{VIDEO_ENCODER}\s", re.MULTILINE)


def leave_on_signal(signal_number: int, frame: FrameType | None) -> None:
    raise SystemExit(STOPPED_BY_SIGNAL_STATUS + signal_number)


def run_step(result: Connection, work: Callable[[], object]) -> None:
    signal.signal(signal.SIGTERM, leave_on_signal)
    try:
        work()
    except Exception as error:
        result.send(str(error) or type(error).__name__)
    else:
        result.send(None)


def stop(step: BaseProcess) -> None:
    if step.is_alive():
        step.terminate()
        step.join(STOP_GRACE_SECONDS)
    if step.is_alive():
        step.kill()
    step.join()


def attempt(
    work: Callable[[], object], timeout: timedelta, cancelled: Callable[[], bool]
) -> str | None:
    if cancelled():
        raise JobCancelledError
    context = multiprocessing.get_context("spawn")
    result, child_result = context.Pipe(duplex=False)
    step = context.Process(target=run_step, args=(child_result, work), daemon=True)
    step.start()
    child_result.close()
    deadline = time.monotonic() + timeout.total_seconds()
    try:
        while not result.poll(POLL_SECONDS):
            if cancelled():
                raise JobCancelledError
            if time.monotonic() > deadline:
                return f"timed out after {timeout.total_seconds():g} seconds"
        try:
            failure = result.recv()
        except EOFError:
            step.join()
            return f"stopped without a result, exit status {step.exitcode}"
        step.join(STOP_GRACE_SECONDS)
        return failure
    finally:
        stop(step)
        result.close()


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


@dataclass(frozen=True)
class LocalBackend:
    storage: Storage
    blender: Path | str = "blender"
    ffmpeg: Path | str = "ffmpeg"
    attempts: int = 3
    frame_timeout: timedelta = timedelta(hours=1)
    stitch_timeout: timedelta = timedelta(hours=1)
    gpu_asked_for: bool = False
    video_by_blender: bool = False

    def __post_init__(self) -> None:
        if type(self.attempts) is not int or self.attempts < 1:
            raise ValueError(f"attempts must be at least 1, got {self.attempts!r}")
        for name in ("frame_timeout", "stitch_timeout"):
            if getattr(self, name) <= timedelta(0):
                raise ValueError(f"{name} must be positive, got {getattr(self, name)}")

    def check(self, job: JobSpec) -> None:
        if self.gpu_asked_for:
            raise CannotRunJobError(NO_GPU_TO_GIVE_HERE)
        blender, ffmpeg = str(self.blender), str(self.ffmpeg)
        blender_version = job.blender_version
        if shutil.which(blender) is None:
            raise CannotRunJobError(
                f"Blender was not found as {blender!r}. "
                f"Set {BLENDER_VARIABLE} to the Blender executable. Without that "
                "setting, berd takes the Blender that `berd blender install` "
                "installs."
            )
        found = BLENDER_VERSION.search(answer_of(blender, "--version"))
        if found is None:
            raise CannotRunJobError(
                f"{blender} did not report a Blender version. "
                f"Set {BLENDER_VARIABLE} to the Blender executable."
            )
        if found[1] != blender_version:
            raise CannotRunJobError(
                f"{blender} is Blender {found[1]}, and the snapshot was saved with "
                f"Blender {blender_version}. A snapshot renders with the version that "
                f"saved it. Set {BLENDER_VARIABLE} to a Blender {blender_version}."
            )
        engine = ENGINES_THAT_DRAW.get(self._engine_of(job))
        if (
            engine
            and is_asked_whether_it_draws()
            and (said := why_it_cannot_draw(blender)) is not None
        ):
            raise CannotRunJobError(
                f"The snapshot renders with {engine}, which draws its frames with "
                f"the graphics libraries of the system, and {blender} in the "
                f"background got none to draw with on this machine: "
                f"{said.rstrip('.')}. {LIBRARIES_STEP}. "
                "Or set the render engine of the scene to Cycles, "
                "which needs none of them, and save a new snapshot."
            )
        if self.video_by_blender:
            return
        if shutil.which(ffmpeg) is None:
            raise CannotRunJobError(
                f"ffmpeg was not found as {ffmpeg!r}. "
                f"Install ffmpeg, or set {FFMPEG_VARIABLE} to its executable."
            )
        encoders = answer_of(ffmpeg, "-hide_banner", "-encoders")
        if not LISTED_VIDEO_ENCODER.search(encoders):
            raise CannotRunJobError(
                f"{ffmpeg} does not list the encoder {VIDEO_ENCODER}, "
                "which the video is made with. "
                f"Set {FFMPEG_VARIABLE} to an ffmpeg that has it."
            )

    def _engine_of(self, job: JobSpec) -> str | None:
        try:
            return read_manifest(self.storage, job.snapshot_id).engine
        except (ObjectNotFoundError, InvalidKeyError):
            return None

    def submit(self, job: JobSpec) -> str:
        job_id = open_job(self.storage, job)
        runner = subprocess.Popen(
            [sys.executable, "-c", RUN_JOB],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        runner.stdin.write(pickle.dumps((self, job_id)))
        runner.stdin.close()
        threading.Thread(target=runner.wait, daemon=True).start()
        return job_id

    def status(self, job_id: str) -> JobStatus:
        return job_status(self.storage, job_id)

    def cancel(self, job_id: str) -> None:
        cancel_job(self.storage, job_id)

    def run(self, job_id: str) -> None:
        run_job(self.storage, job_id, partial(self._render_and_stitch, job_id))

    def _render_and_stitch(self, job_id: str) -> str:
        spec = JobSpec.from_json(self.storage.get(spec_key(job_id)))
        for chunk in spec.chunks():
            self._step(
                job_id,
                partial(chunk_failed, chunk),
                self.frame_timeout * len(chunk.frames),
                partial(
                    render_chunk, self.storage, job_id, chunk, blender=self.blender
                ),
            )
        staged_video_key = new_staged_video_key(job_id)
        self._step(
            job_id,
            stitch_failed,
            self.stitch_timeout,
            partial(
                stitch_staged,
                self.storage,
                job_id,
                self.ffmpeg,
                staged_video_key,
                blender=self.blender if self.video_by_blender else None,
            ),
        )
        return staged_video_key

    def _step(
        self,
        job_id: str,
        failed: Callable[[int, str], JobFailedError],
        timeout: timedelta,
        work: Callable[[], object],
    ) -> None:
        for _ in range(self.attempts):
            failure = attempt(
                work, timeout, partial(is_cancelled, self.storage, job_id)
            )
            if failure is None:
                return
        raise failed(self.attempts, failure)


def local_backend(
    storage: Storage,
    blender: Path | str | None = None,
    ffmpeg: Path | str | None = None,
    gpu: bool | str | None = None,
    video_by_blender: bool = False,
) -> LocalBackend:
    return LocalBackend(
        storage,
        blender=chosen_blender(blender),
        ffmpeg=ffmpeg or os.environ.get(FFMPEG_VARIABLE) or "ffmpeg",
        gpu_asked_for=bool(gpu),
        video_by_blender=video_by_blender,
    )
