import asyncio
import functools
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from datetime import timedelta
from importlib.metadata import version
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP, Image
from mcp.types import Tool, ToolAnnotations
from modal.exception import AuthError

from blendercloud import operations, workstation_tools
from blendercloud.backends.backend_choice import backend_for
from blendercloud.core.live_blender import (
    NOTHING_LISTENS,
    BlenderError,
    BlenderUnreachableError,
)
from blendercloud.core.look import Mode
from blendercloud.core.look import look as look_at_blender
from blendercloud.core.modal_sign_in import not_signed_in
from blendercloud.core.snapshot import PreflightError
from blendercloud.core.storage_setting import chosen_storage
from blendercloud.operations import (
    DEFAULT_LINK_LIFETIME,
    DEFAULT_PREVIEW_SIZE,
    MAX_WAIT_SECONDS,
    PREVIEW_SIZES,
    OperationError,
)
from blendercloud.workstation_blender import NO_WORKSTATION, chosen_blender

LOOK_DESCRIPTION = (
    "Image of the scene that is open in Blender. Changes nothing in the scene.\n"
    'mode "viewport": the 3D viewport as it is drawn now. Fast. '
    "For layout and geometry. Needs a Blender with a window.\n"
    'mode "render": a preview render through the scene camera with Cycles, '
    "at half resolution and few samples. Takes seconds. For lighting and materials."
)
RUN_PYTHON_DESCRIPTION = (
    "Runs Python in the Blender that is open, with bpy. The way to change the "
    "scene. The code can do whatever Blender can.\n"
    "code: puts what it has to tell in the dict result, as JSON values. "
    "Returns result. An error of the code comes back with its traceback."
)
SAVE_SNAPSHOT_DESCRIPTION = (
    "Saves a snapshot: a packed copy of the scene that is open in Blender, "
    "unsaved changes included. Changes nothing in the scene. Returns snapshot_id, "
    "frame range, resolution and the findings of a check of the scene.\n"
    "When the check finds an error, nothing is saved and the error lists the "
    "findings. force saves the snapshot anyway.\n"
    "project: a folder. Files the scene uses from outside it are listed as warnings."
)
SUBMIT_RENDER_DESCRIPTION = (
    "Starts a job that renders every frame of a snapshot and encodes the video. "
    "Returns job_id at once: the job runs in the background. "
    "Call job_status to follow it."
)
JOB_STATUS_DESCRIPTION = (
    "How far a job is: state (rendering, stitching, done, failed or cancelled), "
    "frames_done, frames_total, last_error, seconds_running, seconds_left, "
    "rendered_on (devices per frame range), estimated_seconds and estimated_cost "
    "(whole job, dollars). Estimates are null if unknown.\n"
    "wait_seconds: answers when state changes, or after that many seconds "
    f"with the progress as it is then. {MAX_WAIT_SECONDS} at most."
)
FETCH_PREVIEW_FRAME_DESCRIPTION = (
    "One rendered frame of a job as an image, also while the job is rendering.\n"
    "frame: the last frame rendered so far, unless given.\n"
    f"size: longer side of the image at most, {PREVIEW_SIZES[0]} to "
    f"{PREVIEW_SIZES[-1]} pixels."
)
FETCH_VIDEO_DESCRIPTION = (
    "Link to the video of a job that is done, with its size in bytes, "
    "its duration in seconds and when the link expires."
)
CANCEL_JOB_DESCRIPTION = (
    "Stops a job for good and returns its state. A job that has ended stays as it is."
)
START_WORKSTATION_DESCRIPTION = (
    "Starts a Blender on Modal for a machine that has none, or finds the one it "
    "started. look, run_python and save_snapshot then use it. Costs "
    f"about ${workstation_tools.dollars_an_hour():.2f} an hour until "
    f"stop_workstation; ends after {workstation_tools.idle_minutes()} idle "
    "minutes.\n"
    "scene: a .blend file on this machine to open in it.\n"
    'While state is "starting", call again.'
)
STOP_WORKSTATION_DESCRIPTION = (
    "Stops that workstation, so it costs no more. What is open in it is lost: "
    "save a snapshot first."
)
NO_BLENDER_ON_THIS_MACHINE = (
    " On a machine with no Blender to open, the tool start_workstation starts one "
    "on Modal, which costs money while it runs."
)
NO_WORKSTATION_ANY_MORE = (
    " The tool start_workstation starts it again, with Blender's default scene: "
    "what was open in it is gone."
)
SAVE_AS_IT_IS = (
    "Fix the scene and save a snapshot again. "
    "Set force to true only if the user wants the scene rendered as it is."
)
DEFAULT_LINK_MINUTES = DEFAULT_LINK_LIFETIME // timedelta(minutes=1)
READS = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
ADDS = ToolAnnotations(destructiveHint=False, openWorldHint=False)
STOPS = ToolAnnotations(destructiveHint=True, idempotentHint=True, openWorldHint=False)
RUNS_CODE = ToolAnnotations(destructiveHint=True, openWorldHint=True)
STARTS = ToolAnnotations(destructiveHint=True, openWorldHint=False)


