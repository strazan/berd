import argparse
import json
import math
import sys
import tempfile
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from functools import partial
from importlib.metadata import version
from pathlib import Path
from types import TracebackType
from typing import Any, get_args

import modal
from modal.exception import AuthError

from berd import (
    blender_addon,
    blender_executable,
    blender_fetch,
    connect,
    demo,
    job_fetch,
    job_list,
    mcp_server,
    menubar,
    operations,
    render_sign_in,
    scene_render,
    setup,
    skills,
    spend,
    stop_all,
    what_runs,
    workstation,
)
from berd.backends import modal_deploy
from berd.backends.backend_choice import backend_for
from berd.backends.base import RenderBackend
from berd.backends.chunk_start import DEFAULT_START_MINUTES
from berd.backends.job_gpus import (
    DEFAULT_GPU,
    IN_ORDER,
    job_gpu,
    offered,
    with_spaces,
)
from berd.backends.local import BLENDER_VARIABLE, FFMPEG_VARIABLE
from berd.backends.modal_app import MAX_WORKERS, PACKAGE, source_fingerprint
from berd.backends.modal_backend import (
    DEFAULT_MAX_COST,
    DEFAULT_MAX_WORKERS,
    KEEP_DAYS_VARIABLE,
    MAX_COST_VARIABLE,
    MAX_WORKERS_VARIABLE,
    START_MINUTES_VARIABLE,
)
from berd.backends.modal_expiry import DEFAULT_KEEP_DAYS
from berd.core.job import (
    JobError,
    frame_name,
    frames_asked,
    resolution_asked,
    samples_asked,
)
from berd.core.live_blender import BlenderError
from berd.core.look import Mode
from berd.core.modal_sign_in import not_signed_in
from berd.core.snapshot import PreflightError, SnapshotError
from berd.core.storage import InvalidKeyError, ObjectNotFoundError, Storage
from berd.core.storage_setting import (
    DEFAULT_MODAL_VOLUME,
    DEFAULT_STORAGE_FOLDER,
    STORAGE_VARIABLE,
    chosen_storage,
)
from berd.operations import (
    DEFAULT_LINK_LIFETIME,
    DEFAULT_PREVIEW_SIZE,
    MAX_WAIT_SECONDS,
    PREVIEW_SIZES,
    WAITS,
    OperationError,
)
from berd.workstation import (
    WORKSTATION_VARIABLE,
    WorkstationError,
    workstation_name,
)
from berd.workstation_blender import open_scene, use_workstation

PREVIEW_FOLDER = "berd-previews"
LOOK_FOLDER = "berd-looks"
STANDARD_INPUT = "-"
WHICH_BLENDER = (
    f" The Blender is the workstation ${WORKSTATION_VARIABLE} names, else the one "
    "that is open on this machine with an MCP add-on, else the workstation that "
    "berd up started on this machine, while it runs."
)
NO_BLENDER_ON_THIS_MACHINE = (
    " On a machine with no Blender to open, `berd up` starts one on Modal, which "
    "costs money while it runs."
)
NO_WORKSTATION_ANY_MORE = (
    " It then has Blender's default scene, or the file after --scene: what was "
    "open in the workstation is gone."
)
A_SCENE_FILE_NEEDS_NO_OPEN_BLENDER = (
    " A snapshot of a scene file needs no Blender that is open: "
    "`berd snapshot --scene FILE`."
)
WHAT_SCENE_SAVES = (
    " With --scene the copy is of that .blend file as it is on disk, and no "
    "Blender has to be open: a Blender of this machine opens the file in the "
    "background, with no window and with the scripts of the file off. That is "
    f"the Blender ${BLENDER_VARIABLE} names, then the one berd blender install "
    "installed, then blender."
)
WHERE_A_JOB_RENDERS = (
    " The storage decides where the job renders: on Modal when it is a Modal "
    "Volume, on this machine when it is a folder. A machine with a Modal token "
    "and no storage setting renders on Modal, also when it has a Blender of its "
    f"own; to render on this machine there, name a folder with --storage or "
    f"${STORAGE_VARIABLE}. On Modal, --blender, --ffmpeg and their variables are "
    "not used."
)

