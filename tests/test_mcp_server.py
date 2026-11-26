import asyncio
import base64
import json
import socket
import sys
from collections.abc import Awaitable, Callable
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import CallToolResult, ImageContent, TextContent

from blendercloud.core.live_blender import PORT_VARIABLE, LiveBlender

BCLOUD = Path(sys.executable).with_name("bcloud")
MAX_DEFINITION_CHARACTERS = 800
PING_SECONDS = 5
REFUSE_TO_LISTEN = """
import socket

from blendercloud.cli import main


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
    command: tuple[str, ...] = (str(BCLOUD), "mcp"),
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