class Server(FastMCP):
    async def list_tools(self) -> list[Tool]:
        return [
            tool.model_copy(update={"inputSchema": without_titles(tool.inputSchema)})
            for tool in await super().list_tools()
        ]


def without_titles(schema: Any) -> Any:
    if isinstance(schema, list):
        return [without_titles(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    return {
        key: without_titles(value)
        for key, value in schema.items()
        if key != "title" or not isinstance(value, str)
    }


server = Server("blendercloud")


def on_a_thread[**P, T](work: Callable[P, T]) -> Callable[P, Awaitable[T]]:
    @functools.wraps(work)
    async def tool(*arguments: P.args, **options: P.kwargs) -> T:
        return await asyncio.to_thread(work, *arguments, **options)

    return tool


def with_a_way_to_a_blender[**P, T](work: Callable[P, T]) -> Callable[P, T]:
    @functools.wraps(work)
    def tool(*arguments: P.args, **options: P.kwargs) -> T:
        try:
            return work(*arguments, **options)
        except AuthError as error:
            raise OperationError(not_signed_in(error)) from error
        except BlenderUnreachableError as error:
            told = str(error)
            if told.startswith(NOTHING_LISTENS):
                raise OperationError(told + NO_BLENDER_ON_THIS_MACHINE) from error
            if told.startswith(NO_WORKSTATION):
                raise OperationError(told + NO_WORKSTATION_ANY_MORE) from error
            raise

    return tool


@server.tool(description=LOOK_DESCRIPTION, annotations=READS)
@on_a_thread
@with_a_way_to_a_blender
def look(mode: Mode) -> Image:
    return Image(data=look_at_blender(mode, chosen_blender()).image, format="jpeg")


@server.tool(
    description=RUN_PYTHON_DESCRIPTION, annotations=RUNS_CODE, structured_output=False
)
@on_a_thread
@with_a_way_to_a_blender
def run_python(code: str) -> dict[str, Any]:
    try:
        return {"result": chosen_blender().run(code)}
    except BlenderError as error:
        traceback = "\n".join(getattr(error, "__notes__", [])).strip()
        raise OperationError(traceback or str(error)) from error


@server.tool(
    description=SAVE_SNAPSHOT_DESCRIPTION, annotations=ADDS, structured_output=False
)
@on_a_thread
@with_a_way_to_a_blender
def save_snapshot(project: str | None = None, force: bool = False) -> dict[str, Any]:
    try:
        return operations.snapshot(
            chosen_storage(),
            project=Path(project) if project else None,
            force=force,
        )
    except PreflightError as error:
        raise operations.not_ready(error, SAVE_AS_IT_IS) from error


@server.tool(
    description=SUBMIT_RENDER_DESCRIPTION, annotations=ADDS, structured_output=False
)
@on_a_thread
def submit_render(snapshot_id: str) -> dict[str, Any]:
    storage = chosen_storage()
    return operations.submit(storage, backend_for(storage), snapshot_id)


@server.tool(
    description=JOB_STATUS_DESCRIPTION, annotations=READS, structured_output=False
)
@on_a_thread
def job_status(job_id: str, wait_seconds: int = 0) -> dict[str, Any]:
    return operations.status(chosen_storage(), job_id, wait_seconds)


@server.tool(
    description=FETCH_PREVIEW_FRAME_DESCRIPTION,
    annotations=READS,
    structured_output=False,
)
@on_a_thread
def fetch_preview_frame(
    job_id: str, frame: int | None = None, size: int = DEFAULT_PREVIEW_SIZE
) -> tuple[dict[str, Any], Image]:
    storage = chosen_storage()
    preview = asdict(operations.fetch_preview(storage, job_id, frame, size))
    image = Image(data=preview.pop("image"), format="jpeg")
    return preview, image


@server.tool(
    description=FETCH_VIDEO_DESCRIPTION, annotations=READS, structured_output=False
)
@on_a_thread
def fetch_video(
    job_id: str, expires_in_minutes: int = DEFAULT_LINK_MINUTES
) -> dict[str, Any]:
    lifetime = timedelta(minutes=expires_in_minutes)
    return operations.fetch_video(chosen_storage(), job_id, lifetime)


@server.tool(
    description=CANCEL_JOB_DESCRIPTION, annotations=STOPS, structured_output=False
)
@on_a_thread
def cancel_job(job_id: str) -> dict[str, Any]:
    storage = chosen_storage()
    return operations.cancel(backend_for(storage), job_id)


@server.tool(
    description=START_WORKSTATION_DESCRIPTION,
    annotations=STARTS,
    structured_output=False,
)
@on_a_thread
def start_workstation(scene: str = "") -> dict[str, Any]:
    return workstation_tools.start(Path(scene).expanduser() if scene else None)


@server.tool(
    description=STOP_WORKSTATION_DESCRIPTION, annotations=STOPS, structured_output=False
)
@on_a_thread
def stop_workstation() -> dict[str, Any]:
    return workstation_tools.stop()


def run() -> None:
    # FastMCP takes no version, and a server without one tells clients the version
    # of the MCP SDK.
    server._mcp_server.version = version("blendercloud")
    server.run(transport="stdio")