WHAT_RENDER_DOES = (
    " It saves a snapshot of the .blend file as `berd snapshot --scene` does, "
    "starts its job as `berd submit` does, waits until the job has ended and "
    "prints the link to the video as `berd video` does. The ids of the snapshot "
    "and of the job, and then how far the job is, go to stderr; the last line, "
    "which is the link, goes to stdout. A job that fails or is cancelled has no "
    "video: the command then says why and exits 1. Ctrl-C while the job renders "
    "stops the job. On a machine with no Modal token, a render with --gpu or "
    "with a Modal Volume as its storage signs in to Modal with the browser "
    "first, when the command runs at a terminal; where there is none, it says "
    "which two variables take a token. A machine without the Blender berd "
    "renders with gets it first, as `berd blender install` brings it, and "
    "while the sign-in waits for the browser where there is one."
)
WHAT_FETCH_DOES = (
    f" The frames go to FOLDER/{job_fetch.FRAMES_FOLDER} as the PNG files the job "
    f"stored, and the video to FOLDER/{job_fetch.VIDEO_NAME}. A file that is in the "
    "folder already, with the size it has in storage, is left out: the same "
    "command goes on where an earlier one ended. A file appears in the folder "
    "whole or not at all. Of a job that is not done, what storage holds is "
    "fetched, and the last line says that the job is not done. What is fetched "
    "and how much, and then the progress, go to stderr; the last line, which "
    "names the folder, goes to stdout. A file of which no byte comes for "
    f"{job_fetch.SILENT_SECONDS:g} seconds ends the command."
)

WHAT_JOBS_LISTS = (
    " For each job it prints job_id, state, submitted_at, seconds_running, "
    "frames_done, frames_total, gpu, max_cost, estimated_cost, counted_cost "
    "and counted_final: the amounts in US dollars, and null where the job has "
    "none, as a job on the local machine has no limit, no estimate and no "
    "count. counted_cost is what a job on Modal has cost by the count its "
    "limit is held against: so far while it runs, and in the end, with "
    "counted_final true, once it has ended. more says whether the storage "
    "holds more jobs than were listed. A job whose job.json cannot be read is "
    "under unreadable, with the reason in why. The jobs are those of one "
    "storage: --storage names another. Modal removes a job with its files "
    "after the days its storage keeps jobs, and the list has it no more."
)
WHAT_RUNNING_SHOWS = (
    "Show what runs on Modal now, in the workspace of the token, and what it "
    "costs a minute at the most: the jobs that have not ended, of every storage, "
    "and the workstations. Under jobs, each has job_id, storage, state, "
    "frames_done, frames_total, seconds_left, workers, gpu, max_cost, "
    "estimated_cost, counted_cost, which is what it has cost so far by the "
    "count its limit is held against, and dollars_per_minute_at_most: its job "
    "process and each "
    "worker that renders, at the price its cost limit counts them at, which for "
    "a worker without a GPU is far more than Modal bills. A job Modal still "
    "has and whose files could not be read is under jobs_not_read, with the "
    "reason in why. Under workstations, each has workstation, which is its "
    "name, sandbox_id, state, gpu, ends_at, dollars_per_hour, "
    "dollars_per_hour_every_core_busy and stop, the command that stops it. A "
    "workstation whose state is starting has not said yet what it is, and its "
    "other fields are null. dollars_per_minute_at_most of the answer is the "
    "jobs and the workstations together, a workstation with every core busy. "
    "nothing_runs is true when Modal has neither. A job on the local machine "
    "costs nothing on Modal and is not here: berd jobs --running lists it."
)
WHAT_STOP_STOPS = (
    "Stop everything that runs on Modal, in the workspace of the token: cancel "
    "every job that has not ended, of every storage, as berd cancel does, and "
    "stop every workstation, of every machine, as berd down does. In a "
    "workspace that several people use, that is their jobs and workstations "
    "too. A cancelled job stays cancelled and keeps the frames it has. What "
    "is open in a workstation and is in no snapshot is lost. jobs_stopped has "
    "each job with job_id, storage and state, which is cancelled, or done for "
    "a job that had its video by then. workstations_stopped has each "
    "workstation with its name and its sandbox_id. not_stopped has what could "
    "not be stopped, with the reason in why: the command then says so on "
    "stderr and exits 1, and the same command tries again. A job on the local "
    "machine is not stopped: berd cancel stops one job, and berd down one "
    "workstation."
)
WHAT_COST_SHOWS = (
    " billed_by_modal is what Modal's billing report says for the period, in US "
    "dollars: jobs, which is the app that renders, workstations, and "
    "rest_of_the_workspace, which is everything else the workspace of the "
    "token ran; by_app, by_resource and by_day; read_at; and for a whole "
    "month, month, with what Modal metered, its adjustments, as credits, and "
    "what it billed. Modal's figures are some minutes behind. When Modal does "
    "not give the billing, billed_by_modal is null and not_billed_why says "
    "why: the token reads it when its user is an Owner or a Manager of the "
    "workspace or has the role Billing viewer. counted_by_berd is what the "
    "jobs of the storage that ended in the period cost by their own count, "
    "the figure their cost limits are held against, which is at or above the "
    "bill: jobs, cost, and not_final, the jobs among them whose process was "
    "gone before it closed them. A job that still runs is not in it. Days and "
    "months begin at midnight UTC, as Modal's do, and a week on Monday."
)

