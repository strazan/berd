import asyncio
import base64
import json
import socket
import sys
import threading
from collections.abc import Awaitable, Callable
from contextlib import AbstractContextManager
from dataclasses import fields
from importlib.metadata import version
from pathlib import Path
from typing import Any

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import CallToolResult, ImageContent, Implementation, TextContent

from berd import mcp_server, operations, workstation_tools
from berd.core.job import JobStatus
from berd.core.live_blender import PORT_VARIABLE, LiveBlender
from berd.core.modal_storage import ModalVolumeStorage
from berd.core.storage_setting import STORAGE_VARIABLE
from berd.operations import OperationError

BERD = Path(sys.executable).with_name("berd")
MAX_DEFINITION_CHARACTERS = 800
MAX_CHARACTERS_OF_ALL_DEFINITIONS = 5700
PING_SECONDS = 5
REQUIRED_ARGUMENTS = {
    "look": ["mode"],
    "run_python": ["code"],
    "save_snapshot": [],
    "submit_render": ["snapshot_id"],
    "job_status": ["job_id"],
    "fetch_preview_frame": ["job_id"],
    "fetch_video": ["job_id"],
    "cancel_job": ["job_id"],
    "start_workstation": [],
    "stop_workstation": [],
}
READ_ONLY_TOOLS = {"look", "job_status", "fetch_preview_frame", "fetch_video"}
OPERATIONS = ["snapshot", "submit", "status", "fetch_preview", "fetch_video", "cancel"]
WORKSTATION_TOOLS = ["start", "stop"]
ADD_AN_OBJECT = """
import bpy

bpy.data.objects.new("made by run_python", None)
result = {"objects": sorted(found.name for found in bpy.data.objects)}
"""
REMOVE_THE_OBJECT = """
import bpy

bpy.data.objects.remove(bpy.data.objects["made by run_python"])
result = {"objects": sorted(found.name for found in bpy.data.objects)}
"""
REFUSE_TO_LISTEN = """
import socket

from berd.cli import main


def refuse(*arguments):
    raise AssertionError("The server tried to listen on a socket.")


socket.socket.listen = refuse
main(["mcp"])
"""

DescribeImage = Callable[[bytes], dict[str, Any]]
AddonAnswering = Callable[
    [bytes | None], AbstractContextManager[tuple[int, list[bytes]]]
]
Service = Callable[[Callable[[socket.socket], None]], AbstractContextManager[int]]


def in_session[T](
    port: int,
    action: Callable[[ClientSession], Awaitable[T]],
    command: tuple[str, ...] = (str(BERD), "mcp"),
) -> T:
    async def connect() -> T:
        server = StdioServerParameters(
            command=command[0],
            args=list(command[1:]),
            env={PORT_VARIABLE: str(port)},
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


def call_run_python(port: int, code: str) -> CallToolResult:
    return in_session(
        port, lambda session: session.call_tool("run_python", {"code": code})
    )


def result_in(result: CallToolResult) -> dict[str, Any]:
    assert result.isError is False, result.content
    [content] = result.content
    assert isinstance(content, TextContent)
    answer = json.loads(content.text)
    assert list(answer) == ["result"]
    return answer["result"]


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


def server_info() -> Implementation:
    async def connect() -> Implementation:
        server = StdioServerParameters(command=str(BERD), args=["mcp"])
        async with (
            stdio_client(server) as (read, write),
            ClientSession(read, write) as session,
        ):
            return (await session.initialize()).serverInfo

    return asyncio.run(connect())


def test_server_tells_the_version_of_berd_not_of_the_mcp_sdk() -> None:
    told = server_info()

    assert (told.name, told.version) == ("berd", version("berd"))
    assert told.version != version("mcp")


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
    request: pytest.FixtureRequest,
    describe_image: DescribeImage,
    preview_size: list[int],
    fixture: str,
) -> None:
    blender: LiveBlender = request.getfixturevalue(fixture)

    image = image_in(call_look(blender.port, "render"))

    description = describe_image(image)
    assert description["format"] == "JPEG"
    assert description["size"] == preview_size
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


@pytest.mark.parametrize("fixture", ["live_blender", "community_blender"])
def test_run_python_changes_the_scene_and_returns_what_the_code_put_in_result(
    request: pytest.FixtureRequest, fixture: str
) -> None:
    blender: LiveBlender = request.getfixturevalue(fixture)

    added = result_in(call_run_python(blender.port, ADD_AN_OBJECT))
    removed = result_in(call_run_python(blender.port, REMOVE_THE_OBJECT))

    assert "made by run_python" in added["objects"]
    assert "made by run_python" not in removed["objects"]
    assert len(removed["objects"]) == len(added["objects"]) - 1


