import argparse
import os
import tarfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from berd import operations, sample, scene_render
from berd.backends.backend_choice import backend_for
from berd.backends.base import RenderBackend
from berd.backends.job_gpus import (
    DEFAULT_GPU,
    IN_ORDER,
    job_gpu,
    offered,
    with_spaces,
)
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
from berd.core.job import JobError
from berd.core.snapshot import Manifest
from berd.core.storage import Storage
from berd.core.storage_setting import (
    chosen_storage,
    folder_of_this_machine,
    volume_on_modal,
)
from berd.operations import OperationError
from berd.render_sign_in import A_GPU_IS_ON_MODAL, is_to_sign_in, sign_in

COMMAND = "berd demo"
HELP = "render the sample scene of berd into a video, to try berd"
WHAT_DEMO_DOES = (
    "Render the sample scene that berd brings into a video on this machine, to "
    "try berd: no account, no scene file, and nothing is asked. The Blender "
    "berd is pinned to renders it and makes the video, and is downloaded first "
    "when this machine does not have it. The ids of the snapshot and of the "
    "job, and then how far the job is, go to stderr; the last line, which is "
    "the link to the video, goes to stdout. Ctrl-C while the job renders stops "
    "the job. With --cloud the sample renders on Modal instead, in the "
    "workspace of the Modal token of this machine, which Modal bills: no "
    "Blender is fetched for that, the job is stopped before it costs more than "
    "its cost limit, and on a machine with no Modal token the command signs in "
    "to Modal with the browser first, when it runs at a terminal."
)
CLOUD_IS_ON_MODAL = "--cloud renders the sample on Modal"
RENDERS_HERE_WITHOUT_A_TOKEN = (
    " Without --cloud and without --gpu, the sample renders on this machine, "
    "with no token."
)

Say = Callable[[str], object]


def blender_for_the_sample(say: Say) -> Path | str:
    """The Blender that renders the sample on this machine: the pinned one, fetched when it is not there."""
    named = os.environ.get(BLENDER_VARIABLE)
    if named:
        return named
    found = installed_blender()
    if found is not None:
        return found
    try:
        build = pinned_build()
        say(
            f"This machine has no Blender {build.version} yet. It is fetched once, "
            f"{build.size // MEGABYTE} MB."
        )
        fetched = install(build, install_root()).blender
        check_it_starts(fetched, build.version)
    except (InstallError, tarfile.TarError) as error:
        raise OperationError(str(error)) from error
    return fetched


def said_of_the_sample(scene: Manifest) -> str:
    width, height = scene.resolution
    engine = scene_render.ENGINES.get(scene.engine, scene.engine)
    return (
        f"Snapshot {scene.snapshot_id} is the sample scene of berd, {sample.NAME}: "
        f"frames {scene.frame_start} to {scene.frame_end} at {width} by {height}, "
        f"rendered with {engine}."
    )


def video_of_the_sample(storage: Storage, backend: RenderBackend, say: Say) -> str:
    """Renders the sample with the backend, waits for its video and gives the link to it."""
    scene = sample.store(storage)
    say(said_of_the_sample(scene))
    job = operations.submit(storage, backend, scene.snapshot_id)
    say(scene_render.said_of_the_job(job))
    return scene_render.video_of_the_job(storage, backend, job["job_id"], say)


def on_this_machine(say: Say) -> str:
    storage = folder_of_this_machine()
    blender = blender_for_the_sample(say)
    backend = backend_for(storage, blender, video_by_blender=True)
    return video_of_the_sample(storage, backend, say)


def on_modal(cloud: bool, gpu: str | None, say: Say) -> str:
    """Renders the sample on Modal, after a sign-in where the machine has no token.

    The sample goes to Modal as the snapshot it is, so no Blender of this
    machine is asked for.
    """
    why = CLOUD_IS_ON_MODAL if cloud else A_GPU_IS_ON_MODAL
    if is_to_sign_in(why, COMMAND, RENDERS_HERE_WITHOUT_A_TOKEN):
        sign_in(why, say)
    storage = chosen_storage(volume_on_modal())
    return video_of_the_sample(storage, backend_for(storage, gpu=gpu), say)


def video_asked_for(options: argparse.Namespace, say: Say) -> str:
    if options.cloud or options.gpu:
        return on_modal(options.cloud, options.gpu, say)
    return on_this_machine(say)


def cards(value: str) -> str:
    try:
        return job_gpu(value) or DEFAULT_GPU
    except JobError as error:
        raise argparse.ArgumentTypeError(
            f"{error} A name with spaces goes in quotes on the command line, as "
            f'--gpu "{with_spaces(DEFAULT_GPU)}".'
        ) from error


def add_command(commands: Any) -> argparse.ArgumentParser:
    command = commands.add_parser("demo", help=HELP, description=WHAT_DEMO_DOES)
    command.add_argument(
        "--cloud",
        action="store_true",
        help=(
            "render the sample on Modal in place of this machine: on workers "
            "without a GPU, unless --gpu is given"
        ),
    )
    command.add_argument(
        "--gpu",
        nargs="?",
        const=DEFAULT_GPU,
        type=cards,
        metavar="CARDS",
        help=(
            "render the sample on Modal on workers with a GPU, with --cloud or "
            f"without it. CARDS is {offered()}, or several in the order the job "
            f"is to ask for them, as {IN_ORDER}. {DEFAULT_GPU} when none is named"
        ),
    )
    return command