Verb = Callable[[argparse.Namespace], Any]


def serve_mcp(options: argparse.Namespace) -> int:
    if options.workstation:
        use_workstation(options.workstation, for_good=True)
    mcp_server.run()
    return 0


with_a_way_to_a_blender = operations.naming_a_way_to_a_blender(
    NO_BLENDER_ON_THIS_MACHINE, NO_WORKSTATION_ANY_MORE
)


@with_a_way_to_a_blender
def look(options: argparse.Namespace) -> dict[str, Any]:
    found = operations.look(options.mode)
    image = options.output
    if image is None:
        folder = Path(tempfile.gettempdir()) / LOOK_FOLDER
        folder.mkdir(parents=True, exist_ok=True)
        image = folder / f"{options.mode}-{datetime.now(UTC):%Y%m%d-%H%M%S-%f}.jpg"
    image.write_bytes(found.image)
    return {
        "image": str(image.absolute()),
        "mode": options.mode,
        "seconds": round(found.seconds, 2),
    }


def code_of(options: argparse.Namespace) -> str:
    if (options.code is None) == (options.file is None):
        raise OperationError(
            "Give the Python once: as a file, as - to read it from the standard "
            "input, or after -c."
        )
    if options.code is not None:
        return options.code
    if options.file == STANDARD_INPUT:
        return sys.stdin.read()
    return Path(options.file).read_text()


@with_a_way_to_a_blender
def python(options: argparse.Namespace) -> dict[str, Any]:
    return operations.run_python(code_of(options))


with_a_way_to_a_snapshot = operations.naming_a_way_to_a_blender(
    NO_BLENDER_ON_THIS_MACHINE + A_SCENE_FILE_NEEDS_NO_OPEN_BLENDER,
    NO_WORKSTATION_ANY_MORE,
)


@with_a_way_to_a_snapshot
def snapshot(options: argparse.Namespace) -> dict[str, Any]:
    storage = chosen_storage(options.storage)
    try:
        return operations.snapshot(
            storage, scene=options.scene, project=options.project, force=options.force
        )
    except PreflightError as error:
        raise operations.not_ready(
            error, "Fix the scene, or save the snapshot as it is with --force."
        ) from error


def backend_of_the_job(storage: Storage, options: argparse.Namespace) -> RenderBackend:
    return backend_for(
        storage,
        options.blender,
        options.ffmpeg,
        options.max_workers,
        options.max_cost,
        options.keep_days,
        options.start_minutes,
        options.gpu,
    )


def submit(options: argparse.Namespace) -> dict[str, Any]:
    storage = chosen_storage(options.storage)
    return operations.submit(
        storage,
        backend_of_the_job(storage, options),
        options.snapshot,
        options.frames,
        options.resolution,
        options.samples,
    )


