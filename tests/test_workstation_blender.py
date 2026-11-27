import asyncio
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import modal
import pytest
from mcp.server.fastmcp.exceptions import ToolError
from modal.exception import NotFoundError

from blendercloud import (
    cli,
    in_workstation,
    mcp_server,
    operations,
    workstation,
    workstation_blender,
)
from blendercloud.cli import main
from blendercloud.core.live_blender import (
    PORT_VARIABLE,
    BlenderError,
    BlenderUnreachableError,
    LiveBlender,
)
from blendercloud.core.local_storage import LocalFolderStorage
from blendercloud.core.look import look
from blendercloud.core.modal_storage import ModalVolumeStorage
from blendercloud.core.snapshot import (
    Finding,
    Manifest,
    PreflightError,
    SnapshotError,
    read_manifest,
)
from blendercloud.core.storage import InvalidKeyError, StoredObject
from blendercloud.workstation import (
    APP_NAME,
    SANDBOX,
    WORKSTATION_VARIABLE,
    WorkstationError,
)
from blendercloud.workstation_blender import (
    WorkstationBlender,
    chosen_blender,
    use_workstation,
)

PROGRAM_SECONDS = 120
JPEG_MAGIC = b"\xff\xd8\xff"
SOURCE = Path(in_workstation.__file__).parents[1]
MOVE_THE_CUBE = """
import bpy

bpy.data.objects["Cube"].location.z = 2.5
result = {"z": bpy.data.objects["Cube"].location.z}
"""
OBJECTS_AND_FILE = """
import bpy

result = {
    "objects": sorted(found.name for found in bpy.data.objects),
    "file": bpy.data.filepath,
}
"""
DROP_THE_IMAGE_FROM_BESIDE_THE_SCENE = """
import bpy

bpy.data.images.remove(bpy.data.images["beside"])
"""
SET_THE_RANGE = """
import bpy

bpy.context.scene.frame_start = {start}
bpy.context.scene.frame_end = {end}
"""
USE_AN_IMAGE = """
import bpy

image = bpy.data.images.new("gone", 4, 4)
image.source = "FILE"
image.filepath = {path!r}
image.use_fake_user = True
"""
DROP_THE_IMAGE = """
import bpy

bpy.data.images.remove(bpy.data.images["gone"])
"""
SMALL = {"cpu": 0.5, "memory": 2048}
PATIENCE = 0.3
HANG_SECONDS = 20
LOOKUP_OF_THE_WORKSTATION = "lookup of the workstation"
START_OF_THE_COMMAND = "start of the command"
OUTPUT_OF_THE_COMMAND = "output of the command"
COPY_OF_THE_FILE = "copy of the file"
NO_ANSWER = "Modal did not answer within 0.3 seconds when"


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


