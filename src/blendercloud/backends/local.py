import multiprocessing
import pickle
import signal
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from functools import partial
from multiprocessing.connection import Connection
from multiprocessing.process import BaseProcess
from pathlib import Path
from types import FrameType
from typing import Any

from blendercloud.backends.base import job_status
from blendercloud.core.job import (
    JobSpec,
    JobStatus,
    cancel_key,
    error_key,
    job_prefix,
    new_job_id,
    spec_key,
    video_key,
)
from blendercloud.core.storage import (
    ObjectExistsError,
    ObjectNotFoundError,
    Storage,
)
from blendercloud.worker.render_chunk import render_chunk
from blendercloud.worker.stitch import stitch

RUN_JOB = """
import pickle
import sys

backend, job_id = pickle.load(sys.stdin.buffer)
backend.run(job_id)
"""
POLL_SECONDS = 0.25
STOP_GRACE_SECONDS = 10
STOPPED_BY_SIGNAL_STATUS = 128
CANCEL = b"cancel"
RESULT = b"result"


class JobCancelledError(Exception):
    pass


class JobFailedError(Exception):
    pass


def open_key(job_id: str) -> str:
    return job_prefix(job_id) + "open"


def claim_key(job_id: str) -> str:
    return job_prefix(job_id) + "claim"


def closed_key(job_id: str) -> str:
    return job_prefix(job_id) + "closed"


def content(storage: Storage, key: str) -> bytes | None:
    try:
        return storage.get(key)
    except ObjectNotFoundError:
        return None


def claim(storage: Storage, job_id: str, ending: bytes) -> bool:
    try:
        storage.create(claim_key(job_id), ending)
    except ObjectExistsError:
        return False
    return True


def is_cancelled(storage: Storage, job_id: str) -> bool:
    return content(storage, claim_key(job_id)) == CANCEL


class StagingStorage:
    def __init__(self, storage: Storage, job_id: str, staged_video_key: str) -> None:
        self._storage = storage
        self._video_key = video_key(job_id)
        self._error_key = error_key(job_id)
        self._staged_video_key = staged_video_key

    def put(self, key: str, data: bytes) -> None:
        if key != self._error_key:
            self._storage.put(key, data)

    def put_file(self, key: str, source: Path) -> None:
        if key == self._video_key:
            key = self._staged_video_key
        self._storage.put_file(key, source)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._storage, name)


def stitch_staged(
    storage: Storage, job_id: str, ffmpeg: Path | str, staged_video_key: str
) -> None:
    stitch(StagingStorage(storage, job_id, staged_video_key), job_id, ffmpeg=ffmpeg)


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


@dataclass(frozen=True)
class LocalBackend:
    storage: Storage
    blender: Path | str = "blender"
    ffmpeg: Path | str = "ffmpeg"
    attempts: int = 3
    frame_timeout: timedelta = timedelta(hours=1)
    stitch_timeout: timedelta = timedelta(hours=1)

    def __post_init__(self) -> None:
        if type(self.attempts) is not int or self.attempts < 1:
            raise ValueError(f"attempts must be at least 1, got {self.attempts!r}")
        for name in ("frame_timeout", "stitch_timeout"):
            if getattr(self, name) <= timedelta(0):
                raise ValueError(f"{name} must be positive, got {getattr(self, name)}")

    def submit(self, job: JobSpec) -> str:
        job_id = new_job_id()
        self.storage.put(spec_key(job_id), job.to_json().encode())
        self.storage.put(open_key(job_id), b"")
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
        self.storage.get(spec_key(job_id))
        if content(self.storage, open_key(job_id)) is None:
            return
        claim(self.storage, job_id, CANCEL)
        self._mark_if_cancelled(job_id)

    def run(self, job_id: str) -> None:
        try:
            staged_video_key = self._render_and_stitch(job_id)
        except JobCancelledError:
            pass
        except Exception as error:
            message = str(error) if isinstance(error, JobFailedError) else repr(error)
            if claim(self.storage, job_id, RESULT):
                self.storage.put(error_key(job_id), message.encode())
        else:
            if claim(self.storage, job_id, RESULT):
                self.storage.rename(staged_video_key, video_key(job_id))
        self._mark_if_cancelled(job_id)
        self.storage.put(closed_key(job_id), b"")

    def _mark_if_cancelled(self, job_id: str) -> None:
        if is_cancelled(self.storage, job_id):
            self.storage.put(cancel_key(job_id), b"")

    def _render_and_stitch(self, job_id: str) -> str:
        spec = JobSpec.from_json(self.storage.get(spec_key(job_id)))
        for chunk in spec.chunks():
            self._step(
                job_id,
                f"Rendering frames {chunk.start} to {chunk.end}",
                self.frame_timeout * len(chunk.frames),
                partial(
                    render_chunk, self.storage, job_id, chunk, blender=self.blender
                ),
            )
        staged_video_key = f"{job_prefix(job_id)}incoming/{uuid.uuid4().hex}/render.mp4"
        self._step(
            job_id,
            "Stitching the video",
            self.stitch_timeout,
            partial(stitch_staged, self.storage, job_id, self.ffmpeg, staged_video_key),
        )
        return staged_video_key

    def _step(
        self, job_id: str, action: str, timeout: timedelta, work: Callable[[], object]
    ) -> None:
        for _ in range(self.attempts):
            failure = attempt(
                work, timeout, partial(is_cancelled, self.storage, job_id)
            )
            if failure is None:
                return
        raise JobFailedError(
            f"{action} failed, attempt {self.attempts} of {self.attempts}: {failure}"
        )
