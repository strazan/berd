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

from berd import operations, workstation_tools
from berd.backends.backend_choice import backend_for
from berd.backends.job_gpus import IN_ORDER
from berd.core.look import Mode
from berd.core.snapshot import PreflightError
from berd.core.storage_setting import chosen_storage
from berd.operations import (
    DEFAULT_LINK_LIFETIME,
    DEFAULT_PREVIEW_SIZE,
    MAX_WAIT_SECONDS,
    PREVIEW_SIZES,
)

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
    "Saves a snapshot: a packed copy of the scene open in Blender, "
    "unsaved changes included. Changes nothing in the scene. Returns snapshot_id, "
    "frame range, resolution and the findings of a check of the scene.\n"
    "When it finds an error, nothing is saved and the error lists the "
    "findings. force saves anyway.\n"
    "scene: a .blend file on this machine, saved in place of the open scene. "
    "Needs no open Blender. Its scripts stay off.\n"
    "project: a folder. Files the scene uses from outside it are listed as warnings."
)
SUBMIT_RENDER_DESCRIPTION = (
    "Starts a job that renders a snapshot into a video. Returns job_id at once: "
    "the job runs in the background. job_status follows it.\n"
    "frames: one, or a range as 1-24. Default: all.\n"
    "resolution: of the frames, as 50% or 1280x720. Default: the scene's.\n"
    "samples: of a frame, with Cycles or EEVEE. Default: the scene's.\n"
    "gpu: on Modal, workers with a GPU: true, or cards in order, as "
    f"{IN_ORDER}."
)
JOB_STATUS_DESCRIPTION = (
    "How far a job is: state (rendering, stitching, done, failed or cancelled), "
    "frames_done, frames_total, last_error, seconds_running, seconds_left, "
    "rendered_on (devices per frame range), gpu, max_cost, estimated_cost "
    "(dollars), estimated_seconds. Estimates: whole job, null if unknown. "
    "counted_cost: dollars so far, at most, as of counted_at; counted_final. "
    "estimated_from: first_frame (too high, stops no job) or chunk. "
    "waiting_for_a_worker (chunks, seconds): chunks no worker has started on. "
    "workers (rendering, asked).\n"
    f"wait_seconds: seconds to wait, {MAX_WAIT_SECONDS} at most, for state or "
    "estimates to change."
)
FETCH_PREVIEW_FRAME_DESCRIPTION = (
    "One rendered frame of a job as an image, also while it renders.\n"
    "frame: the last one rendered, unless given.\n"
    f"size: its longer side at most, {PREVIEW_SIZES[0]} to "
    f"{PREVIEW_SIZES[-1]} pixels."
)
FETCH_VIDEO_DESCRIPTION = (
    "Link to the video of a job that is done, with its size in bytes, "
    "duration in seconds and when the link expires."
)
CANCEL_JOB_DESCRIPTION = (
    "Stops a job for good and returns its state. An ended job stays as it is."
)
START_WORKSTATION_DESCRIPTION = (
    "Starts a Blender on Modal for a machine with none, or finds the one it "
    "started. look, run_python and save_snapshot then use it. "
    f"{workstation_tools.dollars_an_hour_from_rest_to_every_core_busy()} an hour, "
    f"{workstation_tools.dollars_an_hour_from_rest_to_every_core_busy(gpu=True)} "
    "with gpu, until stop_workstation; ends after "
    f"{workstation_tools.idle_minutes()} idle minutes.\n"
    "scene: a .blend file on this machine to open.\n"
    "project: its folder; the scene's files there are sent too.\n"
    "gpu: a GPU draws its looks. Only when the user asked for one.\n"
    "While starting, call again."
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
A_SCENE_FILE_NEEDS_NO_OPEN_BLENDER = (
    " A snapshot of a scene file needs no Blender that is open: pass the file to "
    "save_snapshot as scene."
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


server = Server("berd")


def on_a_thread[**P, T](work: Callable[P, T]) -> Callable[P, Awaitable[T]]:
    @functools.wraps(work)
    async def tool(*arguments: P.args, **options: P.kwargs) -> T:
        return await asyncio.to_thread(work, *arguments, **options)

    return tool


with_a_way_to_a_blender = operations.naming_a_way_to_a_blender(
    NO_BLENDER_ON_THIS_MACHINE, NO_WORKSTATION_ANY_MORE
)


@server.tool(description=LOOK_DESCRIPTION, annotations=READS)
@on_a_thread
@with_a_way_to_a_blender
def look(mode: Mode) -> Image:
    return Image(data=operations.look(mode).image, format="jpeg")


@server.tool(
    description=RUN_PYTHON_DESCRIPTION, annotations=RUNS_CODE, structured_output=False
)
@on_a_thread
@with_a_way_to_a_blender
def run_python(code: str) -> dict[str, Any]:
    return operations.run_python(code)


with_a_way_to_a_snapshot = operations.naming_a_way_to_a_blender(
    NO_BLENDER_ON_THIS_MACHINE + A_SCENE_FILE_NEEDS_NO_OPEN_BLENDER,
    NO_WORKSTATION_ANY_MORE,
)


@server.tool(
    description=SAVE_SNAPSHOT_DESCRIPTION, annotations=ADDS, structured_output=False
)
@on_a_thread
@with_a_way_to_a_snapshot
def save_snapshot(
    scene: str = "", project: str | None = None, force: bool = False
) -> dict[str, Any]:
    try:
        return operations.snapshot(
            chosen_storage(),
            scene=Path(scene) if scene else None,
            project=Path(project) if project else None,
            force=force,
        )
    except PreflightError as error:
        raise operations.not_ready(error, SAVE_AS_IT_IS) from error


@server.tool(
    description=SUBMIT_RENDER_DESCRIPTION, annotations=ADDS, structured_output=False
)
@on_a_thread
def submit_render(
    snapshot_id: str,
    frames: str = "",
    resolution: str = "",
    samples: int = 0,
    gpu: bool | str = False,
) -> dict[str, Any]:
    storage = chosen_storage()
    backend = backend_for(storage, gpu=gpu)
    return operations.submit(storage, backend, snapshot_id, frames, resolution, samples)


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
def start_workstation(
    scene: str = "", project: str = "", gpu: bool = False
) -> dict[str, Any]:
    here = [Path(path).expanduser() if path else None for path in (scene, project)]
    return workstation_tools.start(*here, gpu=gpu)


@server.tool(
    description=STOP_WORKSTATION_DESCRIPTION, annotations=STOPS, structured_output=False
)
@on_a_thread
def stop_workstation() -> dict[str, Any]:
    return workstation_tools.stop()


def run() -> None:
    # FastMCP takes no version, and a server without one tells clients the version
    # of the MCP SDK.
    server._mcp_server.version = version("berd")
    server.run(transport="stdio")
