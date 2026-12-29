import asyncio
import base64
import io
import json
import os
import shlex
import sys
import time
from collections.abc import Awaitable, Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import CallToolResult, ImageContent, TextContent
from PIL import Image

from berd import operations
from berd.backends.job_process import RESULT, claim, closed_key, open_key
from berd.backends.local import (
    BLENDER_VARIABLE,
    FFMPEG_VARIABLE,
    NO_GPU_TO_GIVE_HERE,
    LocalBackend,
)
from berd.core.job import JobSpec, cancel_key, frame_key, spec_key, video_key
from berd.core.live_blender import PORT_VARIABLE, LiveBlender
from berd.core.local_storage import LocalFolderStorage
from berd.core.snapshot import (
    Manifest,
    PackedFile,
    manifest_key,
    read_manifest,
    scene_key,
)
from berd.core.storage import Storage
from berd.core.storage_setting import STORAGE_VARIABLE
from berd.operations import MAX_WAIT_SECONDS

BERD = Path(sys.executable).with_name("berd")
WAIT_SECONDS = 120
AT_ONCE_SECONDS = 0.5
LATER_SECONDS = 0.3
SOON_SECONDS = 1.5
TIMES = ("seconds_running", "seconds_left")
JOB_ID = "5c07d2e9a1b4"
SNAPSHOT_ID = "3f9a1c0b77e2"
SPEC = JobSpec(
    snapshot_id=SNAPSHOT_ID,
    blender_version="5.2.5",
    frame_start=3,
    frame_end=10,
    frame_rate=24,
)
JOB_TOOLS = ["job_status", "fetch_preview_frame", "fetch_video", "cancel_job"]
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

Settings = dict[str, str]


def in_session[T](
    port: int, settings: Settings, action: Callable[[ClientSession], Awaitable[T]]
) -> T:
    async def connect() -> T:
        server = StdioServerParameters(
            command=str(BERD),
            args=["mcp"],
            env={**settings, PORT_VARIABLE: str(port)},
        )
        async with (
            stdio_client(server) as (read, write),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            return await action(session)

    return asyncio.run(connect())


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

    return in_session(port, settings, call_each)


def call_tool(
    port: int, settings: Settings, tool: str, **arguments: Any
) -> CallToolResult:
    [result] = call_tools(port, settings, (tool, arguments))
    return result


def progress(status: dict[str, Any]) -> dict[str, Any]:
    beside = (
        *TIMES,
        "rendered_on",
        "estimated_seconds",
        "estimated_cost",
        "estimated_from",
        "gpu",
        "max_cost",
        "counted_cost",
        "counted_at",
        "counted_final",
        "waiting_for_a_worker",
        "workers",
    )
    return {name: value for name, value in status.items() if name not in beside}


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
                seen.append(json_in(await session.call_tool("job_status", waiting)))
        preview = await session.call_tool("fetch_preview_frame", {**job, "frame": 2})
        return seen, preview, json_in(await session.call_tool("fetch_video", job))

    snapshot, submitted = in_session(open_scene.port, settings, start)
    job_id = submitted["job_id"]
    job = {"job_id": job_id}
    waiting = {**job, "wait_seconds": MAX_WAIT_SECONDS}
    seen, preview, video = in_session(open_scene.port, settings, follow)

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
        "resolution": [width, height],
        "samples": None,
        "max_workers": 1,
        "max_cost": None,
        "gpu": None,
    }
    assert seen[-1] == operations.status(storage, job_id)
    assert progress(seen[-1]) == {
        "job_id": job_id,
        "state": "done",
        "frames_done": 4,
        "frames_total": 4,
        "last_error": None,
    }
    (rendered_on,) = seen[-1]["rendered_on"]
    (device,) = rendered_on["devices"]
    assert rendered_on == {
        "frame_start": 1,
        "frame_end": 4,
        "scene_device": "CPU",
        "devices": [{"type": "CPU", "name": device["name"]}],
        "note": None,
    }
    assert seen[-1]["seconds_left"] is None
    assert 0 < seen[-1]["seconds_running"] <= WAIT_SECONDS
    assert [status["seconds_running"] for status in seen] == sorted(
        status["seconds_running"] for status in seen
    )
    assert all(
        status["state"] in ("rendering", "stitching") and status["frames_done"] >= 2
        for status in seen
        if status["seconds_left"] is not None
    )
    assert [status["frames_done"] for status in seen] == sorted(
        status["frames_done"] for status in seen
    )
    assert len({status["state"] for status in seen}) == len(seen)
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

    at_once = in_session(unused_port, settings, submit)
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