def render(options: argparse.Namespace) -> str:
    why_to_sign_in = render_sign_in.why_to_sign_in(options.storage, options.gpu)
    with blender_fetch.blender_coming(say) as wait_until_blender_is_in_place:
        if why_to_sign_in:
            render_sign_in.sign_in(why_to_sign_in, say)
        wait_until_blender_is_in_place()
    storage = chosen_storage(options.storage)
    return scene_render.video_of_a_scene_file(
        storage,
        backend_of_the_job(storage, options),
        options.scene,
        say,
        frames=options.frames,
        resolution=options.resolution,
        samples=options.samples,
        force=options.force,
    )


def video_of_the_sample(options: argparse.Namespace) -> str:
    return demo.video_asked_for(options, say)


def status(options: argparse.Namespace) -> dict[str, Any]:
    storage = chosen_storage(options.storage)
    return operations.status(storage, options.job, options.wait)


def jobs(options: argparse.Namespace) -> dict[str, Any]:
    storage = chosen_storage(options.storage)
    return job_list.jobs(storage, options.limit, options.running)


def running(options: argparse.Namespace) -> dict[str, Any]:
    return what_runs.what_runs()


def stop(options: argparse.Namespace) -> int:
    left: list[dict[str, Any]] = []

    def stopped(_: argparse.Namespace) -> dict[str, Any]:
        result = stop_all.stop_all()
        left.extend(result["not_stopped"])
        return result

    exit_status = report("stop", stopped, options)
    if left:
        print(f"berd stop: {stop_all.said_of_what_is_left(left)}", file=sys.stderr)
        return 1
    return exit_status


def cost(options: argparse.Namespace) -> dict[str, Any]:
    storage = chosen_storage(options.storage)
    try:
        return spend.spend(storage, options.period)
    except spend.PeriodError as error:
        raise OperationError(f"{error}.") from error


def cancel(options: argparse.Namespace) -> dict[str, Any]:
    storage = chosen_storage(options.storage)
    return operations.cancel(backend_for(storage), options.job)


def preview(options: argparse.Namespace) -> dict[str, Any]:
    storage = chosen_storage(options.storage)
    found = operations.fetch_preview(storage, options.job, options.frame, options.size)
    image = options.output
    if image is None:
        folder = Path(tempfile.gettempdir()) / PREVIEW_FOLDER
        folder.mkdir(parents=True, exist_ok=True)
        name = Path(frame_name(found.frame)).with_suffix(".jpg")
        image = folder / f"{found.job_id}_{name}"
    image.write_bytes(found.image)
    return {
        "job_id": found.job_id,
        "frame": found.frame,
        "image": str(image.absolute()),
        "width": found.width,
        "height": found.height,
    }


def video(options: argparse.Namespace) -> dict[str, Any]:
    storage = chosen_storage(options.storage)
    return operations.fetch_video(storage, options.job, options.expires_in)


def fetch(options: argparse.Namespace) -> str:
    storage = chosen_storage(options.storage)
    folder = options.folder and options.folder.expanduser()
    return job_fetch.fetch(storage, options.job, folder, say)


def say(line: str) -> None:
    print(line, file=sys.stderr, flush=True)


def as_json(result: dict[str, Any]) -> str:
    return json.dumps(result, indent=2)


def report(
    name: str,
    verb: Verb,
    options: argparse.Namespace,
    shown: Callable[[Any], str] = as_json,
) -> int:
    try:
        result = verb(options)
    except AuthError as error:
        print(f"berd {name}: {not_signed_in(error)}", file=sys.stderr)
        return 1
    except (
        OperationError,
        JobError,
        SnapshotError,
        BlenderError,
        InvalidKeyError,
        ObjectNotFoundError,
        OSError,
        WorkstationError,
        modal.exception.Error,
    ) as error:
        print(f"berd {name}: {error}", file=sys.stderr)
        return 1
    print(shown(result))
    return 0


def preview_size(value: str) -> int:
    if not value.isdecimal() or int(value) not in PREVIEW_SIZES:
        raise argparse.ArgumentTypeError(
            f"{value!r} is not a size from {PREVIEW_SIZES[0]} to {PREVIEW_SIZES[-1]}"
        )
    return int(value)


