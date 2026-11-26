import asyncio
import base64
import io
import json
import os
import shlex
import socket
import sys
import threading
import time
from collections.abc import Awaitable, Callable, Iterator
from contextlib import AbstractContextManager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import CallToolResult, ImageContent, TextContent
from PIL import Image

from blendercloud import mcp_server, operations
from blendercloud.backends.local import LocalBackend, closed_key, open_key
from blendercloud.core.job import JobSpec, cancel_key, frame_key, spec_key, video_key
from blendercloud.core.live_blender import PORT_VARIABLE, LiveBlender
from blendercloud.core.local_storage import LocalFolderStorage
from blendercloud.core.snapshot import (
    Manifest,
    PackedFile,
    manifest_key,
    read_manifest,
    scene_key,
)
from blendercloud.core.storage import Storage
from blendercloud.operations import (
    BLENDER_VARIABLE,
    FFMPEG_VARIABLE,
    STORAGE_VARIABLE,
    OperationError,
)

BCLOUD = Path(sys.executable).with_name("bcloud")
MAX_DEFINITION_CHARACTERS = 800
MAX_CHARACTERS_OF_ALL_DEFINITIONS = 4000
PING_SECONDS = 5
WAIT_SECONDS = 120
JOB_ID = "5c07d2e9a1b4"
SNAPSHOT_ID = "3f9a1c0b77e2"
SPEC = JobSpec(
    snapshot_id=SNAPSHOT_ID,
    blender_version="5.2.5",
    frame_start=3,
    frame_end=10,
    frame_rate=24,
)
REQUIRED_ARGUMENTS = {
    "look": ["mode"],
    "save_snapshot": [],
    "submit_render": ["snapshot_id"],
    "job_status": ["job_id"],
    "fetch_preview_frame": ["job_id"],
    "fetch_video": ["job_id"],
    "cancel_job": ["job_id"],
}
READ_ONLY_TOOLS = {"look", "job_status", "fetch_preview_frame", "fetch_video"}
JOB_TOOLS = ["job_status", "fetch_preview_frame", "fetch_video", "cancel_job"]
OPERATIONS = ["snapshot", "submit", "status", "fetch_preview", "fetch_video", "cancel"]
OPEN = """
import bpy

bpy.ops.wm.open_mainfile(filepath={path!r}, load_ui=False)
"""
END_AT_FRAME_4 = """
import bpy

bpy.context.scene.frame_end = 4
"""
ADD_CLOTH = """
import bpy

bpy.data.objects["Cube"].modifiers.new("Cloth", "CLOTH")
"""
USE_IMAGE = """
import bpy

bpy.data.images.load({path!r}).use_fake_user = True
"""
BLENDER_THAT_RECORDS_ITS_RENDERS = """#!/bin/sh
[ "$1" = --version ] || echo $$ >> {record}
exec {blender} "$@"
"""
REFUSE_TO_LISTEN = """
import socket

from blendercloud.cli import main


def refuse(*arguments):
    raise AssertionError("The server tried to listen on a socket.")


socket.socket.listen = refuse
main(["mcp"])
"""

Settings = dict[str, str]
DescribeImage = Callable[[bytes], dict[str, Any]]
AddonAnswering = Callable[
    [bytes | None], AbstractContextManager[tuple[int, list[bytes]]]
]
Service = Callable[[Callable[[socket.socket], None]], AbstractContextManager[int]]


