import argparse
import os
import sys
import tarfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from berd import operations, sample
from berd.backends.backend_choice import backend_for
from berd.backends.base import RenderBackend, job_status
from berd.blender_executable import (
    BLENDER_VARIABLE,
    MEGABYTE,
    InstallError,
    check_it_starts,
    install,
    install_root,
    installed_blender,
    pinned_build,
)
from berd.core.job import RUNNING, JobError, JobState, JobStatus
from berd.core.snapshot import Manifest, SnapshotError
from berd.core.storage import InvalidKeyError, ObjectNotFoundError, Storage
from berd.core.storage_setting import folder_of_this_machine
from berd.operations import OperationError

COMMAND = "berd demo"
POLL_SECONDS = 0.5
PROGRESS_SECONDS = 5.0
THIS_MACHINE = "this machine"

Say = Callable[[str], object]


def say(line: str) -> None:
    print(line, file=sys.stderr, flush=True)


def blender_for_the_sample(tell: Say) -> Path | str:
    """The Blender that renders the sample on this machine: the pinned one, fetched when it is not there."""
    named = os.environ.get(BLENDER_VARIABLE)
    if named:
        return named
    found = installed_blender()
    if found is not None:
        return found
    build = pinned_build()
    tell(
        f"This machine has no Blender {build.version} yet. It is fetched once, "
        f"{build.size // MEGABYTE} MB."
    )
    fetched = install(build, install_root()).blender
    check_it_starts(fetched, build.version)
    return fetched


def seconds(count: float) -> str:
    whole = round(count)
    return "1 second" if whole == 1 else f"{whole} seconds"


def what_renders(scene: Manifest, where: str) -> str:
    frames = scene.frame_end - scene.frame_start + 1
    width, height = scene.resolution
    return (
        f"The sample scene of berd, {sample.NAME}, renders on {where}: {frames} "
        f"frames of {width} by {height}."
    )


def stop(backend: RenderBackend, job_id: str, tell: Say) -> None:
    try:
        backend.cancel(job_id)
    except (OSError, ObjectNotFoundError) as error:
        tell(
            f"Job {job_id} was not stopped: {error} Stop it with `berd cancel {job_id}`."
        )
    else:
        tell(f"Job {job_id} is stopped.")


def wait_for_the_end(
    storage: Storage,
    job_id: str,
    tell: Say,
    pause: Callable[[float], object],
    now: Callable[[], float],
) -> JobStatus:
    """Waits until the job has ended, and tells how far it is now and then."""
    told_at, told = now(), 0
    while (found := job_status(storage, job_id)).state in RUNNING:
        if found.frames_done != told and now() - told_at >= PROGRESS_SECONDS:
            told_at, told = now(), found.frames_done
            tell(f"{found.frames_done} of {found.frames_total} frames")
        pause(POLL_SECONDS)
    return found


def render_the_sample(
    storage: Storage,
    backend: RenderBackend,
    tell: Say,
    where: str = THIS_MACHINE,
    pause: Callable[[float], object] = time.sleep,
    now: Callable[[], float] = time.monotonic,
) -> str:
    """Renders the sample into a video with the backend, and gives the lines that end it.

    A Ctrl-C while the job renders stops the job before it ends the command.
    """
    scene = sample.store(storage)
    tell(what_renders(scene, where))
    started = now()
    job_id = operations.submit(storage, backend, scene.snapshot_id)["job_id"]
    tell(f"Job {job_id} renders. Ctrl-C stops it.")
    try:
        ended = wait_for_the_end(storage, job_id, tell, pause, now)
    except KeyboardInterrupt:
        stop(backend, job_id, tell)
        raise
    if ended.state is not JobState.DONE:
        raise OperationError(
            f"The sample did not render into a video: job {job_id} "
            f"{operations.without_video(ended).removeprefix('it ')}"
        )
    video = operations.fetch_video(storage, job_id)
    return (
        f"{shown(video['link'])} is the video of the sample: {ended.frames_total} "
        f"frames, {seconds(video['duration'])} long, rendered on {where} in "
        f"{seconds(now() - started)}."
    )


def shown(link: str) -> str:
    return link.removeprefix("file://")


def on_this_machine(tell: Say) -> str:
    storage = folder_of_this_machine()
    blender = blender_for_the_sample(tell)
    backend = backend_for(storage, blender, video_by_blender=True)
    return render_the_sample(storage, backend, tell)


def run(options: argparse.Namespace) -> int:
    try:
        ended = on_this_machine(say)
    except (
        OperationError,
        JobError,
        SnapshotError,
        InstallError,
        InvalidKeyError,
        ObjectNotFoundError,
        OSError,
        tarfile.TarError,
    ) as error:
        print(f"{COMMAND}: {error}", file=sys.stderr)
        return 1
    print(ended)
    return 0


def add_command(commands: Any) -> None:
    command = commands.add_parser(
        "demo",
        help="render the sample scene of berd into a video, to try berd",
        description=(
            "Render the sample scene that berd brings into a video on this "
            "machine, to try berd: no account, no scene file, and nothing is "
            "asked. The Blender berd is pinned to renders it and makes the "
            "video, and is downloaded first when this machine does not have it. "
            "How far the job is goes to stderr, and the last line, which names "
            "the video, to stdout. Ctrl-C stops the job."
        ),
    )
    command.set_defaults(run=run)
