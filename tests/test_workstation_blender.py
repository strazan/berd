import asyncio
import json
import os
import subprocess
import sys
import uuid
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import modal
import pytest
from mcp.server.fastmcp.exceptions import ToolError
from modal.exception import NotFoundError

from blendercloud import in_workstation, mcp_server, workstation, workstation_blender
from blendercloud.cli import main
from blendercloud.core.live_blender import (
    PORT_VARIABLE,
    BlenderError,
    BlenderUnreachableError,
    LiveBlender,
)
from blendercloud.core.look import look
from blendercloud.workstation import APP_NAME, WORKSTATION_VARIABLE, WorkstationError
from blendercloud.workstation_blender import WorkstationBlender, chosen_blender

PROGRAM_SECONDS = 120
JPEG_MAGIC = b"\xff\xd8\xff"
SOURCE = Path(in_workstation.__file__).parents[1]
MOVE_THE_CUBE = """
import bpy

bpy.data.objects["Cube"].location.z = 2.5
result = {"z": bpy.data.objects["Cube"].location.z}
"""
SMALL = {"cpu": 0.5, "memory": 1024}


def asked_in_the_workstation(port: int, code: str) -> dict[str, Any]:
    completed = subprocess.run(
        [sys.executable, "-m", "blendercloud.in_workstation", "run"],
        input=code,
        cwd=SOURCE,
        env={**os.environ, PORT_VARIABLE: str(port)},
        capture_output=True,
        text=True,
        timeout=PROGRAM_SECONDS,
    )
    assert completed.returncode == 0
    return json.loads(completed.stdout)


def test_code_given_to_the_side_in_the_workstation_runs_in_the_blender_on_its_port(
    blender_on_its_port: LiveBlender,
) -> None:
    answer = asked_in_the_workstation(
        blender_on_its_port.port, "result = {'sum': 1 + 1}"
    )

    assert answer == {"status": "ok", "result": {"sum": 2}}


def test_side_in_the_workstation_passes_on_the_error_of_blender_with_its_traceback(
    blender_on_its_port: LiveBlender,
) -> None:
    answer = asked_in_the_workstation(blender_on_its_port.port, "1 / 0")

    assert answer["status"] == "blender"
    assert answer["message"] == "ZeroDivisionError: division by zero"
    assert "Traceback" in "".join(answer["notes"])


def test_side_in_the_workstation_says_when_no_blender_listens(
    unused_port: int,
) -> None:
    answer = asked_in_the_workstation(unused_port, "result = {}")

    assert answer["status"] == "unreachable"
    assert answer["message"].startswith(
        f"No Blender is listening on 127.0.0.1:{unused_port}."
    )


class StreamStandIn:
    def __init__(self, data: Any) -> None:
        self.data = data

    def read(self) -> Any:
        return self.data


class StdinStandIn:
    def __init__(self) -> None:
        self.written = ""
        self.ended = False
        self.drained = False

    def write(self, data: str) -> None:
        self.written += data

    def write_eof(self) -> None:
        self.ended = True

    def drain(self) -> None:
        self.drained = True


class ProcessOnThisMachine:
    def __init__(self, command: list[str], text: bool, port: int) -> None:
        self.command = command
        self.text = text
        self.port = port
        self.stdin = StdinStandIn()
        self.completed: subprocess.CompletedProcess[Any] | None = None

    def run(self) -> subprocess.CompletedProcess[Any]:
        if self.completed is None:
            self.completed = subprocess.run(
                self.command,
                input=self.stdin.written if self.text else None,
                cwd=SOURCE,
                env={**os.environ, PORT_VARIABLE: str(self.port)},
                capture_output=True,
                text=self.text,
                timeout=PROGRAM_SECONDS,
            )
        return self.completed

    @property
    def stdout(self) -> StreamStandIn:
        return StreamStandIn(self.run().stdout)

    @property
    def stderr(self) -> StreamStandIn:
        return StreamStandIn(self.run().stderr)

    def wait(self) -> int:
        return self.run().returncode


class SandboxOnThisMachine:
    def __init__(self, port: int) -> None:
        self.port = port
        self.asked: list[tuple[tuple[str, ...], dict[str, Any]]] = []
        self.processes: list[ProcessOnThisMachine] = []

    def exec(self, *command: str, text: bool = True, **options: Any) -> Any:
        self.asked.append((command, options))
        program = sys.executable if command[0] == "python" else command[0]
        self.processes.append(
            ProcessOnThisMachine([program, *command[1:]], text, self.port)
        )
        return self.processes[-1]