def test_run_python_returns_an_empty_result_for_code_that_tells_nothing(
    live_blender: LiveBlender,
) -> None:
    assert result_in(call_run_python(live_blender.port, "import bpy")) == {}


def test_run_python_passes_on_the_error_of_the_code_with_its_traceback(
    live_blender: LiveBlender,
) -> None:
    error = error_in(call_run_python(live_blender.port, "x = 1\nx / 0"))

    assert "Traceback (most recent call last)" in error
    assert "line 2" in error
    assert error.endswith("ZeroDivisionError: division by zero")


def test_run_python_says_when_no_blender_is_listening(unused_port: int) -> None:
    error = error_in(call_run_python(unused_port, "result = {}"))

    assert f"No Blender is listening on 127.0.0.1:{unused_port}" in error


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


def test_schemas_of_the_tools_carry_no_made_up_titles(unused_port: int) -> None:
    listing = in_session(unused_port, lambda session: session.list_tools())

    schemas = json.dumps([tool.inputSchema for tool in listing.tools])
    assert '"title"' not in schemas
    assert '"properties"' in schemas


def test_an_argument_named_title_stays_in_a_schema_without_titles() -> None:
    schema = {
        "title": "renameArguments",
        "properties": {
            "title": {"title": "Title", "type": "string"},
            "tags": {"items": {"title": "Tag", "type": "string"}, "type": "array"},
        },
        "required": ["title"],
    }

    assert mcp_server.without_titles(schema) == {
        "properties": {
            "title": {"type": "string"},
            "tags": {"items": {"type": "string"}, "type": "array"},
        },
        "required": ["title"],
    }


def test_submit_render_gives_a_job_no_gpu_unless_it_is_asked_to(
    unused_port: int,
) -> None:
    listing = in_session(unused_port, lambda session: session.list_tools())

    submit_render = {tool.name: tool for tool in listing.tools}["submit_render"]
    assert submit_render.inputSchema["properties"]["gpu"] == {
        "default": False,
        "anyOf": [{"type": "boolean"}, {"type": "string"}],
    }
    assert submit_render.inputSchema["required"] == ["snapshot_id"]
    assert (
        "gpu: on Modal, workers with a GPU: true, or cards in order, as "
        "RTX-PRO-6000,L40S,A10."
    ) in submit_render.description


def test_submit_render_takes_the_frames_of_a_job_and_renders_all_unless_it_is_given_some(
    unused_port: int,
) -> None:
    listing = in_session(unused_port, lambda session: session.list_tools())

    submit_render = {tool.name: tool for tool in listing.tools}["submit_render"]
    assert submit_render.inputSchema["properties"]["frames"] == {
        "default": "",
        "type": "string",
    }
    assert "frames: one, or a range as 1-24. Default: all." in submit_render.description


@pytest.mark.parametrize(
    ("asked", "frames"),
    [({}, ""), ({"frames": "37"}, "37"), ({"frames": "1-24", "gpu": True}, "1-24")],
)
def test_submit_render_passes_on_the_frames_it_is_asked_for(
    monkeypatch: pytest.MonkeyPatch, asked: dict[str, Any], frames: str
) -> None:
    passed_on: list[tuple[Any, ...]] = []

    def submit(storage: object, backend: object, *of_the_job: Any) -> dict[str, Any]:
        passed_on.append(of_the_job)
        return {}

    monkeypatch.setattr(mcp_server, "chosen_storage", lambda: None)
    monkeypatch.setattr(mcp_server, "backend_for", lambda storage, gpu: None)
    monkeypatch.setattr(mcp_server.operations, "submit", submit)

    arguments = {"snapshot_id": "launch", **asked}
    asyncio.run(mcp_server.server.call_tool("submit_render", arguments))

    assert passed_on == [("launch", frames, "", 0)]


def test_submit_render_takes_the_resolution_of_a_job_and_renders_at_the_scene_s_unless_given_one(
    unused_port: int,
) -> None:
    listing = in_session(unused_port, lambda session: session.list_tools())

    submit_render = {tool.name: tool for tool in listing.tools}["submit_render"]
    assert submit_render.inputSchema["properties"]["resolution"] == {
        "default": "",
        "type": "string",
    }
    assert list(submit_render.inputSchema["properties"]) == [
        "snapshot_id",
        "frames",
        "resolution",
        "samples",
        "gpu",
    ]
    assert (
        "resolution: of the frames, as 50% or 1280x720. Default: the scene's."
        in submit_render.description
    )