def wait(value: str) -> int:
    if not value.isdecimal() or int(value) not in WAITS:
        raise argparse.ArgumentTypeError(
            f"{value!r} is not a wait from {WAITS[0]} to {MAX_WAIT_SECONDS} seconds"
        )
    return int(value)


def minutes(value: str) -> timedelta:
    if not value.isdecimal() or int(value) < 1:
        raise argparse.ArgumentTypeError(f"{value!r} is not a number of minutes")
    return timedelta(minutes=int(value))


def workers(value: str) -> int:
    if not value.isdecimal() or int(value) < 1:
        raise argparse.ArgumentTypeError(f"{value!r} is not a number of workers")
    return int(value)


def jobs_at_most(value: str) -> int:
    if not value.isdecimal() or int(value) < 1:
        raise argparse.ArgumentTypeError(f"{value!r} is not a number of jobs")
    return int(value)


def period(value: str) -> str:
    if value not in spend.PERIODS and not spend.A_MONTH.fullmatch(value):
        raise argparse.ArgumentTypeError(
            f"{value!r} is not a period: {', '.join(spend.PERIODS)}, or a month "
            "as 2026-12"
        )
    return value


def dollars(value: str) -> float:
    try:
        amount = float(value)
    except ValueError:
        amount = 0
    if not 0 < amount < math.inf:
        raise argparse.ArgumentTypeError(f"{value!r} is not a number of dollars")
    return amount


def days(value: str) -> int:
    if not value.isdecimal() or int(value) < 1:
        raise argparse.ArgumentTypeError(f"{value!r} is not a number of days")
    return int(value)


def minutes_to_wait(value: str) -> float:
    try:
        amount = float(value)
    except ValueError:
        amount = 0
    if not 0 < amount < math.inf:
        raise argparse.ArgumentTypeError(f"{value!r} is not a number of minutes")
    return amount


def cards_of_a_job(named_first: str, value: str) -> str:
    try:
        return job_gpu(value) or DEFAULT_GPU
    except JobError as error:
        raise argparse.ArgumentTypeError(
            f"{error} A name with spaces goes in quotes on the command line, as "
            f'--gpu "{with_spaces(DEFAULT_GPU)}". The {named_first} goes before --gpu.'
        ) from error


def frames_of_a_job(value: str) -> str:
    try:
        frames_asked(value)
    except JobError as error:
        raise argparse.ArgumentTypeError(f"{error}.") from error
    return value


def resolution_of_the_frames(value: str) -> str:
    try:
        resolution_asked(value)
    except JobError as error:
        raise argparse.ArgumentTypeError(f"{error}.") from error
    return value


def samples_of_a_frame(value: str) -> int:
    try:
        return samples_asked(value)
    except JobError as error:
        raise argparse.ArgumentTypeError(f"{error}.") from error


def add_scene_commands(commands: Any) -> None:
    command = commands.add_parser(
        "look",
        help="write an image of the scene that is open in Blender to a file",
        description=(
            "Write an image of the scene that is open in Blender to a JPEG file "
            "and print its path. Changes nothing in the scene. With --mode "
            "viewport the image is the 3D viewport as it is drawn now, which "
            "needs a Blender with a window. With --mode render it is a preview "
            "render through the scene camera with Cycles, at half resolution and "
            f"few samples.{WHICH_BLENDER}"
        ),
    )
    command.add_argument(
        "--mode",
        choices=get_args(Mode),
        default="render",
        help="what the image shows (default: render)",
    )
    command.add_argument(
        "--output",
        type=Path,
        metavar="FILE",
        help=f"where to write the image (default: {LOOK_FOLDER}/ in the temporary directory)",
    )
    command.set_defaults(run=partial(report, "look", look))
    command = commands.add_parser(
        "python",
        help="run Python in the Blender that is open, to change the scene",
        description=(
            "Run Python in the Blender that is open, with bpy, and print as "
            "result what the code put in the dict result, which must be JSON "
            "values. The code can do whatever Blender can. An error of the code "
            f"is printed with its traceback, and the command exits 1.{WHICH_BLENDER}"
        ),
    )
    command.add_argument(
        "file",
        nargs="?",
        metavar="FILE",
        help=f"file with the Python, or {STANDARD_INPUT} to read it from the standard input",
    )
    command.add_argument("-c", dest="code", metavar="CODE", help="the Python itself")
    command.set_defaults(run=partial(report, "python", python))