@pytest.fixture
def sandbox(
    windowed_blender_on_its_port: LiveBlender, monkeypatch: pytest.MonkeyPatch
) -> SandboxOnThisMachine:
    here = SandboxOnThisMachine(windowed_blender_on_its_port.port)
    found = {(APP_NAME, "bert"): here}
    monkeypatch.setattr(
        workstation_blender, "running", lambda app, name: found.get((app, name))
    )
    return here


def test_code_runs_in_the_blender_of_the_workstation_through_a_command_in_its_sandbox(
    sandbox: SandboxOnThisMachine,
) -> None:
    answer = WorkstationBlender("bert").run("result = {'sum': 1 + 1}")

    assert answer == {"sum": 2}
    [(command, options)] = sandbox.asked
    assert command == ("python", "-m", "blendercloud.in_workstation", "run")
    assert options == {"workdir": "/root", "env": {PORT_VARIABLE: "9876"}}
    [process] = sandbox.processes
    assert process.stdin.written == "result = {'sum': 1 + 1}"
    assert process.stdin.ended
    assert process.stdin.drained


def test_error_of_the_blender_of_the_workstation_is_raised_as_on_this_machine(
    sandbox: SandboxOnThisMachine,
) -> None:
    with pytest.raises(BlenderError) as failure:
        WorkstationBlender("bert").run("1 / 0")

    assert str(failure.value) == "ZeroDivisionError: division by zero"
    assert "Traceback" in "".join(failure.value.__notes__)


def test_workstation_whose_blender_does_not_listen_is_unreachable(
    sandbox: SandboxOnThisMachine, unused_port: int
) -> None:
    sandbox.port = unused_port

    with pytest.raises(BlenderUnreachableError) as failure:
        WorkstationBlender("bert").run("result = {}")

    assert str(failure.value).startswith(
        f"In workstation bert: No Blender is listening on 127.0.0.1:{unused_port}."
    )


@pytest.mark.usefixtures("sandbox")
def test_workstation_that_does_not_run_is_unreachable_and_the_error_says_how_to_start_it() -> (
    None
):
    with pytest.raises(BlenderUnreachableError) as failure:
        WorkstationBlender("agent-1").run("result = {}")

    assert str(failure.value) == (
        "No workstation named agent-1 is running. "
        "Start it with `bcloud up --name agent-1`."
    )


def test_workstation_is_looked_for_in_its_app(monkeypatch: pytest.MonkeyPatch) -> None:
    looked_for = []
    monkeypatch.setattr(
        workstation_blender,
        "running",
        lambda app, name: looked_for.append((app, name)),
    )

    for blender in (WorkstationBlender("bert"), WorkstationBlender("bert", "studio")):
        with pytest.raises(BlenderUnreachableError):
            blender.read_file("/tmp/latest.jpg")

    assert looked_for == [(APP_NAME, "bert"), ("studio", "bert")]


def test_command_that_fails_in_the_sandbox_is_an_error_with_what_it_wrote(
    sandbox: SandboxOnThisMachine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workstation_blender, "PYTHON", "false")

    with pytest.raises(WorkstationError) as failure:
        WorkstationBlender("bert").run("result = {}")

    assert str(failure.value) == "Workstation bert could not run: "


def test_file_of_the_workstation_is_read_as_bytes_through_its_sandbox(
    sandbox: SandboxOnThisMachine, tmp_path: Path
) -> None:
    image = tmp_path / "latest.jpg"
    image.write_bytes(JPEG_MAGIC + bytes(range(256)))

    data = WorkstationBlender("bert").read_file(str(image))

    assert data == JPEG_MAGIC + bytes(range(256))
    assert sandbox.asked == [(("cat", str(image)), {})]
    assert sandbox.processes[0].text is False


def test_file_the_workstation_does_not_have_is_an_error_that_names_it(
    sandbox: SandboxOnThisMachine, tmp_path: Path
) -> None:
    with pytest.raises(WorkstationError) as failure:
        WorkstationBlender("bert").read_file(str(tmp_path / "none.jpg"))

    assert str(failure.value).startswith(
        f"Workstation bert could not read {tmp_path / 'none.jpg'}: cat: "
    )


def test_scripts_of_the_package_are_named_where_the_sandbox_has_them() -> None:
    assert (
        WorkstationBlender("bert").script("warm_gpu.py")
        == "/root/blendercloud/blender_scripts/warm_gpu.py"
    )


@pytest.mark.parametrize("mode", ["viewport", "render"])
def test_look_shows_the_scene_of_the_workstation(
    sandbox: SandboxOnThisMachine, mode: str
) -> None:
    found = look(mode, WorkstationBlender("bert"))

    assert found.image.startswith(JPEG_MAGIC)
    assert [command[0] for command, _ in sandbox.asked] == ["python", "cat"]