class FilesOnThisMachine:
    def __init__(self) -> None:
        self.copied: list[tuple[Path, str]] = []

    def copy_from_local(self, local_path: Path, remote_path: str) -> None:
        self.copied.append((local_path, remote_path))
        Path(remote_path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(local_path, remote_path)


class SandboxOnThisMachine:
    def __init__(self, port: int) -> None:
        self.port = port
        self.filesystem = FilesOnThisMachine()
        self.asked: list[tuple[tuple[str, ...], dict[str, Any]]] = []
        self.processes: list[ProcessOnThisMachine] = []

    def exec(self, *command: str, text: bool = True, **options: Any) -> Any:
        self.asked.append((command, options))
        program = sys.executable if command[0] == "python" else command[0]
        self.processes.append(
            ProcessOnThisMachine([program, *command[1:]], text, self.port)
        )
        return self.processes[-1]


class SilentSandbox:
    def __init__(self) -> None:
        self.never_answers: set[str] = set()
        self.answers_after_all = threading.Event()
        self.stdin = StdinStandIn()
        self.stderr = StreamStandIn("")

    def answer(self, request: str) -> None:
        if request in self.never_answers:
            self.answers_after_all.wait(HANG_SECONDS)

    def running(self, app: str, name: str) -> "SilentSandbox":
        self.answer(LOOKUP_OF_THE_WORKSTATION)
        return self

    def exec(self, *command: str, **options: Any) -> "SilentSandbox":
        self.answer(START_OF_THE_COMMAND)
        return self

    @property
    def filesystem(self) -> "SilentSandbox":
        return self

    def copy_from_local(self, local_path: Path, remote_path: str) -> None:
        self.answer(COPY_OF_THE_FILE)

    @property
    def stdout(self) -> StreamStandIn:
        self.answer(OUTPUT_OF_THE_COMMAND)
        return StreamStandIn(json.dumps({"status": "ok", "result": {}}))

    def wait(self) -> int:
        return 0


@pytest.fixture
def silent_sandbox(monkeypatch: pytest.MonkeyPatch) -> Iterator[SilentSandbox]:
    silent = SilentSandbox()
    monkeypatch.setattr(workstation_blender, "running", silent.running)
    for seconds in (
        "ANSWER_SECONDS",
        "RUN_SECONDS",
        "SNAPSHOT_SECONDS",
        "SCENE_SECONDS",
    ):
        monkeypatch.setattr(workstation_blender, seconds, PATIENCE)
    yield silent
    silent.answers_after_all.set()


RUN_OF_PYTHON = (
    f"{NO_ANSWER} the Blender of workstation bert was to run Python. The code may "
    "have run there, or still run: look at the scene before you run it again."
)
ASKED_OF_A_WORKSTATION = {
    "run": (lambda blender: blender.run("result = {}"), RUN_OF_PYTHON),
    "read_file": (
        lambda blender: blender.read_file("/tmp/look.jpg"),
        f"{NO_ANSWER} /tmp/look.jpg of workstation bert was read. Try again.",
    ),
    "save_snapshot": (
        lambda blender: blender.save_snapshot(ModalVolumeStorage("scenes")),
        f"{NO_ANSWER} workstation bert was to save a snapshot. No snapshot was "
        "saved. What the workstation wrote for it stays under workstations/bert/ of "
        "the Volume. Saving again is safe: it makes a new snapshot.",
    ),
}


@pytest.mark.parametrize("asked", ASKED_OF_A_WORKSTATION)
@pytest.mark.parametrize(
    "request_to_modal",
    [LOOKUP_OF_THE_WORKSTATION, START_OF_THE_COMMAND, OUTPUT_OF_THE_COMMAND],
)
def test_workstation_whose_request_modal_never_answers_fails_in_time_with_one_line(
    silent_sandbox: SilentSandbox, asked: str, request_to_modal: str
) -> None:
    work, line = ASKED_OF_A_WORKSTATION[asked]
    silent_sandbox.never_answers = {request_to_modal}
    began = time.monotonic()

    with pytest.raises(WorkstationError) as failure:
        work(WorkstationBlender("bert"))

    assert time.monotonic() - began < HANG_SECONDS / 2
    assert str(failure.value) == line


@pytest.mark.parametrize(
    "request_to_modal", [LOOKUP_OF_THE_WORKSTATION, COPY_OF_THE_FILE]
)
def test_scene_that_modal_never_takes_fails_in_time_and_says_what_is_still_open(
    silent_sandbox: SilentSandbox, tmp_path: Path, request_to_modal: str
) -> None:
    scene = tmp_path / "launch.blend"
    silent_sandbox.never_answers = {request_to_modal}
    began = time.monotonic()

    with pytest.raises(WorkstationError) as failure:
        WorkstationBlender("bert").open_scene(scene)

    assert time.monotonic() - began < HANG_SECONDS / 2
    assert str(failure.value) == (
        f"{NO_ANSWER} {scene} was sent to workstation bert. What was open there is "
        "still open. Try again."
    )


def test_blender_of_a_workstation_that_modal_answers_for_in_time_gives_its_result(
    silent_sandbox: SilentSandbox,
) -> None:
    assert WorkstationBlender("bert").run("result = {}") == {}


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [("run_python", {"code": "result = {}"}), ("look", {"mode": "viewport"})],
)
def test_tool_whose_workstation_modal_never_answers_fails_with_one_line(
    silent_sandbox: SilentSandbox,
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
    arguments: dict[str, str],
) -> None:
    monkeypatch.setenv(WORKSTATION_VARIABLE, "bert")
    silent_sandbox.never_answers = {LOOKUP_OF_THE_WORKSTATION}

    with pytest.raises(ToolError) as failed:
        asyncio.run(mcp_server.server.call_tool(tool, arguments))

    assert str(failed.value) == f"Error executing tool {tool}: {RUN_OF_PYTHON}"