@pytest.mark.parametrize(
    ("asked", "frames", "resolution"),
    [
        ({"resolution": "50%"}, "", "50%"),
        ({"resolution": "1280x720", "gpu": True}, "", "1280x720"),
        ({"frames": "1-24", "resolution": "50%"}, "1-24", "50%"),
    ],
)
def test_submit_render_passes_on_the_resolution_it_is_asked_for(
    monkeypatch: pytest.MonkeyPatch,
    asked: dict[str, Any],
    frames: str,
    resolution: str,
) -> None:
    passed_on: list[tuple[Any, ...]] = []

    def submit(storage: object, backend: object, *of_the_job: Any) -> dict[str, Any]:
        passed_on.append(of_the_job)
        return {}

    monkeypatch.setattr(mcp_server, "chosen_storage", lambda: None)
    monkeypatch.setattr(mcp_server, "backend_for", lambda storage, gpu: None)
    monkeypatch.setattr(mcp_server.operations, "submit", submit)

    arguments = {"snapshot_id": "launch", **asked}
    asyncio.run(mcp_server.server.call_tool("submit_render", arguments))

    assert passed_on == [("launch", frames, resolution, 0)]


def test_submit_render_takes_the_samples_of_a_job_and_renders_with_the_scene_s_unless_given_some(
    unused_port: int,
) -> None:
    listing = in_session(unused_port, lambda session: session.list_tools())

    submit_render = {tool.name: tool for tool in listing.tools}["submit_render"]
    assert submit_render.inputSchema["properties"]["samples"] == {
        "default": 0,
        "type": "integer",
    }
    assert (
        "samples: of a frame, with Cycles or EEVEE. Default: the scene's."
        in submit_render.description
    )


@pytest.mark.parametrize(
    ("asked", "frames", "resolution", "samples"),
    [
        ({"samples": 250}, "", "", 250),
        ({"samples": 16, "gpu": True}, "", "", 16),
        ({"frames": "1-24", "resolution": "50%", "samples": 64}, "1-24", "50%", 64),
    ],
)
def test_submit_render_passes_on_the_samples_it_is_asked_for(
    monkeypatch: pytest.MonkeyPatch,
    asked: dict[str, Any],
    frames: str,
    resolution: str,
    samples: int,
) -> None:
    passed_on: list[tuple[Any, ...]] = []

    def submit(storage: object, backend: object, *of_the_job: Any) -> dict[str, Any]:
        passed_on.append(of_the_job)
        return {}

    monkeypatch.setattr(mcp_server, "chosen_storage", lambda: None)
    monkeypatch.setattr(mcp_server, "backend_for", lambda storage, gpu: None)
    monkeypatch.setattr(mcp_server.operations, "submit", submit)

    arguments = {"snapshot_id": "launch", **asked}
    asyncio.run(mcp_server.server.call_tool("submit_render", arguments))

    assert passed_on == [("launch", frames, resolution, samples)]


@pytest.mark.parametrize("samples", [2.5, "many", [250], {"samples": 250}])
def test_submit_render_refuses_samples_that_are_no_whole_number(
    samples: object,
) -> None:
    with pytest.raises(ToolError, match="samples"):
        asyncio.run(
            mcp_server.server.call_tool(
                "submit_render", {"snapshot_id": "launch", "samples": samples}
            )
        )


@pytest.mark.parametrize("resolution", [50, 0.5, [1280, 720], {"width": 1280}])
def test_submit_render_refuses_a_resolution_that_is_no_text(resolution: object) -> None:
    with pytest.raises(ToolError, match="resolution"):
        asyncio.run(
            mcp_server.server.call_tool(
                "submit_render", {"snapshot_id": "launch", "resolution": resolution}
            )
        )


@pytest.mark.parametrize("frames", [5, 1.5, ["1", "24"], {"first": 1}])
def test_submit_render_refuses_frames_that_are_no_text(frames: object) -> None:
    with pytest.raises(ToolError, match="frames"):
        asyncio.run(
            mcp_server.server.call_tool(
                "submit_render", {"snapshot_id": "launch", "frames": frames}
            )
        )