def test_blender_is_the_one_of_the_named_workstation_and_otherwise_of_this_machine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(WORKSTATION_VARIABLE, raising=False)
    monkeypatch.setenv(PORT_VARIABLE, "9001")
    assert chosen_blender() == LiveBlender(port=9001)
    assert chosen_blender("bert") == WorkstationBlender("bert", APP_NAME)

    monkeypatch.setenv(WORKSTATION_VARIABLE, "agent-1")
    assert chosen_blender() == WorkstationBlender("agent-1", APP_NAME)
    assert chosen_blender("bert") == WorkstationBlender("bert", APP_NAME)

    monkeypatch.setenv(WORKSTATION_VARIABLE, "")
    assert chosen_blender() == LiveBlender(port=9001)


def test_look_of_the_server_takes_the_blender_of_the_named_workstation(
    sandbox: SandboxOnThisMachine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(WORKSTATION_VARIABLE, "bert")

    content = asyncio.run(mcp_server.server.call_tool("look", {"mode": "viewport"}))

    assert content[0].type == "image"
    assert [command[0] for command, _ in sandbox.asked] == ["python", "cat"]


def test_run_python_of_the_server_runs_in_the_blender_of_the_named_workstation(
    sandbox: SandboxOnThisMachine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(WORKSTATION_VARIABLE, "bert")

    [content] = asyncio.run(
        mcp_server.server.call_tool("run_python", {"code": MOVE_THE_CUBE})
    )

    assert json.loads(content.text) == {"result": {"z": 2.5}}
    assert [command[0] for command, _ in sandbox.asked] == ["python"]


def test_run_python_of_the_server_passes_on_the_traceback_of_the_workstation(
    sandbox: SandboxOnThisMachine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(WORKSTATION_VARIABLE, "bert")

    with pytest.raises(ToolError) as failure:
        asyncio.run(mcp_server.server.call_tool("run_python", {"code": "1 / 0"}))

    assert "Traceback (most recent call last)" in str(failure.value)
    assert str(failure.value).endswith("ZeroDivisionError: division by zero")


def test_mcp_command_names_the_workstation_for_the_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(WORKSTATION_VARIABLE, "")
    served_with = []
    monkeypatch.setattr(
        mcp_server, "run", lambda: served_with.append(os.environ[WORKSTATION_VARIABLE])
    )

    assert main(["mcp", "--workstation", "agent-1"]) == 0

    assert served_with == ["agent-1"]


def test_mcp_command_without_a_workstation_leaves_the_setting_as_it_is(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(WORKSTATION_VARIABLE, "bert")
    served_with = []
    monkeypatch.setattr(
        mcp_server, "run", lambda: served_with.append(os.environ[WORKSTATION_VARIABLE])
    )

    assert main(["mcp"]) == 0

    assert served_with == ["bert"]


def test_mcp_command_refuses_a_name_no_workstation_can_have(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(mcp_server, "run", lambda: pytest.fail("It served."))

    with pytest.raises(SystemExit) as exit_:
        main(["mcp", "--workstation", "has space"])

    assert exit_.value.code == 2
    assert "'has space' is not a name" in capsys.readouterr().err


@pytest.mark.parametrize("command", ["up", "down"])
def test_workstation_commands_take_their_name_from_the_setting_of_the_workstation(
    command: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    names = []
    monkeypatch.setattr(workstation, command, lambda name: names.append(name) or {})
    monkeypatch.setenv(WORKSTATION_VARIABLE, "agent-1")

    main([command])
    main([command, "--name", "bert"])

    assert names == ["agent-1", "bert"]


@pytest.fixture
def test_app() -> Iterator[str]:
    name = f"blendercloud-test-{uuid.uuid4().hex[:12]}"
    try:
        yield name
    finally:
        try:
            app = modal.App.lookup(name)
        except NotFoundError:
            return
        for sandbox in modal.Sandbox.list(app_id=app.app_id):
            sandbox.terminate()
        app.stop()


@pytest.mark.modal
def test_blender_of_a_workstation_on_modal_takes_python_and_shows_what_it_did(
    test_app: str,
) -> None:
    workstation.up("bert", test_app, **SMALL, idle=timedelta(minutes=2))
    blender = WorkstationBlender("bert", test_app)

    moved = blender.run(MOVE_THE_CUBE)
    seen = look("viewport", blender)

    assert moved == {"z": 2.5}
    assert seen.image.startswith(JPEG_MAGIC)
    with pytest.raises(BlenderError, match="ZeroDivisionError"):
        blender.run("1 / 0")
    assert workstation.down("bert", test_app)["state"] == "stopped"
    with pytest.raises(BlenderUnreachableError, match="No workstation named bert"):
        blender.run("result = {}")