def add_render_commands(commands: Any) -> None:
    def add(
        name: str,
        verb: Verb,
        help: str,
        more: str = "",
        shown: Callable[[Any], str] = as_json,
    ) -> argparse.ArgumentParser:
        command = commands.add_parser(
            name, help=help, description=f"{help[0].upper()}{help[1:]}.{more}"
        )
        command.add_argument(
            "--storage",
            metavar="STORAGE",
            help=(
                "storage: a folder, or modal://NAME for the Modal Volume NAME "
                f"(default: ${STORAGE_VARIABLE}, then modal://{DEFAULT_MODAL_VOLUME} "
                f"if this machine has a Modal token, then ~/{DEFAULT_STORAGE_FOLDER})"
            ),
        )
        command.set_defaults(run=partial(report, name, verb, shown=shown))
        return command

    command = add(
        "render",
        render,
        "render a scene file into a video, from the file to the link in one command",
        WHAT_RENDER_DOES + WHERE_A_JOB_RENDERS,
        shown=str,
    )
    command.add_argument("scene", type=Path, metavar="FILE", help="the .blend file")
    command.add_argument(
        "--force",
        action="store_true",
        help="render the scene although it is not ready to render",
    )
    add_job_options(command, "scene file")
    command = add(
        "snapshot",
        snapshot,
        "save a packed copy of the scene that is open in Blender to storage",
        WHICH_BLENDER + WHAT_SCENE_SAVES,
    )
    command.add_argument(
        "--scene",
        type=Path,
        metavar="FILE",
        help=(
            "save the snapshot of this .blend file, in place of the scene that is "
            "open in Blender"
        ),
    )
    command.add_argument(
        "--project",
        type=Path,
        metavar="FOLDER",
        help="warn about files the scene uses from outside this folder",
    )
    command.add_argument(
        "--force",
        action="store_true",
        help="save the snapshot although the scene is not ready to render",
    )
    command = add(
        "submit", submit, "start rendering a snapshot into a video", WHERE_A_JOB_RENDERS
    )
    command.add_argument("snapshot", help="snapshot id")
    add_job_options(command, "snapshot id")
    command = add("status", status, "show how far a job is")
    command.add_argument("job", help="job id")
    command.add_argument(
        "--wait",
        type=wait,
        default=0,
        metavar="SECONDS",
        help=(
            "answer when the state or the estimate changes, or after this many "
            f"seconds with the progress as it is then, {WAITS[0]} to "
            f"{MAX_WAIT_SECONDS} (default: 0)"
        ),
    )
    command = add(
        "preview", preview, "write one rendered frame of a job as a small JPEG"
    )
    command.add_argument("job", help="job id")
    command.add_argument(
        "--frame", type=int, help="frame to show (default: the last one rendered)"
    )
    command.add_argument(
        "--size",
        type=preview_size,
        default=DEFAULT_PREVIEW_SIZE,
        metavar="PIXELS",
        help=(
            f"longer side of the image at most, {PREVIEW_SIZES[0]} to "
            f"{PREVIEW_SIZES[-1]} (default: {DEFAULT_PREVIEW_SIZE})"
        ),
    )
    command.add_argument(
        "--output",
        type=Path,
        metavar="FILE",
        help=f"where to write the image (default: {PREVIEW_FOLDER}/ in the temporary directory)",
    )
    command = add("video", video, "print a link to the finished video of a job")
    command.add_argument("job", help="job id")
    command.add_argument(
        "--expires-in",
        type=minutes,
        default=DEFAULT_LINK_LIFETIME,
        metavar="MINUTES",
        help=(
            "minutes the link stays valid "
            f"(default: {DEFAULT_LINK_LIFETIME // timedelta(minutes=1)})"
        ),
    )
    command = add(
        "fetch",
        fetch,
        "fetch the frames and the video of a job to a folder on this machine",
        WHAT_FETCH_DOES,
        shown=str,
    )
    command.add_argument("job", help="job id")
    command.add_argument(
        "folder",
        nargs="?",
        type=Path,
        metavar="FOLDER",
        help=(
            "folder the files go to, made when it is not there (default: "
            f"{job_fetch.FOLDER_OF_A_JOB.format(job_id='<job id>')} in the folder "
            "the command runs in)"
        ),
    )
    add("cancel", cancel, "stop a job").add_argument("job", help="job id")
    command = add(
        "jobs",
        jobs,
        "list the jobs of a storage, the one submitted last first",
        WHAT_JOBS_LISTS,
    )
    command.add_argument(
        "--limit",
        type=jobs_at_most,
        default=job_list.DEFAULT_LIMIT,
        metavar="N",
        help=f"most jobs to list (default: {job_list.DEFAULT_LIMIT})",
    )
    command.add_argument(
        "--running",
        action="store_true",
        help="leave out the jobs that have ended: done, failed or cancelled",
    )
    command = add(
        "cost",
        cost,
        "show what was spent on Modal in a day, a week or a month",
        WHAT_COST_SHOWS,
    )
    command.add_argument(
        "--for",
        dest="period",
        type=period,
        default=spend.DEFAULT_PERIOD,
        metavar="PERIOD",
        help=(
            f"the period: {', '.join(spend.PERIODS)}, or a month as 2026-12 "
            f"(default: {spend.DEFAULT_PERIOD})"
        ),
    )