def test_snapshot_command_whose_workstation_modal_never_answers_exits_1_with_one_line(
    silent_sandbox: SilentSandbox,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(WORKSTATION_VARIABLE, "bert")
    silent_sandbox.never_answers = {START_OF_THE_COMMAND}

    status = main(["snapshot", "--storage", "modal://scenes"])

    captured = capsys.readouterr()
    assert status == 1
    assert captured.out == ""
    assert captured.err == (
        f"bcloud snapshot: {ASKED_OF_A_WORKSTATION['save_snapshot'][1]}\n"
    )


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


def test_workstation_a_process_takes_wins_over_the_variable_until_it_is_let_go(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(PORT_VARIABLE, "9001")
    monkeypatch.setenv(WORKSTATION_VARIABLE, "of-the-variable")

    use_workstation("taken")
    assert chosen_blender() == WorkstationBlender("taken", APP_NAME)
    assert chosen_blender("bert") == WorkstationBlender("bert", APP_NAME)

    use_workstation(None)
    assert chosen_blender() == WorkstationBlender("of-the-variable", APP_NAME)

    monkeypatch.delenv(WORKSTATION_VARIABLE)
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
    monkeypatch.setenv(WORKSTATION_VARIABLE, "of-the-variable")
    served_with = []
    monkeypatch.setattr(mcp_server, "run", lambda: served_with.append(chosen_blender()))

    assert main(["mcp", "--workstation", "agent-1"]) == 0

    assert served_with == [WorkstationBlender("agent-1", APP_NAME)]
    assert os.environ[WORKSTATION_VARIABLE] == "of-the-variable"


def test_mcp_command_without_a_workstation_leaves_the_setting_as_it_is(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(WORKSTATION_VARIABLE, "bert")
    served_with = []
    monkeypatch.setattr(mcp_server, "run", lambda: served_with.append(chosen_blender()))

    assert main(["mcp"]) == 0

    assert served_with == [WorkstationBlender("bert", APP_NAME)]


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
    monkeypatch.setattr(
        workstation, command, lambda name, **options: names.append(name) or {}
    )
    monkeypatch.setenv(WORKSTATION_VARIABLE, "agent-1")

    main([command])
    main([command, "--name", "bert"])

    assert names == ["agent-1", "bert"]


@pytest.fixture
def sandbox_for_scenes(
    blender_that_opens_scenes: LiveBlender,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> SandboxOnThisMachine:
    here = SandboxOnThisMachine(blender_that_opens_scenes.port)
    found = {(APP_NAME, "bert"): here}
    monkeypatch.setattr(
        workstation_blender, "running", lambda app, name: found.get((app, name))
    )
    machine = replace(SANDBOX, scenes=str(tmp_path / "scenes of the workstation"))
    monkeypatch.setattr(workstation_blender, "SANDBOX", machine)
    return here


def test_scene_file_is_copied_into_the_workstation_and_opened_there(
    sandbox_for_scenes: SandboxOnThisMachine, scene_with_a_monkey: Path
) -> None:
    there = f"{workstation_blender.SANDBOX.scenes}/monkey.blend"

    opened = WorkstationBlender("bert").open_scene(scene_with_a_monkey)

    assert sandbox_for_scenes.filesystem.copied == [(scene_with_a_monkey, there)]
    assert Path(there).read_bytes() == scene_with_a_monkey.read_bytes()
    assert {key: opened[key] for key in opened if key != "missing_files"} == {
        "file": there,
        "engine": "CYCLES",
        "frame_start": 3,
        "frame_end": 8,
        "resolution": [320, 180],
    }
    assert WorkstationBlender("bert").run(OBJECTS_AND_FILE) == {
        "objects": ["Camera", "Cube", "Light", "Suzanne"],
        "file": there,
    }
    assert SANDBOX.scenes == "/root/scenes"


def test_files_the_scene_takes_from_beside_it_are_named_and_packed_ones_are_not(
    sandbox_for_scenes: SandboxOnThisMachine, scene_with_a_monkey: Path
) -> None:
    assert scene_with_a_monkey.with_name("wood.png").is_file()

    opened = WorkstationBlender("bert").open_scene(scene_with_a_monkey)

    assert opened["missing_files"] == [f"{workstation_blender.SANDBOX.scenes}/wood.png"]


def test_file_that_is_in_the_workstation_where_the_scene_looks_is_not_named(
    sandbox_for_scenes: SandboxOnThisMachine, scene_with_a_monkey: Path
) -> None:
    scenes = Path(workstation_blender.SANDBOX.scenes)
    scenes.mkdir()
    shutil.copyfile(scene_with_a_monkey.with_name("wood.png"), scenes / "wood.png")

    opened = WorkstationBlender("bert").open_scene(scene_with_a_monkey)

    assert opened["missing_files"] == []


def test_file_that_is_no_scene_leaves_open_what_was_open_and_says_what_blender_said(
    sandbox_for_scenes: SandboxOnThisMachine,
    scene_with_a_monkey: Path,
    tmp_path: Path,
) -> None:
    WorkstationBlender("bert").open_scene(scene_with_a_monkey)
    before = WorkstationBlender("bert").run(OBJECTS_AND_FILE)
    no_scene = tmp_path / "notes.blend"
    no_scene.write_text("not a scene")

    with pytest.raises(BlenderError) as failure:
        WorkstationBlender("bert").open_scene(no_scene)

    assert "notes.blend" in str(failure.value)
    assert WorkstationBlender("bert").run(OBJECTS_AND_FILE) == before


def test_scene_is_opened_in_no_workstation_that_does_not_run(
    sandbox_for_scenes: SandboxOnThisMachine, scene_with_a_monkey: Path
) -> None:
    with pytest.raises(BlenderUnreachableError, match="No workstation named ernie"):
        WorkstationBlender("ernie").open_scene(scene_with_a_monkey)

    assert sandbox_for_scenes.filesystem.copied == []


def test_up_command_with_a_scene_opens_it_in_the_workstation_it_started(
    sandbox_for_scenes: SandboxOnThisMachine,
    scene_with_a_monkey: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    started = {"workstation": "bert", "state": "running"}
    monkeypatch.setattr(workstation, "up", lambda name, volume: dict(started))

    status = main(["up", "--name", "bert", "--scene", str(scene_with_a_monkey)])

    assert status == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["scene"]["file"] == (
        f"{workstation_blender.SANDBOX.scenes}/monkey.blend"
    )
    assert {key: printed[key] for key in started} == started
    assert list(printed) == [*started, "scene"]


def test_up_command_without_a_scene_opens_none(
    sandbox_for_scenes: SandboxOnThisMachine,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    started = {"workstation": "bert", "state": "running"}
    monkeypatch.setattr(workstation, "up", lambda name, volume: dict(started))

    assert main(["up", "--name", "bert"]) == 0

    assert json.loads(capsys.readouterr().out) == started
    assert sandbox_for_scenes.asked == []
    assert sandbox_for_scenes.filesystem.copied == []


@pytest.mark.parametrize("what", ["nothing", "a folder"])
def test_up_command_starts_no_workstation_for_a_scene_that_is_no_file(
    what: str,
    sandbox_for_scenes: SandboxOnThisMachine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    scene = tmp_path / "scene.blend"
    if what == "a folder":
        scene.mkdir()
    monkeypatch.setattr(workstation, "up", lambda name, volume: pytest.fail("It ran."))

    status = main(["up", "--name", "bert", "--scene", str(scene)])

    captured = capsys.readouterr()
    assert status == 1
    assert captured.out == ""
    assert captured.err == (
        f"bcloud up: {scene} is not a file on this machine, so there is no scene "
        "to open. No workstation was started.\n"
    )


@dataclass(frozen=True)
class VolumeOnThisMachine(ModalVolumeStorage):
    folder: LocalFolderStorage
    renamed: list[tuple[str, str]] = field(default_factory=list)

    def list(self, prefix: str = "") -> Sequence[StoredObject]:
        return self.folder.list(prefix)

    def get(self, key: str) -> bytes:
        return self.folder.get(key)

    def rename(self, source: str, destination: str) -> None:
        self.renamed.append((source, destination))
        self.folder.rename(source, destination)

    def delete(self, key: str) -> None:
        self.folder.delete(key)


@dataclass(frozen=True)
class ShowsNamesBeforeBytes(VolumeOnThisMachine):
    """A Volume as readers outside Modal found it while a container had not committed.

    What the sandbox wrote is listed by its name and size, and reads as zeros of
    that size until the bytes are there. Here they arrive after some reads of the
    manifest, or never.
    """

    reads_until_the_bytes: int = 0
    did: list[str] = field(default_factory=list)
    not_whole: Callable[[bytes], bytes] = lambda data: bytes(len(data))
    listed_with_the_bytes: str = "no file"

    def has_the_bytes(self) -> bool:
        return self.did.count("read manifest.json") > self.reads_until_the_bytes

    def list(self, prefix: str = "") -> Sequence[StoredObject]:
        return [
            found
            for found in super().list(prefix)
            if self.has_the_bytes()
            or not found.key.endswith(self.listed_with_the_bytes)
        ]

    def get(self, key: str) -> bytes:
        self.did.append(f"read {key.rpartition('/')[2]}")
        data = super().get(key)
        return data if self.has_the_bytes() else self.not_whole(data)

    def rename(self, source: str, destination: str) -> None:
        self.did.append(f"moved {source.rpartition('/')[2]}")
        super().rename(source, destination)


class TakesNoManifest(VolumeOnThisMachine):
    def rename(self, source: str, destination: str) -> None:
        if destination.endswith("/manifest.json"):
            raise OSError("The volume is full.")
        super().rename(source, destination)


def session_of_the_sandbox(folder: Path, volume: str | None) -> None:
    Path(workstation_blender.SANDBOX.session_file).write_text(
        json.dumps({"volume": volume})
    )


@pytest.fixture
def volume(
    sandbox: SandboxOnThisMachine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> VolumeOnThisMachine:
    root = tmp_path / "volume"
    mounted = root / "workstations" / "bert"
    mounted.mkdir(parents=True)
    session = tmp_path / "session"
    session.mkdir()
    machine = replace(SANDBOX, session=str(session), storage=str(mounted))
    monkeypatch.setattr(workstation_blender, "SANDBOX", machine)
    session_of_the_sandbox(session, "scenes")
    return VolumeOnThisMachine("scenes", LocalFolderStorage(root))


def keys_of(storage: VolumeOnThisMachine) -> list[str]:
    return [found.key for found in storage.list()]


def test_side_in_the_workstation_writes_plain_files_into_the_mounted_folder(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source"
    source.write_bytes(b"a scene")
    mounted = in_workstation.MountedFolder(tmp_path / "mounted")

    mounted.put("snapshots/abc/manifest.json", b"{}")
    mounted.put_file("snapshots/abc/scene.blend", source)

    assert {
        path.relative_to(mounted.folder).as_posix(): path.read_bytes()
        for path in mounted.folder.rglob("*")
        if path.is_file()
    } == {"snapshots/abc/manifest.json": b"{}", "snapshots/abc/scene.blend": b"a scene"}


@pytest.mark.parametrize("key", ["../outside", "/etc/outside", "snapshots/../../x", ""])
def test_side_in_the_workstation_writes_nothing_outside_the_mounted_folder(
    tmp_path: Path, key: str
) -> None:
    mounted = in_workstation.MountedFolder(tmp_path / "mounted")

    with pytest.raises(InvalidKeyError):
        mounted.put(key, b"")
    with pytest.raises(InvalidKeyError):
        mounted.put_file(key, tmp_path)

    assert list(tmp_path.iterdir()) == []


def test_snapshot_of_a_workstation_is_saved_in_its_sandbox_and_then_put_where_jobs_look(
    sandbox: SandboxOnThisMachine, volume: VolumeOnThisMachine
) -> None:
    manifest = WorkstationBlender("bert").save_snapshot(volume)

    saved = f"snapshots/{manifest.snapshot_id}"
    assert keys_of(volume) == [f"{saved}/manifest.json", f"{saved}/scene.blend"]
    assert read_manifest(volume, manifest.snapshot_id) == manifest
    assert [file.path for file in manifest.files] == ["scene.blend"]
    assert len(volume.get(f"{saved}/scene.blend")) == manifest.files[0].size
    assert volume.renamed == [
        (f"workstations/bert/{saved}/scene.blend", f"{saved}/scene.blend"),
        (f"workstations/bert/{saved}/manifest.json", f"{saved}/manifest.json"),
    ]


def test_snapshot_of_a_workstation_is_moved_only_once_the_volume_has_its_bytes(
    sandbox: SandboxOnThisMachine,
    volume: VolumeOnThisMachine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(workstation_blender, "LOOK_AGAIN_SECONDS", 0.01)
    shows_names_first = ShowsNamesBeforeBytes(
        volume.volume, volume.folder, reads_until_the_bytes=3
    )

    manifest = WorkstationBlender("bert").save_snapshot(shows_names_first)

    saved = f"snapshots/{manifest.snapshot_id}"
    assert shows_names_first.did == [
        *["read manifest.json"] * 4,
        "moved scene.blend",
        "moved manifest.json",
    ]
    assert keys_of(volume) == [f"{saved}/manifest.json", f"{saved}/scene.blend"]
    assert read_manifest(volume, manifest.snapshot_id) == manifest


def test_manifest_that_reads_as_another_than_the_workstation_wrote_is_waited_out(
    sandbox: SandboxOnThisMachine,
    volume: VolumeOnThisMachine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(workstation_blender, "LOOK_AGAIN_SECONDS", 0.01)

    def of_another_snapshot(data: bytes) -> bytes:
        return replace(Manifest.from_json(data), scene="Another").to_json().encode()

    shows_another_first = ShowsNamesBeforeBytes(
        volume.volume,
        volume.folder,
        reads_until_the_bytes=2,
        not_whole=of_another_snapshot,
    )

    manifest = WorkstationBlender("bert").save_snapshot(shows_another_first)

    assert shows_another_first.did == [
        *["read manifest.json"] * 3,
        "moved scene.blend",
        "moved manifest.json",
    ]
    assert read_manifest(volume, manifest.snapshot_id) == manifest


def test_file_that_is_listed_only_once_the_bytes_are_there_is_moved_too(
    sandbox: SandboxOnThisMachine,
    volume: VolumeOnThisMachine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(workstation_blender, "LOOK_AGAIN_SECONDS", 0.01)
    lists_the_scene_late = ShowsNamesBeforeBytes(
        volume.volume,
        volume.folder,
        reads_until_the_bytes=2,
        listed_with_the_bytes="scene.blend",
    )

    manifest = WorkstationBlender("bert").save_snapshot(lists_the_scene_late)

    saved = f"snapshots/{manifest.snapshot_id}"
    assert keys_of(volume) == [f"{saved}/manifest.json", f"{saved}/scene.blend"]


def test_snapshot_whose_bytes_never_reach_the_volume_is_not_saved_and_leaves_nothing(
    sandbox: SandboxOnThisMachine,
    volume: VolumeOnThisMachine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(workstation_blender, "LOOK_AGAIN_SECONDS", 0.01)
    monkeypatch.setattr(workstation_blender, "BYTES_SECONDS", 0.1)
    never_has_them = ShowsNamesBeforeBytes(
        volume.volume, volume.folder, reads_until_the_bytes=10**6
    )

    with pytest.raises(SnapshotError) as failed:
        WorkstationBlender("bert").save_snapshot(never_has_them)

    assert str(failed.value) == (
        "Workstation bert wrote the snapshot, and after 0.1 seconds the Volume "
        "still did not hold its bytes: the manifest does not read as the "
        "workstation wrote it. No snapshot was saved. Saving again is safe: it "
        "makes a new snapshot."
    )
    assert set(never_has_them.did) == {"read manifest.json"}
    assert keys_of(volume) == []


def test_snapshot_of_a_workstation_that_cannot_be_put_where_jobs_look_leaves_nothing(
    sandbox: SandboxOnThisMachine, volume: VolumeOnThisMachine
) -> None:
    takes_no_manifest = TakesNoManifest(volume.volume, volume.folder)

    with pytest.raises(OSError, match="The volume is full"):
        WorkstationBlender("bert").save_snapshot(takes_no_manifest)

    assert keys_of(volume) == []


def test_snapshot_of_a_workstation_is_asked_of_the_side_in_its_sandbox(
    sandbox: SandboxOnThisMachine, volume: VolumeOnThisMachine
) -> None:
    WorkstationBlender("bert").save_snapshot(
        volume, project=Path("/work/launch film"), force=True
    )

    [(command, options)] = sandbox.asked
    assert command == ("python", "-m", "blendercloud.in_workstation", "snapshot")
    assert options == {"workdir": "/root", "env": {PORT_VARIABLE: "9876"}}
    machine = workstation_blender.SANDBOX
    assert json.loads(sandbox.processes[0].stdin.written) == {
        "volume": "scenes",
        "session_file": machine.session_file,
        "folder": machine.storage,
        "project": "/work/launch film",
        "force": True,
    }
    assert (SANDBOX.storage, SANDBOX.session_file) == (
        "/mnt/blendercloud",
        "/run/blendercloud/session.json",
    )


def test_snapshot_holds_the_scene_as_it_is_open_in_the_workstation(
    sandbox: SandboxOnThisMachine,
    volume: VolumeOnThisMachine,
    windowed_blender_on_its_port: LiveBlender,
) -> None:
    windowed_blender_on_its_port.run(SET_THE_RANGE.format(start=3, end=14))

    manifest = WorkstationBlender("bert").save_snapshot(volume)

    assert (manifest.frame_start, manifest.frame_end) == (3, 14)
    assert manifest.source is None


def test_workstation_that_mounts_another_volume_saves_nothing_and_names_both(
    sandbox: SandboxOnThisMachine, volume: VolumeOnThisMachine
) -> None:
    other = VolumeOnThisMachine("other", volume.folder)

    with pytest.raises(SnapshotError) as failure:
        WorkstationBlender("bert").save_snapshot(other)

    assert str(failure.value) == (
        "Workstation bert saves its snapshots in modal://scenes, and this command "
        "stores in modal://other. Set BLENDERCLOUD_STORAGE to modal://scenes."
    )
    assert keys_of(volume) == []
    assert not list(Path(workstation_blender.SANDBOX.storage).iterdir())


def test_workstation_that_was_started_without_a_volume_says_how_to_get_one(
    sandbox: SandboxOnThisMachine, volume: VolumeOnThisMachine, tmp_path: Path
) -> None:
    session_of_the_sandbox(tmp_path / "session", None)

    with pytest.raises(SnapshotError) as failure:
        WorkstationBlender("bert").save_snapshot(volume)

    assert str(failure.value) == (
        "Workstation bert was started without a storage in a Modal Volume, so it "
        "has nowhere to save a snapshot. Stop it with `bcloud down --name bert` "
        "and start it again with BLENDERCLOUD_STORAGE=modal://scenes. What is "
        "open in it is lost by that."
    )
    assert keys_of(volume) == []


def test_snapshot_of_a_workstation_goes_into_no_storage_but_a_modal_volume(
    sandbox: SandboxOnThisMachine, tmp_path: Path
) -> None:
    with pytest.raises(SnapshotError) as failure:
        WorkstationBlender("bert").save_snapshot(LocalFolderStorage(tmp_path))

    assert str(failure.value) == (
        "A snapshot of workstation bert is saved in a Modal Volume, which the "
        "workstation mounts. Set BLENDERCLOUD_STORAGE to modal://<volume> for "
        "`bcloud up` and for this command."
    )
    assert sandbox.asked == []


def test_scene_of_a_workstation_that_is_not_ready_saves_nothing_unless_forced(
    sandbox: SandboxOnThisMachine,
    volume: VolumeOnThisMachine,
    windowed_blender_on_its_port: LiveBlender,
    tmp_path: Path,
) -> None:
    gone = tmp_path / "gone.png"
    windowed_blender_on_its_port.run(USE_AN_IMAGE.format(path=str(gone)))
    finding = Finding(
        severity="error",
        check="missing_file",
        message=f"Files the scene uses are missing: {gone}.",
    )
    try:
        with pytest.raises(PreflightError) as refused:
            WorkstationBlender("bert").save_snapshot(volume)
        kept = keys_of(volume)
        manifest = WorkstationBlender("bert").save_snapshot(volume, force=True)
    finally:
        windowed_blender_on_its_port.run(DROP_THE_IMAGE)

    assert refused.value.findings == (finding,)
    assert kept == []
    assert manifest.findings == (finding,)
    assert read_manifest(volume, manifest.snapshot_id) == manifest


def test_snapshot_says_when_the_blender_of_the_workstation_does_not_listen(
    sandbox: SandboxOnThisMachine, volume: VolumeOnThisMachine, unused_port: int
) -> None:
    sandbox.port = unused_port

    with pytest.raises(BlenderUnreachableError) as failure:
        WorkstationBlender("bert").save_snapshot(volume)

    assert str(failure.value).startswith(
        f"In workstation bert: No Blender is listening on 127.0.0.1:{unused_port}"
    )
    assert keys_of(volume) == []


def test_snapshot_operation_takes_the_scene_of_the_named_workstation(
    sandbox: SandboxOnThisMachine,
    volume: VolumeOnThisMachine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(WORKSTATION_VARIABLE, "bert")

    saved = operations.snapshot(volume)

    assert keys_of(volume) == [
        f"snapshots/{saved['snapshot_id']}/manifest.json",
        f"snapshots/{saved['snapshot_id']}/scene.blend",
    ]
    assert [command[3] for command, _ in sandbox.asked] == ["snapshot"]


def test_snapshot_command_prints_the_snapshot_of_the_workstation(
    sandbox: SandboxOnThisMachine,
    volume: VolumeOnThisMachine,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(WORKSTATION_VARIABLE, "bert")
    monkeypatch.setattr(cli, "chosen_storage", lambda setting: volume)

    status = main(["snapshot"])

    assert status == 0
    printed = json.loads(capsys.readouterr().out)
    assert read_manifest(volume, printed["snapshot_id"]).engine == printed["engine"]


def test_snapshot_command_says_on_one_line_what_went_wrong_in_the_workstation(
    sandbox: SandboxOnThisMachine,
    volume: VolumeOnThisMachine,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(WORKSTATION_VARIABLE, "bert")
    monkeypatch.setattr(cli, "chosen_storage", lambda setting: volume)
    monkeypatch.setattr(workstation_blender, "PYTHON", "false")

    status = main(["snapshot"])

    captured = capsys.readouterr()
    assert status == 1
    assert captured.out == ""
    assert captured.err == "bcloud snapshot: Workstation bert could not snapshot: \n"


def test_save_snapshot_of_the_server_tells_what_the_check_in_the_workstation_found(
    sandbox: SandboxOnThisMachine,
    volume: VolumeOnThisMachine,
    windowed_blender_on_its_port: LiveBlender,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(WORKSTATION_VARIABLE, "bert")
    monkeypatch.setattr(mcp_server, "chosen_storage", lambda: volume)
    windowed_blender_on_its_port.run(USE_AN_IMAGE.format(path=str(tmp_path / "x.png")))

    try:
        with pytest.raises(ToolError) as failure:
            asyncio.run(mcp_server.server.call_tool("save_snapshot", {}))
    finally:
        windowed_blender_on_its_port.run(DROP_THE_IMAGE)

    assert f"Files the scene uses are missing: {tmp_path / 'x.png'}." in str(
        failure.value
    )
    assert keys_of(volume) == []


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
def test_blender_of_a_workstation_on_modal_opens_a_scene_takes_python_shows_and_saves(
    test_app: str, modal_volume_storage: ModalVolumeStorage, scene_with_a_monkey: Path
) -> None:
    storage = modal_volume_storage
    started = workstation.up(
        "bert", test_app, **SMALL, idle=timedelta(minutes=2), volume=storage.volume
    )
    blender = WorkstationBlender("bert", test_app)

    opened = blender.open_scene(scene_with_a_monkey)
    objects = blender.run(OBJECTS_AND_FILE)
    blender.run(DROP_THE_IMAGE_FROM_BESIDE_THE_SCENE)
    moved = blender.run(MOVE_THE_CUBE)
    seen = look("viewport", blender)
    manifest = blender.save_snapshot(storage)

    assert started["storage"] == f"modal://{storage.volume}"
    assert opened == {
        "file": "/root/scenes/monkey.blend",
        "engine": "CYCLES",
        "frame_start": 3,
        "frame_end": 8,
        "resolution": [320, 180],
        "missing_files": ["/root/scenes/wood.png"],
    }
    assert objects == {
        "objects": ["Camera", "Cube", "Light", "Suzanne"],
        "file": "/root/scenes/monkey.blend",
    }
    assert (manifest.frame_start, manifest.frame_end) == (3, 8)
    assert moved == {"z": 2.5}
    assert seen.image.startswith(JPEG_MAGIC)
    saved = f"snapshots/{manifest.snapshot_id}"
    assert [found.key for found in storage.list()] == [
        f"{saved}/manifest.json",
        f"{saved}/scene.blend",
    ]
    assert read_manifest(storage, manifest.snapshot_id) == manifest
    with pytest.raises(SnapshotError, match="saves its snapshots in modal://"):
        blender.save_snapshot(ModalVolumeStorage("another-volume"))
    with pytest.raises(BlenderError, match="ZeroDivisionError"):
        blender.run("1 / 0")
    assert workstation.down("bert", test_app)["state"] == "stopped"
    with pytest.raises(BlenderUnreachableError, match="No workstation named bert"):
        blender.run("result = {}")