def in_session[T](
    port: int,
    action: Callable[[ClientSession], Awaitable[T]],
    command: tuple[str, ...] = (str(BCLOUD), "mcp"),
    settings: Settings | None = None,
) -> T:
    async def connect() -> T:
        server = StdioServerParameters(
            command=command[0],
            args=list(command[1:]),
            env={PORT_VARIABLE: str(port), **(settings or {})},
        )
        async with (
            stdio_client(server) as (read, write),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            return await action(session)

    return asyncio.run(connect())


def call_look(port: int, mode: str, **options: Any) -> CallToolResult:
    return in_session(
        port, lambda session: session.call_tool("look", {"mode": mode}), **options
    )


def image_in(result: CallToolResult) -> bytes:
    assert result.isError is False, result.content
    [content] = result.content
    assert isinstance(content, ImageContent)
    assert content.mimeType == "image/jpeg"
    return base64.b64decode(content.data, validate=True)


def error_in(result: CallToolResult) -> str:
    assert result.isError is True
    [content] = result.content
    assert isinstance(content, TextContent)
    return content.text


def json_in(result: CallToolResult) -> dict[str, Any]:
    assert result.isError is False, result.content
    [content] = result.content
    assert isinstance(content, TextContent)
    assert result.structuredContent is None
    return json.loads(content.text)


def preview_in(result: CallToolResult) -> tuple[dict[str, Any], bytes]:
    assert result.isError is False, result.content
    facts, image = result.content
    assert isinstance(facts, TextContent)
    assert isinstance(image, ImageContent)
    assert image.mimeType == "image/jpeg"
    return json.loads(facts.text), base64.b64decode(image.data, validate=True)


def call_tools(
    port: int, settings: Settings, *calls: tuple[str, dict[str, Any]]
) -> list[CallToolResult]:
    async def call_each(session: ClientSession) -> list[CallToolResult]:
        return [await session.call_tool(tool, arguments) for tool, arguments in calls]

    return in_session(port, call_each, settings=settings)


def call_tool(
    port: int, settings: Settings, tool: str, **arguments: Any
) -> CallToolResult:
    [result] = call_tools(port, settings, (tool, arguments))
    return result


def frame_image(size: tuple[int, int] = (16, 16)) -> bytes:
    data = io.BytesIO()
    Image.new("RGB", size, (128, 128, 128)).save(data, format="PNG")
    return data.getvalue()


def size_of(jpeg: bytes) -> tuple[int, int]:
    with Image.open(io.BytesIO(jpeg)) as image:
        assert image.format == "JPEG"
        return image.size


def wait_until(condition: Callable[[], bool], what: str) -> None:
    deadline = time.monotonic() + WAIT_SECONDS
    while not condition():
        if time.monotonic() > deadline:
            pytest.fail(f"Gave up waiting until {what}")
        time.sleep(0.02)


def is_running(process_id: int) -> bool:
    try:
        os.kill(process_id, 0)
    except ProcessLookupError:
        return False
    return True


def keys(storage: Storage) -> set[str]:
    return {stored.key for stored in storage.list("jobs/")}


def store_snapshot(
    storage: Storage,
    scene: Path,
    blender_version: str,
    frame_end: int = 2,
    frame_step: int = 1,
) -> None:
    manifest = Manifest(
        snapshot_id=SNAPSHOT_ID,
        created_at="2026-11-25T23:10:00+00:00",
        blender_version=blender_version,
        source=None,
        scene="Scene",
        engine="CYCLES",
        frame_start=1,
        frame_end=frame_end,
        frame_step=frame_step,
        frame_rate=24,
        resolution=(96, 54),
        size=scene.stat().st_size,
        sha256="ab" * 32,
        files=(
            PackedFile(path="scene.blend", size=scene.stat().st_size, sha256="cd" * 32),
        ),
        findings=(),
    )
    storage.put_file(scene_key(SNAPSHOT_ID), scene)
    storage.put(manifest_key(SNAPSHOT_ID), manifest.to_json().encode())


def store_job(storage: Storage, frames: tuple[int, ...] = ()) -> None:
    storage.put(spec_key(JOB_ID), SPEC.to_json().encode())
    for frame in frames:
        storage.put(frame_key(JOB_ID, frame), frame_image())


@pytest.fixture
def storage_root(tmp_path: Path) -> Path:
    return tmp_path / "storage"


@pytest.fixture
def storage(storage_root: Path) -> Iterator[Storage]:
    storage = LocalFolderStorage(storage_root)
    yield storage
    for job_id in {key.split("/")[1] for key in keys(storage)}:
        if open_key(job_id) in keys(storage):
            LocalBackend(storage).cancel(job_id)
            wait_until(
                lambda job_id=job_id: closed_key(job_id) in keys(storage),
                "the job has ended",
            )


@pytest.fixture
def settings(storage_root: Path, blender: Path, ffmpeg: Path) -> Settings:
    return {
        STORAGE_VARIABLE: str(storage_root),
        BLENDER_VARIABLE: str(blender),
        FFMPEG_VARIABLE: str(ffmpeg),
    }


@pytest.fixture
def open_scene(scratch_blender: LiveBlender, scene_file: Path) -> LiveBlender:
    scratch_blender.run(OPEN.format(path=str(scene_file)))
    return scratch_blender


def test_look_is_listed_as_a_read_only_tool_with_two_modes(unused_port: int) -> None:
    listing = in_session(unused_port, lambda session: session.list_tools())

    look = {tool.name: tool for tool in listing.tools}["look"]
    assert look.annotations.readOnlyHint is True
    assert look.inputSchema["required"] == ["mode"]
    assert look.inputSchema["properties"]["mode"]["enum"] == ["viewport", "render"]
    definition = json.dumps(look.model_dump(exclude_none=True))
    assert len(definition) < MAX_DEFINITION_CHARACTERS


@pytest.mark.parametrize("fixture", ["live_blender", "community_blender"])
def test_look_returns_a_render_of_the_scene_as_an_image(
    request: pytest.FixtureRequest, describe_image: DescribeImage, fixture: str
) -> None:
    blender: LiveBlender = request.getfixturevalue(fixture)

    image = image_in(call_look(blender.port, "render"))

    description = describe_image(image)
    assert description["format"] == "JPEG"
    assert description["size"] == [960, 540]
    assert description["brightness"] > 0.1


def test_look_returns_the_viewport_as_an_image(
    windowed_blender: LiveBlender, describe_image: DescribeImage
) -> None:
    image = image_in(call_look(windowed_blender.port, "viewport"))

    description = describe_image(image)
    assert description["format"] == "JPEG"
    assert max(description["size"]) <= 1024
    assert description["brightness"] > 0.1


def test_look_says_when_no_blender_is_listening(unused_port: int) -> None:
    error = error_in(call_look(unused_port, "render"))

    assert f"No Blender is listening on 127.0.0.1:{unused_port}" in error


def test_look_says_when_what_listens_is_not_an_addon(service: Service) -> None:
    def hang_up(connection: socket.socket) -> None:
        pass

    with service(hang_up) as port:
        error = error_in(call_look(port, "render"))

    assert f"What listens on 127.0.0.1:{port} did not answer like" in error


def test_look_passes_on_the_error_blender_reports(live_blender: LiveBlender) -> None:
    error = error_in(call_look(live_blender.port, "viewport"))

    assert "This Blender runs without a window" in error


def test_look_rejects_a_mode_it_does_not_have(unused_port: int) -> None:
    error = error_in(call_look(unused_port, "final"))

    assert "'viewport' or 'render'" in error


def test_server_does_its_work_without_listening_on_a_socket(
    live_blender: LiveBlender,
) -> None:
    command = (sys.executable, "-c", REFUSE_TO_LISTEN)

    assert image_in(call_look(live_blender.port, "render", command=command))


def test_server_answers_a_ping_while_blender_is_busy(
    addon_answering: AddonAnswering,
) -> None:
    async def ping_during_a_look(session: ClientSession) -> bool:
        looking = asyncio.create_task(session.call_tool("look", {"mode": "render"}))
        while not requests:
            await asyncio.sleep(0.01)
        async with asyncio.timeout(PING_SECONDS):
            await session.send_ping()
        still_looking = not looking.done()
        looking.cancel()
        return still_looking

    with addon_answering(None) as (port, requests):
        assert in_session(port, ping_during_a_look)


def test_render_tools_are_listed_after_look_with_definitions_that_stay_small(
    unused_port: int,
) -> None:
    listing = in_session(unused_port, lambda session: session.list_tools())

    required = {
        tool.name: tool.inputSchema.get("required", []) for tool in listing.tools
    }
    definitions = [
        json.dumps(tool.model_dump(exclude_none=True)) for tool in listing.tools
    ]
    assert list(required.items()) == list(REQUIRED_ARGUMENTS.items())
    assert sum(map(len, definitions)) < MAX_CHARACTERS_OF_ALL_DEFINITIONS
    assert all(tool.outputSchema is None for tool in listing.tools)


def test_only_tools_that_change_nothing_are_marked_read_only(unused_port: int) -> None:
    listing = in_session(unused_port, lambda session: session.list_tools())

    hints = {tool.name: tool.annotations for tool in listing.tools}
    assert {
        name for name, hint in hints.items() if hint.readOnlyHint
    } == READ_ONLY_TOOLS
    assert {
        name: hint.destructiveHint
        for name, hint in hints.items()
        if name not in READ_ONLY_TOOLS
    } == {"save_snapshot": False, "submit_render": False, "cancel_job": True}
    assert {hint.openWorldHint for hint in hints.values()} == {False}


def test_open_scene_goes_from_snapshot_to_a_video_link_through_the_tools(
    open_scene: LiveBlender,
    scene_size: tuple[int, int],
    storage: Storage,
    storage_root: Path,
    settings: Settings,
    probe_video: Callable[[Path], dict[str, Any]],
) -> None:
    open_scene.run(END_AT_FRAME_4)

    async def start(session: ClientSession) -> tuple[dict[str, Any], dict[str, Any]]:
        snapshot = json_in(await session.call_tool("save_snapshot", {}))
        submitted = await session.call_tool(
            "submit_render", {"snapshot_id": snapshot["snapshot_id"]}
        )
        return snapshot, json_in(submitted)

    async def follow(
        session: ClientSession,
    ) -> tuple[list[dict[str, Any]], CallToolResult, dict[str, Any]]:
        seen = [json_in(await session.call_tool("job_status", job))]
        async with asyncio.timeout(WAIT_SECONDS):
            while seen[-1]["state"] in ("rendering", "stitching"):
                await asyncio.sleep(0.05)
                seen.append(json_in(await session.call_tool("job_status", job)))
        preview = await session.call_tool("fetch_preview_frame", {**job, "frame": 2})
        return seen, preview, json_in(await session.call_tool("fetch_video", job))

    snapshot, submitted = in_session(open_scene.port, start, settings=settings)
    job_id = submitted["job_id"]
    job = {"job_id": job_id}
    seen, preview, video = in_session(open_scene.port, follow, settings=settings)

    width, height = scene_size
    manifest = read_manifest(storage, snapshot["snapshot_id"])
    assert snapshot == json.loads(json.dumps(operations.summary(manifest)))
    assert (snapshot["frame_start"], snapshot["frame_end"]) == (1, 4)
    assert snapshot["resolution"] == [width, height]
    assert snapshot["findings"] == []
    assert submitted == {
        "job_id": job_id,
        "snapshot_id": snapshot["snapshot_id"],
        "frame_start": 1,
        "frame_end": 4,
        "frame_rate": 24,
    }
    assert seen[-1] == operations.status(storage, job_id)
    assert seen[-1] == {
        "job_id": job_id,
        "state": "done",
        "frames_done": 4,
        "frames_total": 4,
        "last_error": None,
    }
    assert [status["frames_done"] for status in seen] == sorted(
        status["frames_done"] for status in seen
    )
    facts, image = preview_in(preview)
    assert facts == {"job_id": job_id, "frame": 2, "width": width, "height": height}
    assert image == operations.fetch_preview(storage, job_id, 2).image
    assert size_of(image) == (width, height)
    played = Path(unquote(urlparse(video["link"]).path))
    assert video["link"].startswith("file://")
    assert played == storage_root / video_key(job_id)
    assert (video["size"], video["duration"]) == (played.stat().st_size, 0.167)
    film = probe_video(played)
    assert (film["codec_name"], film["nb_read_frames"]) == ("h264", "4")


def test_render_goes_on_without_the_server_that_started_it_until_it_is_cancelled(
    storage: Storage,
    settings: Settings,
    scene_file: Path,
    blender: Path,
    blender_version: str,
    unused_port: int,
    tmp_path: Path,
) -> None:
    renders = tmp_path / "renders"
    recording_blender = tmp_path / "blender"
    recording_blender.write_text(
        BLENDER_THAT_RECORDS_ITS_RENDERS.format(
            record=shlex.quote(str(renders)), blender=shlex.quote(str(blender))
        )
    )
    recording_blender.chmod(0o755)
    settings = {**settings, BLENDER_VARIABLE: str(recording_blender)}
    store_snapshot(storage, scene_file, blender_version, frame_end=250)

    async def submit(session: ClientSession) -> dict[str, Any]:
        submitted = await session.call_tool(
            "submit_render", {"snapshot_id": SNAPSHOT_ID}
        )
        job = {"job_id": json_in(submitted)["job_id"]}
        return json_in(await session.call_tool("job_status", job))

    at_once = in_session(unused_port, submit, settings=settings)
    job_id = at_once["job_id"]
    wait_until(
        lambda: (
            operations.status(storage, job_id)["frames_done"] > at_once["frames_done"]
        ),
        "the render has gone on",
    )
    cancelled = json_in(call_tool(unused_port, settings, "cancel_job", job_id=job_id))
    wait_until(lambda: closed_key(job_id) in keys(storage), "the job has ended")
    ended = operations.status(storage, job_id)

    assert (at_once["state"], at_once["frames_total"]) == ("rendering", 250)
    assert cancelled["state"] == "cancelled"
    assert cancel_key(job_id) in keys(storage)
    assert ended["state"] == "cancelled"
    assert 0 < ended["frames_done"] < 250
    assert not any(is_running(int(render)) for render in renders.read_text().split())


def test_scene_that_is_not_ready_comes_back_as_one_finding_per_line_unless_forced(
    open_scene: LiveBlender, storage: Storage, settings: Settings
) -> None:
    open_scene.run(ADD_CLOTH)

    refused = error_in(call_tool(open_scene.port, settings, "save_snapshot"))
    stored_when_refused = list(storage.list())
    forced = json_in(call_tool(open_scene.port, settings, "save_snapshot", force=True))

    assert refused == (
        "Error executing tool save_snapshot: "
        "The scene is not ready to render on a worker.\n"
        "error: Simulations need a bake that is stored in the scene file: "
        "Cube: Cloth is not baked.\n"
        "Fix the scene and save a snapshot again. "
        "Set force to true only if the user wants the scene rendered as it is."
    )
    assert stored_when_refused == []
    assert [finding["check"] for finding in forced["findings"]] == ["simulation"]
    assert read_manifest(storage, forced["snapshot_id"]).findings[0].severity == "error"


def test_files_from_outside_the_project_folder_are_named_when_it_is_given_from_home(
    open_scene: LiveBlender, scene_file: Path, settings: Settings, tmp_path: Path
) -> None:
    download = tmp_path / "downloads" / "sky.png"
    download.parent.mkdir()
    download.write_bytes(frame_image())
    open_scene.run(USE_IMAGE.format(path=str(download)))

    without_project, with_project = call_tools(
        open_scene.port,
        {**settings, "HOME": str(scene_file.parent.parent)},
        ("save_snapshot", {}),
        ("save_snapshot", {"project": f"~/{scene_file.parent.name}"}),
    )

    assert json_in(without_project)["findings"] == []
    assert json_in(with_project)["findings"] == [
        {
            "severity": "warning",
            "check": "outside_project",
            "message": (
                "The snapshot holds files from outside the project folder "
                f"{scene_file.parent}: {download}."
            ),
        }
    ]
    assert "files" not in json_in(with_project)


def test_snapshot_says_when_no_blender_is_listening(
    storage: Storage, settings: Settings, unused_port: int
) -> None:
    error = error_in(call_tool(unused_port, settings, "save_snapshot"))

    assert error.startswith(
        "Error executing tool save_snapshot: "
        f"No Blender is listening on 127.0.0.1:{unused_port}."
    )
    assert list(storage.list()) == []


@pytest.mark.parametrize(
    ("setting", "message"),
    [
        (
            BLENDER_VARIABLE,
            "Blender was not found as 'MISSING'. "
            "Set BLENDERCLOUD_BLENDER to the Blender executable.",
        ),
        (
            FFMPEG_VARIABLE,
            "ffmpeg was not found as 'MISSING'. "
            "Install ffmpeg, or set BLENDERCLOUD_FFMPEG to its executable.",
        ),
    ],
    ids=["no-blender", "no-ffmpeg"],
)
def test_submit_without_blender_or_ffmpeg_names_the_setting_and_starts_no_job(
    storage: Storage,
    settings: Settings,
    scene_file: Path,
    blender_version: str,
    unused_port: int,
    tmp_path: Path,
    setting: str,
    message: str,
) -> None:
    missing = str(tmp_path / "missing")
    store_snapshot(storage, scene_file, blender_version)

    error = error_in(
        call_tool(
            unused_port,
            {**settings, setting: missing},
            "submit_render",
            snapshot_id=SNAPSHOT_ID,
        )
    )

    assert error == "Error executing tool submit_render: " + message.replace(
        "MISSING", missing
    )
    assert keys(storage) == set()


def test_submit_of_a_scene_that_skips_frames_is_refused_with_what_to_change(
    storage: Storage,
    settings: Settings,
    scene_file: Path,
    blender_version: str,
    unused_port: int,
) -> None:
    store_snapshot(storage, scene_file, blender_version, frame_step=2)

    error = error_in(
        call_tool(unused_port, settings, "submit_render", snapshot_id=SNAPSHOT_ID)
    )

    assert error == (
        "Error executing tool submit_render: "
        f"Snapshot {SNAPSHOT_ID} has a frame step of 2, "
        "and a job renders every frame of its range. "
        "Set the frame step of the scene to 1 and save a new snapshot."
    )
    assert keys(storage) == set()


def test_tool_given_an_id_that_is_not_in_storage_says_so(
    storage: Storage, settings: Settings, unused_port: int
) -> None:
    results = call_tools(
        unused_port,
        settings,
        ("submit_render", {"snapshot_id": SNAPSHOT_ID}),
        *((tool, {"job_id": JOB_ID}) for tool in JOB_TOOLS),
    )

    assert [error_in(result) for result in results] == [
        "Error executing tool submit_render: "
        f"There is no snapshot {SNAPSHOT_ID}. Save a snapshot of the scene first.",
        *(
            f"Error executing tool {tool}: There is no job {JOB_ID}."
            for tool in JOB_TOOLS
        ),
    ]
    assert list(storage.list()) == []


def test_preview_frame_is_an_image_next_to_the_frame_it_shows(
    storage: Storage, settings: Settings, unused_port: int
) -> None:
    store_job(storage, frames=(3, 4))
    storage.put(frame_key(JOB_ID, 7), frame_image((2048, 1024)))

    newest, named, small = map(
        preview_in,
        call_tools(
            unused_port,
            settings,
            ("fetch_preview_frame", {"job_id": JOB_ID}),
            ("fetch_preview_frame", {"job_id": JOB_ID, "frame": 3}),
            ("fetch_preview_frame", {"job_id": JOB_ID, "frame": 7, "size": 512}),
        ),
    )

    assert newest[0] == {"job_id": JOB_ID, "frame": 7, "width": 1024, "height": 512}
    assert named[0] == {"job_id": JOB_ID, "frame": 3, "width": 16, "height": 16}
    assert small[0] == {"job_id": JOB_ID, "frame": 7, "width": 512, "height": 256}
    assert [size_of(image) for _, image in (newest, named, small)] == [
        (1024, 512),
        (16, 16),
        (512, 256),
    ]
    assert newest[1] == operations.fetch_preview(storage, JOB_ID).image


def test_preview_or_video_that_cannot_be_given_says_how_far_the_job_is(
    storage: Storage, settings: Settings, unused_port: int
) -> None:
    store_job(storage, frames=(3, 4))

    results = call_tools(
        unused_port,
        settings,
        ("fetch_preview_frame", {"job_id": JOB_ID, "frame": 5}),
        ("fetch_preview_frame", {"job_id": JOB_ID, "size": 100}),
        ("fetch_video", {"job_id": JOB_ID}),
    )

    assert [error_in(result) for result in results] == [
        "Error executing tool fetch_preview_frame: "
        f"Frame 5 of job {JOB_ID} is not rendered yet: 2 of 8 frames are done.",
        "Error executing tool fetch_preview_frame: "
        "A preview is 512 to 1024 pixels on its longer side, not 100.",
        "Error executing tool fetch_video: "
        f"Job {JOB_ID} has no video: it is rendering, 2 of 8 frames are done.",
    ]


def test_video_comes_back_as_a_link_with_its_size_and_duration(
    storage: Storage, storage_root: Path, settings: Settings, unused_port: int
) -> None:
    store_job(storage)
    storage.put(video_key(JOB_ID), b"the video")

    video = json_in(call_tool(unused_port, settings, "fetch_video", job_id=JOB_ID))

    lifetime = datetime.fromisoformat(video.pop("expires_at")) - datetime.now(UTC)
    assert video == {
        "job_id": JOB_ID,
        "link": (storage_root / video_key(JOB_ID)).as_uri(),
        "size": 9,
        "duration": 0.333,
    }
    assert timedelta(minutes=59) < lifetime <= timedelta(hours=1)


def test_every_tool_does_its_work_on_a_thread_and_leaves_the_event_loop_free(
    storage_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worked_on: dict[str, threading.Thread] = {}

    def recording(name: str) -> Callable[..., None]:
        def work(*arguments: object, **options: object) -> None:
            worked_on[name] = threading.current_thread()
            raise OperationError("recorded")

        return work

    async def call_every_tool() -> threading.Thread:
        for tool, required in REQUIRED_ARGUMENTS.items():
            arguments = dict.fromkeys(required, "render")
            with pytest.raises(ToolError, match="recorded"):
                await mcp_server.server.call_tool(tool, arguments)
        return threading.current_thread()

    monkeypatch.setenv(STORAGE_VARIABLE, str(storage_root))
    monkeypatch.setattr(mcp_server, "look_at_blender", recording("look"))
    for name in OPERATIONS:
        monkeypatch.setattr(operations, name, recording(name))

    event_loop = asyncio.run(call_every_tool())

    assert sorted(worked_on) == sorted(["look", *OPERATIONS])
    assert event_loop not in worked_on.values()