@pytest.mark.parametrize(
    ("asked", "given"),
    [
        ({}, False),
        ({"gpu": True}, True),
        ({"gpu": "A10"}, "A10"),
        ({"gpu": "L40S,A10"}, "L40S,A10"),
    ],
    ids=["no gpu", "a gpu", "a card", "cards in order"],
)
def test_submit_render_passes_on_whether_a_gpu_is_asked_for_and_which_card(
    monkeypatch: pytest.MonkeyPatch, asked: dict[str, Any], given: bool | str
) -> None:
    passed_on: list[Any] = []

    def backend_for(storage: object, gpu: bool | str) -> None:
        passed_on.append(gpu)

    monkeypatch.setattr(mcp_server, "chosen_storage", lambda: None)
    monkeypatch.setattr(mcp_server, "backend_for", backend_for)
    monkeypatch.setattr(mcp_server.operations, "submit", lambda *arguments: {})

    arguments = {"snapshot_id": "launch", **asked}
    asyncio.run(mcp_server.server.call_tool("submit_render", arguments))

    assert passed_on == [given]


def test_submit_render_refuses_a_card_that_is_not_offered_with_the_cards_that_are(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        mcp_server, "chosen_storage", lambda: ModalVolumeStorage("renders")
    )

    with pytest.raises(ToolError) as refused:
        asyncio.run(
            mcp_server.server.call_tool(
                "submit_render", {"snapshot_id": "launch", "gpu": "H100"}
            )
        )

    assert str(refused.value) == (
        "Error executing tool submit_render: 'H100' is not a card a job on Modal "
        "is given. Name RTX-PRO-6000, L40S or A10: those are the cards a render was "
        "measured on that have ray-tracing hardware. A GPU that is asked for "
        "without a name is the RTX-PRO-6000, which can be written RTX PRO 6000 "
        "as well."
    )


@pytest.mark.parametrize(
    ("asked", "gpu"),
    [("RTX PRO 6000", "RTX-PRO-6000"), ("rtx pro 6000,A10", "RTX-PRO-6000,A10")],
    ids=["one card", "among several"],
)
def test_submit_render_takes_a_card_whose_name_is_written_with_spaces(
    monkeypatch: pytest.MonkeyPatch, asked: str, gpu: str
) -> None:
    of_the_job: list[str | None] = []

    def submit(storage: object, backend: Any, *more: Any) -> dict[str, Any]:
        of_the_job.append(backend.gpu)
        return {}

    monkeypatch.setattr(
        mcp_server, "chosen_storage", lambda: ModalVolumeStorage("renders")
    )
    monkeypatch.setattr(mcp_server.operations, "submit", submit)

    asyncio.run(
        mcp_server.server.call_tool(
            "submit_render", {"snapshot_id": "launch", "gpu": asked}
        )
    )

    assert of_the_job == [gpu]


def test_job_status_does_not_wait_unless_it_is_asked_to(unused_port: int) -> None:
    listing = in_session(unused_port, lambda session: session.list_tools())

    job_status = {tool.name: tool for tool in listing.tools}["job_status"]
    wait = job_status.inputSchema["properties"]["wait_seconds"]
    assert (wait["type"], wait["default"]) == ("integer", 0)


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
    } == {
        "run_python": True,
        "save_snapshot": False,
        "submit_render": False,
        "cancel_job": True,
        "start_workstation": True,
        "stop_workstation": True,
    }
    assert {name for name, hint in hints.items() if hint.openWorldHint} == {
        "run_python"
    }
    assert {hint.openWorldHint for hint in hints.values()} == {True, False}


def test_run_python_is_a_tool_a_client_asks_the_user_about(unused_port: int) -> None:
    listing = in_session(unused_port, lambda session: session.list_tools())

    run_python = {tool.name: tool for tool in listing.tools}["run_python"]
    hint = run_python.annotations
    assert hint.readOnlyHint is None
    assert hint.destructiveHint is True
    assert hint.idempotentHint is None
    assert hint.openWorldHint is True


def test_every_tool_does_its_work_on_a_thread_and_leaves_the_event_loop_free(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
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

    monkeypatch.setenv(STORAGE_VARIABLE, str(tmp_path))
    monkeypatch.setattr(operations, "look_at_blender", recording("look"))
    monkeypatch.setattr(LiveBlender, "run", recording("run_python"))
    for name in OPERATIONS:
        monkeypatch.setattr(operations, name, recording(name))
    for name in WORKSTATION_TOOLS:
        monkeypatch.setattr(workstation_tools, name, recording(name))

    event_loop = asyncio.run(call_every_tool())

    assert sorted(worked_on) == sorted(
        ["look", "run_python", *OPERATIONS, *WORKSTATION_TOOLS]
    )
    assert event_loop not in worked_on.values()


def test_description_of_job_status_names_every_field_of_a_status() -> None:
    told = mcp_server.JOB_STATUS_DESCRIPTION

    assert [named.name for named in fields(JobStatus) if named.name not in told] == []