def test_scene_file_becomes_a_snapshot_through_the_tool_with_no_blender_open(
    scene_file: Path, storage: Storage, settings: Settings, unused_port: int
) -> None:
    saved = json_in(
        call_tool(
            unused_port,
            {**settings, "HOME": str(scene_file.parent)},
            "save_snapshot",
            scene=f"~/{scene_file.name}",
        )
    )

    manifest = read_manifest(storage, saved["snapshot_id"])
    assert saved == json.loads(json.dumps(operations.summary(manifest)))
    assert (saved["source"], saved["engine"]) == (str(scene_file), "CYCLES")
    assert saved["findings"] == []


def test_file_that_is_no_scene_comes_back_from_the_tool_with_what_blender_said(
    storage: Storage, settings: Settings, unused_port: int, tmp_path: Path
) -> None:
    notes = tmp_path / "notes.blend"
    notes.write_text("Not a scene.")

    error = error_in(
        call_tool(unused_port, settings, "save_snapshot", scene=str(notes))
    )

    assert error == (
        "Error executing tool save_snapshot: "
        f"Blender did not open {notes}. It said: "
        f'File format is not supported in file "{notes}"'
    )
    assert list(storage.list()) == []


@pytest.mark.parametrize(
    ("setting", "message"),
    [
        (
            BLENDER_VARIABLE,
            "Blender was not found as 'MISSING'. "
            "Set BERD_BLENDER to the Blender executable. Without that "
            "setting, berd takes the Blender that `berd blender install` "
            "installs.",
        ),
        (
            FFMPEG_VARIABLE,
            "ffmpeg was not found as 'MISSING'. "
            "Install ffmpeg, or set BERD_FFMPEG to its executable.",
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


def test_submit_render_with_a_gpu_of_a_job_that_would_render_here_starts_no_job(
    storage: Storage,
    settings: Settings,
    scene_file: Path,
    blender_version: str,
    unused_port: int,
) -> None:
    store_snapshot(storage, scene_file, blender_version)
    before = keys(storage)

    error = error_in(
        call_tool(
            unused_port, settings, "submit_render", snapshot_id=SNAPSHOT_ID, gpu=True
        )
    )

    assert error == f"Error executing tool submit_render: {NO_GPU_TO_GIVE_HERE}"
    assert keys(storage) == before


def test_submit_without_a_blender_setting_takes_the_blender_that_berd_installed(
    storage: Storage,
    settings: Settings,
    scene_file: Path,
    blender_version: str,
    unused_port: int,
    installed_stand_in: tuple[Path, Path],
) -> None:
    data_home, installed = installed_stand_in
    store_snapshot(storage, scene_file, blender_version)
    no_setting = {**settings, "XDG_DATA_HOME": str(data_home)}
    del no_setting[BLENDER_VARIABLE]

    error = error_in(
        call_tool(unused_port, no_setting, "submit_render", snapshot_id=SNAPSHOT_ID)
    )

    assert error.startswith(
        f"Error executing tool submit_render: {installed} is Blender 4.2.1, "
        f"and the snapshot was saved with Blender {blender_version}."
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


def test_cancel_of_a_done_job_returns_it_as_done_and_marks_nothing(
    storage: Storage, settings: Settings, unused_port: int
) -> None:
    store_job(storage, frames=tuple(SPEC.frames))
    assert claim(storage, JOB_ID, RESULT)
    for key in (open_key(JOB_ID), video_key(JOB_ID), closed_key(JOB_ID)):
        storage.put(key, b"")
    before = keys(storage)

    cancelled = json_in(call_tool(unused_port, settings, "cancel_job", job_id=JOB_ID))

    assert progress(cancelled) == {
        "job_id": JOB_ID,
        "state": "done",
        "frames_done": 8,
        "frames_total": 8,
        "last_error": None,
    }
    assert keys(storage) == before


def test_video_of_a_cancelled_job_is_refused_also_when_a_video_is_in_storage(
    storage: Storage, settings: Settings, unused_port: int
) -> None:
    store_job(storage, frames=tuple(SPEC.frames))
    storage.put(video_key(JOB_ID), b"video")
    storage.put(cancel_key(JOB_ID), b"")

    video, status = call_tools(
        unused_port,
        settings,
        ("fetch_video", {"job_id": JOB_ID}),
        ("job_status", {"job_id": JOB_ID}),
    )

    assert error_in(video) == (
        "Error executing tool fetch_video: "
        f"Job {JOB_ID} has no video: it was cancelled after 8 of 8 frames."
    )
    assert json_in(status)["state"] == "cancelled"


def test_status_that_waits_is_ended_by_another_state_and_not_by_a_frame(
    storage: Storage, settings: Settings, unused_port: int
) -> None:
    store_job(storage, frames=(3, 4))
    job = {"job_id": JOB_ID}
    waiting = {**job, "wait_seconds": MAX_WAIT_SECONDS}

    async def wait_and_ask(
        session: ClientSession,
    ) -> tuple[dict[str, Any], float, bool, dict[str, Any], float]:
        asked = time.monotonic()
        changing = asyncio.create_task(session.call_tool("job_status", waiting))
        at_once = json_in(await session.call_tool("job_status", job))
        answered = time.monotonic()
        storage.put(frame_key(JOB_ID, 5), frame_image())
        await asyncio.sleep(SOON_SECONDS)
        still_waiting = not changing.done()
        storage.put(cancel_key(JOB_ID), b"")
        cancelled = time.monotonic()
        async with asyncio.timeout(WAIT_SECONDS):
            changed = json_in(await changing)
        return (
            at_once,
            answered - asked,
            still_waiting,
            changed,
            time.monotonic() - cancelled,
        )

    at_once, seconds_at_once, still_waiting, changed, seconds_after_the_cancel = (
        in_session(unused_port, settings, wait_and_ask)
    )

    assert (at_once["state"], at_once["frames_done"]) == ("rendering", 2)
    assert seconds_at_once < AT_ONCE_SECONDS
    assert still_waiting
    assert progress(changed) == {
        **progress(at_once),
        "state": "cancelled",
        "frames_done": 3,
    }
    assert seconds_after_the_cancel < SOON_SECONDS


def test_status_of_a_job_that_has_ended_is_not_waited_for_and_a_long_wait_is_refused(
    storage: Storage, settings: Settings, unused_port: int
) -> None:
    store_job(storage, frames=(3, 4))
    storage.put(cancel_key(JOB_ID), b"")

    async def ask(
        session: ClientSession,
    ) -> tuple[CallToolResult, CallToolResult, float]:
        asked = time.monotonic()
        ended = await session.call_tool(
            "job_status", {"job_id": JOB_ID, "wait_seconds": MAX_WAIT_SECONDS}
        )
        too_long = await session.call_tool(
            "job_status", {"job_id": JOB_ID, "wait_seconds": MAX_WAIT_SECONDS + 1}
        )
        return ended, too_long, time.monotonic() - asked

    ended, too_long, seconds = in_session(unused_port, settings, ask)

    assert json_in(ended) == operations.status(storage, JOB_ID)
    assert json_in(ended)["state"] == "cancelled"
    assert error_in(too_long) == (
        "Error executing tool job_status: "
        "A wait is 0 to 30 seconds, not 31. To wait longer, call again."
    )
    assert seconds < SOON_SECONDS


def test_video_comes_back_as_a_link_that_lasts_an_hour_or_as_long_as_asked(
    storage: Storage, storage_root: Path, settings: Settings, unused_port: int
) -> None:
    store_job(storage)
    storage.put(video_key(JOB_ID), b"the video")

    for_an_hour, for_five_minutes, for_no_time = call_tools(
        unused_port,
        settings,
        ("fetch_video", {"job_id": JOB_ID}),
        ("fetch_video", {"job_id": JOB_ID, "expires_in_minutes": 5}),
        ("fetch_video", {"job_id": JOB_ID, "expires_in_minutes": 0}),
    )

    videos = [json_in(for_an_hour), json_in(for_five_minutes)]
    now = datetime.now(UTC)
    an_hour, five_minutes = (
        datetime.fromisoformat(video.pop("expires_at")) - now for video in videos
    )
    assert (
        videos[0]
        == videos[1]
        == {
            "job_id": JOB_ID,
            "link": (storage_root / video_key(JOB_ID)).as_uri(),
            "size": 9,
            "duration": 0.333,
        }
    )
    assert timedelta(minutes=59) < an_hour <= timedelta(hours=1)
    assert timedelta(minutes=4) < five_minutes <= timedelta(minutes=5)
    assert error_in(for_no_time) == (
        "Error executing tool fetch_video: "
        "A link needs a positive lifetime, not 0:00:00"
    )