def add_job_options(command: argparse.ArgumentParser, named_first: str) -> None:
    command.add_argument(
        "--frames",
        type=frames_of_a_job,
        metavar="FRAMES",
        help=(
            "the frames the job renders: one frame, as 37, or a range, as 1-24, "
            "among the frames of the scene (default: every frame of the scene)"
        ),
    )
    command.add_argument(
        "--resolution",
        type=resolution_of_the_frames,
        metavar="RESOLUTION",
        help=(
            "the resolution the job renders its frames at: a share of the "
            "scene's, as 50%%, or a width and a height in pixels, as 1280x720 "
            "(default: the resolution of the scene)"
        ),
    )
    command.add_argument(
        "--samples",
        type=samples_of_a_frame,
        metavar="N",
        help=(
            "the samples the job renders each frame with, for a scene that "
            "renders with Cycles or EEVEE (default: the samples of the scene)"
        ),
    )
    command.add_argument(
        "--blender",
        metavar="PATH",
        help=(
            "Blender executable, for a job that renders on this machine "
            f"(default: ${BLENDER_VARIABLE}, then the one berd blender install "
            "installed, then blender)"
        ),
    )
    command.add_argument(
        "--ffmpeg",
        metavar="PATH",
        help=(
            "ffmpeg executable, for a job that renders on this machine "
            f"(default: ${FFMPEG_VARIABLE}, then ffmpeg)"
        ),
    )
    command.add_argument(
        "--max-workers",
        type=workers,
        metavar="N",
        help=(
            f"most workers that render a job on Modal at once, {MAX_WORKERS} at "
            f"most (default: ${MAX_WORKERS_VARIABLE}, then {DEFAULT_MAX_WORKERS})"
        ),
    )
    command.add_argument(
        "--max-cost",
        type=dollars,
        metavar="DOLLARS",
        help=(
            "most a job on Modal may cost before it is stopped, in US dollars "
            f"(default: ${MAX_COST_VARIABLE}, then {DEFAULT_MAX_COST:g})"
        ),
    )
    command.add_argument(
        "--keep-days",
        type=days,
        metavar="DAYS",
        help=(
            "days after which Modal removes the jobs of this storage that nothing "
            f"was written for since (default: ${KEEP_DAYS_VARIABLE}, then "
            f"{DEFAULT_KEEP_DAYS})"
        ),
    )
    command.add_argument(
        "--start-minutes",
        type=minutes_to_wait,
        metavar="MINUTES",
        help=(
            "minutes a chunk of a job on Modal may wait for a worker while no "
            "worker of the job renders, before the job is stopped "
            f"(default: ${START_MINUTES_VARIABLE}, then {DEFAULT_START_MINUTES:g})"
        ),
    )
    command.add_argument(
        "--gpu",
        nargs="?",
        const=DEFAULT_GPU,
        type=partial(cards_of_a_job, named_first),
        metavar="CARDS",
        help=(
            "render a job on Modal on workers with a GPU: for a scene that "
            "renders with Cycles or EEVEE. It costs more a second and far less a "
            f"frame. CARDS is {offered()}, or several in the order the job is to "
            f"ask for them, as {IN_ORDER}: a chunk whose card does not come is "
            "called with the next as well, after 20 seconds or after a minute. "
            f'A name can have spaces for its hyphens, in quotes: "'
            f'{with_spaces(DEFAULT_GPU)}". {DEFAULT_GPU} when '
            "none is named (default: workers without a GPU)"
        ),
    )


class Version(argparse.Action):
    def __init__(self, option_strings: Sequence[str], dest: str) -> None:
        super().__init__(
            option_strings,
            dest,
            nargs=0,
            default=argparse.SUPPRESS,
            help=(
                "print the version of berd and the fingerprint of the source it "
                "was built from, then exit. Two installs with the same fingerprint "
                "are the same berd"
            ),
        )

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: object,
        option_string: str | None = None,
    ) -> None:
        print(f"{parser.prog} {version(PACKAGE)} (source {source_fingerprint()})")
        parser.exit()


def command_line() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="berd",
        description=(
            "Render Blender scenes into videos on Modal, driven from an AI client. "
            "A job on Modal renders on CPU workers, or on workers with a GPU when "
            "it is submitted with --gpu, which is for a scene that renders with "
            "Cycles or EEVEE."
        ),
    )
    parser.add_argument("--version", action=Version)
    commands = parser.add_subparsers(metavar="command", required=True)
    demo.add_command(commands).set_defaults(
        run=partial(report, "demo", video_of_the_sample, shown=str)
    )
    setup.add_command(commands)
    served = commands.add_parser(
        "mcp", help="serve the tools to an AI client as an MCP server on stdio"
    )
    served.add_argument(
        "--workstation",
        type=workstation_name,
        metavar="NAME",
        help=(
            "take the Blender of this workstation on Modal instead of a Blender "
            f"on this machine (default: ${WORKSTATION_VARIABLE})"
        ),
    )
    served.set_defaults(run=serve_mcp)
    connect.add_command(commands)
    skills.add_command(commands)
    blender_addon.add_command(blender_executable.add_command(commands))
    add_scene_commands(commands)
    add_render_commands(commands)
    modal_deploy.add_command(commands)
    workstation.add_commands(commands, open_scene)
    commands.add_parser(
        "running",
        help="show what runs on Modal now and what it costs a minute",
        description=WHAT_RUNNING_SHOWS,
    ).set_defaults(run=partial(report, "running", running))
    command = commands.add_parser(
        "stop",
        help="stop every job and every workstation on Modal, with --all",
        description=WHAT_STOP_STOPS,
    )
    command.add_argument(
        "--all",
        action="store_true",
        required=True,
        help="stop them all. The command does nothing without it",
    )
    command.set_defaults(run=stop)
    menubar.add_command(commands)
    return parser


def no_traceback_of_ctrl_c(
    kind: type[BaseException], error: BaseException, traceback: TracebackType | None
) -> None:
    """Stands in for sys.excepthook once Ctrl-C has ended a command.

    Python then ends the process as before: what is registered for the exit
    runs, and the process ends by the signal, so a shell that waits for the
    command ends the loop or the script it was in.
    """
    if not issubclass(kind, KeyboardInterrupt):
        sys.__excepthook__(kind, error, traceback)


def main(arguments: Sequence[str] | None = None) -> int:
    options = command_line().parse_args(arguments)
    try:
        return options.run(options)
    except KeyboardInterrupt:
        sys.excepthook = no_traceback_of_ctrl_c
        raise
