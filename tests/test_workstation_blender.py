import asyncio
import itertools
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from datetime import timedelta
from pathlib import Path, PurePosixPath
from typing import Any

import modal
import pytest
from mcp.server.fastmcp.exceptions import ToolError
from modal.exception import AuthError, NotFoundError

from berd import (
    cli,
    in_workstation,
    mcp_server,
    operations,
    scene_files,
    workstation,
    workstation_blender,
)
from berd.cli import main
from berd.core.job import Chunk, JobSpec, frame_key, spec_key
from berd.core.live_blender import (
    PORT_VARIABLE,
    BlenderError,
    BlenderUnreachableError,
    LiveBlender,
)
from berd.core.local_storage import LocalFolderStorage
from berd.core.look import look
from berd.core.modal_storage import ModalVolumeStorage
from berd.core.snapshot import (
    Finding,
    PreflightError,
    SnapshotError,
    read_manifest,
)
from berd.core.storage import InvalidKeyError, StoredObject
from berd.scene_files import (
    Folder,
    Sent,
    Where,
    not_sent,
    on_this_machine,
    path_in,
    to_send,
)
from berd.worker.render_chunk import RENDER_SCRIPT, render_chunk
from berd.workstation import (
    APP_NAME,
    SANDBOX,
    WORKSTATION_VARIABLE,
    WorkstationError,
)
from berd.workstation_blender import (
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
DROP_THE_IMAGES_THAT_ARE_NOT_THERE = """
import bpy

for name in ("gone", "outside.png"):
    bpy.data.images.remove(bpy.data.images[name])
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
USE_FILES = """
import sys

import bpy

for path in sys.argv[sys.argv.index("--") + 1 :]:
    image = bpy.data.images.new(path, 4, 4)
    image.source = "FILE"
    image.filepath = path
    image.use_fake_user = True
bpy.ops.wm.save_mainfile()
"""
JOB_ID = "5c07d2e9a1b4"
PLATES = [f"plates/screen_{frame:04d}.png" for frame in (1, 2, 3, 4)]
FILES_OF_THE_FILM = [
    "library/props.blend",
    "library/textures/metal.png",
    *PLATES,
    "textures/wood.png",
]
SMALL = {"cpu": 0.5, "memory": 2048}
PATIENCE = 0.3
HANG_SECONDS = 20
LOOKUP_OF_THE_WORKSTATION = "lookup of the workstation"
START_OF_THE_COMMAND = "start of the command"
OUTPUT_OF_THE_COMMAND = "output of the command"
COPY_OF_THE_FILE = "copy of the file"
NO_ANSWER = "Modal did not answer within 0.3 seconds when"
UNLESS_A_PROJECT_IS_NAMED = (
    "unless the folder of the project is named: --project of `berd up`, project "
    "of the tool start_workstation."
)


def asked_in_the_workstation(port: int, code: str) -> dict[str, Any]:
    completed = subprocess.run(
        [sys.executable, "-m", "berd.in_workstation", "run"],
        input=code,
        cwd=SOURCE,
        env={**os.environ, PORT_VARIABLE: str(port)},
        capture_output=True,
        text=True,
        timeout=PROGRAM_SECONDS,
    )
    assert completed.returncode == 0
    return json.loads(completed.stdout)


LONG_AGO = 1_000_000_000


def marked_long_ago(tmp_path: Path) -> Path:
    marker = tmp_path / "used"
    marker.touch()
    os.utime(marker, (LONG_AGO, LONG_AGO))
    return marker


def test_command_run_in_a_workstation_that_watches_its_use_marks_it_as_used(
    blender_on_its_port: LiveBlender, tmp_path: Path
) -> None:
    marker = marked_long_ago(tmp_path)
    before = time.time()

    completed = subprocess.run(
        [sys.executable, "-m", "berd.in_workstation", "run"],
        input="result = {}",
        cwd=SOURCE,
        env={
            **os.environ,
            PORT_VARIABLE: str(blender_on_its_port.port),
            in_workstation.USED_VARIABLE: str(marker),
        },
        capture_output=True,
        text=True,
        timeout=PROGRAM_SECONDS,
    )

    assert json.loads(completed.stdout) == {"status": "ok", "result": {}}
    assert marker.stat().st_mtime >= before - 1


def test_command_that_runs_long_in_a_workstation_keeps_marking_it_as_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = marked_long_ago(tmp_path)
    monkeypatch.setenv(in_workstation.USED_VARIABLE, str(marker))

    in_workstation.mark_the_workstation_as_used(every=0.05)

    for _ in range(3):
        os.utime(marker, (LONG_AGO, LONG_AGO))
        deadline = time.monotonic() + PROGRAM_SECONDS
        while marker.stat().st_mtime == LONG_AGO:
            assert time.monotonic() < deadline
            time.sleep(0.01)


def test_command_in_a_workstation_that_watches_no_use_makes_no_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(in_workstation.USED_VARIABLE, str(tmp_path / "used"))
    in_workstation.mark_the_workstation_as_used()
    monkeypatch.delenv(in_workstation.USED_VARIABLE)
    in_workstation.mark_the_workstation_as_used()

    assert list(tmp_path.iterdir()) == []
    assert in_workstation.USED_VARIABLE == "BERD_WORKSTATION_USED"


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
        f"berd snapshot: {ASKED_OF_A_WORKSTATION['save_snapshot'][1]}\n"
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
    assert command == ("python", "-m", "berd.in_workstation", "run")
    assert options == {
        "workdir": "/root",
        "env": {
            PORT_VARIABLE: "9876",
            in_workstation.USED_VARIABLE: workstation_blender.SANDBOX.used_marker,
        },
    }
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
        "Start it with `berd up --name agent-1`."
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
        == "/root/berd/blender_scripts/warm_gpu.py"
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


@dataclass
class Looked:
    runs: bool = True
    refuses: Exception | None = None
    never_answers: threading.Event | None = None
    lookups: list[tuple[str, str]] = field(default_factory=list)

    def running(self, app: str, name: str) -> object | None:
        self.lookups.append((app, name))
        if self.never_answers is not None:
            self.never_answers.wait(HANG_SECONDS)
        if self.refuses is not None:
            raise self.refuses
        return object() if self.runs else None


@pytest.fixture
def machine_with_a_workstation(
    machine_name_file: Path, unused_port: int, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Looked]:
    machine_name_file.parent.mkdir(parents=True, exist_ok=True)
    machine_name_file.write_text("ws-0a1b2c3d\n")
    looked = Looked()
    monkeypatch.setattr(workstation_blender, "running", looked.running)
    monkeypatch.setattr(workstation_blender, "token_found", lambda: True)
    monkeypatch.setenv(PORT_VARIABLE, str(unused_port))
    monkeypatch.delenv(WORKSTATION_VARIABLE, raising=False)
    yield looked
    if looked.never_answers is not None:
        looked.never_answers.set()


def test_blender_that_listens_on_the_machine_wins_and_no_request_goes_to_modal(
    machine_with_a_workstation: Looked, monkeypatch: pytest.MonkeyPatch
) -> None:
    with socket.create_server(("127.0.0.1", 0)) as listening:
        port = listening.getsockname()[1]
        monkeypatch.setenv(PORT_VARIABLE, str(port))

        chosen = chosen_blender()

    assert chosen == LiveBlender(port=port)
    assert machine_with_a_workstation.lookups == []


def test_without_a_blender_on_the_machine_its_own_running_workstation_is_taken(
    machine_with_a_workstation: Looked,
) -> None:
    assert chosen_blender() == WorkstationBlender("ws-0a1b2c3d", APP_NAME)
    assert machine_with_a_workstation.lookups == [(APP_NAME, "ws-0a1b2c3d")]


def test_without_a_blender_and_without_a_running_workstation_the_machine_is_asked(
    machine_with_a_workstation: Looked, unused_port: int
) -> None:
    machine_with_a_workstation.runs = False

    assert chosen_blender() == LiveBlender(port=unused_port)
    assert machine_with_a_workstation.lookups == [(APP_NAME, "ws-0a1b2c3d")]


def test_machine_without_a_modal_token_asks_modal_for_no_workstation(
    machine_with_a_workstation: Looked,
    unused_port: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(workstation_blender, "token_found", lambda: False)

    assert chosen_blender() == LiveBlender(port=unused_port)
    assert machine_with_a_workstation.lookups == []


@pytest.mark.parametrize("kept", [None, "", "not a name", "../elsewhere"])
def test_machine_that_never_named_a_workstation_asks_modal_for_none_and_names_none(
    machine_with_a_workstation: Looked,
    machine_name_file: Path,
    unused_port: int,
    kept: str | None,
) -> None:
    machine_name_file.unlink()
    if kept is not None:
        machine_name_file.write_text(kept)

    assert chosen_blender() == LiveBlender(port=unused_port)
    assert machine_with_a_workstation.lookups == []
    assert machine_name_file.exists() == (kept is not None)


def test_workstation_the_setting_names_is_taken_without_a_look_at_the_machine(
    machine_with_a_workstation: Looked, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(WORKSTATION_VARIABLE, "of-the-setting")
    monkeypatch.setattr(
        LiveBlender, "listens", lambda blender: pytest.fail("It looked.")
    )

    assert chosen_blender() == WorkstationBlender("of-the-setting", APP_NAME)
    assert machine_with_a_workstation.lookups == []


def test_token_that_modal_refuses_leaves_the_blender_of_the_machine(
    machine_with_a_workstation: Looked, unused_port: int
) -> None:
    machine_with_a_workstation.refuses = AuthError("Token ID is malformed.")

    assert chosen_blender() == LiveBlender(port=unused_port)


def test_modal_that_never_answers_about_the_workstation_fails_in_time_with_one_line(
    machine_with_a_workstation: Looked, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine_with_a_workstation.never_answers = threading.Event()
    monkeypatch.setattr(workstation_blender, "ANSWER_SECONDS", PATIENCE)
    began = time.monotonic()

    with pytest.raises(WorkstationError) as failure:
        chosen_blender()

    assert time.monotonic() - began < HANG_SECONDS / 2
    assert str(failure.value) == (
        f"{NO_ANSWER} workstation ws-0a1b2c3d of this machine was looked for. "
        "Try again."
    )


@pytest.fixture
def workstation_of_this_machine_runs(
    sandbox: SandboxOnThisMachine,
    machine_name_file: Path,
    unused_port: int,
    monkeypatch: pytest.MonkeyPatch,
) -> SandboxOnThisMachine:
    machine_name_file.parent.mkdir(parents=True, exist_ok=True)
    machine_name_file.write_text("bert\n")
    monkeypatch.setattr(workstation_blender, "token_found", lambda: True)
    monkeypatch.setenv(PORT_VARIABLE, str(unused_port))
    monkeypatch.delenv(WORKSTATION_VARIABLE, raising=False)
    sandbox.port = unused_port
    return sandbox


def test_tool_of_a_server_that_was_started_again_finds_the_workstation_by_itself(
    workstation_of_this_machine_runs: SandboxOnThisMachine,
    windowed_blender_on_its_port: LiveBlender,
) -> None:
    workstation_of_this_machine_runs.port = windowed_blender_on_its_port.port
    assert workstation_blender.workstation_of_this_process() is None

    [content] = asyncio.run(
        mcp_server.server.call_tool("run_python", {"code": MOVE_THE_CUBE})
    )

    assert json.loads(content.text) == {"result": {"z": 2.5}}
    assert [command[0] for command, _ in workstation_of_this_machine_runs.asked] == [
        "python"
    ]


@pytest.mark.parametrize(
    "command", [["python", "-c", MOVE_THE_CUBE], ["look", "--mode", "viewport"]]
)
def test_command_in_a_shell_finds_the_workstation_of_this_machine_by_itself(
    workstation_of_this_machine_runs: SandboxOnThisMachine,
    windowed_blender_on_its_port: LiveBlender,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: list[str],
) -> None:
    workstation_of_this_machine_runs.port = windowed_blender_on_its_port.port
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    status = main(command)

    printed = json.loads(capsys.readouterr().out)
    assert status == 0
    assert list(printed) in (["result"], ["image", "mode", "seconds"])
    assert workstation_of_this_machine_runs.asked[0][0][:3] == (
        "python",
        "-m",
        "berd.in_workstation",
    )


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
    folders = itertools.count(1)
    monkeypatch.setattr(
        workstation_blender.secrets,
        "token_hex",
        lambda size: f"{next(folders):0{2 * size}x}",
    )
    return here


def folder_there(number: int = 1) -> str:
    return f"{workstation_blender.SANDBOX.scenes}/{number:08x}"


def sent_to(sandbox: SandboxOnThisMachine, source: Path, number: int = 1) -> list[str]:
    assert all(here.is_relative_to(source) for here, _ in sandbox.filesystem.copied)
    return [
        f"{here.relative_to(source).as_posix()} -> {PurePosixPath(there).relative_to(folder_there(number))}"
        for here, there in sandbox.filesystem.copied
    ]


def test_scene_file_is_copied_into_a_folder_of_its_own_in_the_workstation_and_opened(
    sandbox_for_scenes: SandboxOnThisMachine, scene_with_a_monkey: Path
) -> None:
    there = f"{folder_there()}/monkey.blend"

    opened = WorkstationBlender("bert").open_scene(scene_with_a_monkey)

    assert sandbox_for_scenes.filesystem.copied[0] == (scene_with_a_monkey, there)
    assert Path(there).read_bytes() == scene_with_a_monkey.read_bytes()
    assert opened == {
        "file": there,
        "engine": "CYCLES",
        "frame_start": 3,
        "frame_end": 8,
        "resolution": [320, 180],
        "missing_files": [],
        "files_sent": 1,
        "not_sent": [],
    }
    assert WorkstationBlender("bert").run(OBJECTS_AND_FILE) == {
        "objects": ["Camera", "Cube", "Light", "Suzanne"],
        "file": there,
    }
    assert SANDBOX.scenes == "/root/scenes"


def test_scene_opened_in_the_workstation_runs_none_of_its_scripts_though_its_blender_would(
    listening_blender_told_to_run_scripts: LiveBlender,
    scene_with_scripts: Path,
    scripts_that_ran: Callable[[], set[str]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    here = SandboxOnThisMachine(listening_blender_told_to_run_scripts.port)
    monkeypatch.setattr(workstation_blender, "running", lambda app, name: here)
    machine = replace(SANDBOX, scenes=str(tmp_path / "scenes of the workstation"))
    monkeypatch.setattr(workstation_blender, "SANDBOX", machine)

    opened = WorkstationBlender("bert").open_scene(scene_with_scripts)
    WorkstationBlender("bert").run("import bpy\nbpy.ops.render.render()\n")

    assert (opened["engine"], opened["missing_files"]) == ("CYCLES", [])
    assert scripts_that_ran() == set()


def test_file_from_beside_the_scene_is_sent_after_it_and_a_packed_one_is_not(
    sandbox_for_scenes: SandboxOnThisMachine, scene_with_a_monkey: Path
) -> None:
    WorkstationBlender("bert").open_scene(scene_with_a_monkey)

    assert sent_to(sandbox_for_scenes, scene_with_a_monkey.parent) == [
        "monkey.blend -> monkey.blend",
        "wood.png -> wood.png",
    ]
    assert Path(folder_there(), "wood.png").read_bytes() == (
        scene_with_a_monkey.with_name("wood.png").read_bytes()
    )


def test_each_scene_gets_a_folder_of_its_own_and_leaves_the_one_before_as_it_is(
    sandbox_for_scenes: SandboxOnThisMachine,
    scene_with_a_monkey: Path,
    scene_with_files: Path,
) -> None:
    first = WorkstationBlender("bert").open_scene(scene_with_a_monkey)
    files_of_the_first = sorted(Path(folder_there(1)).rglob("*"))

    second = WorkstationBlender("bert").open_scene(scene_with_files)

    assert first["file"] == f"{folder_there(1)}/monkey.blend"
    assert second["file"] == f"{folder_there(2)}/launch.blend"
    assert sorted(Path(folder_there(1)).rglob("*")) == files_of_the_first
    assert not Path(folder_there(2), "wood.png").exists()


def test_scene_is_opened_again_with_the_files_it_named_until_it_names_no_more_it_can_get(
    sandbox_for_scenes: SandboxOnThisMachine, scene_with_files: Path
) -> None:
    opened = WorkstationBlender("bert").open_scene(scene_with_files)

    assert sent_to(sandbox_for_scenes, scene_with_files.parent) == [
        "launch.blend -> launch.blend",
        "library/props.blend -> library/props.blend",
        "textures/wood.png -> textures/wood.png",
        "library/textures/metal.png -> library/textures/metal.png",
    ]
    assert opened["files_sent"] == 3
    assert opened["missing_files"] == [
        f"{folder_there()}/../outside.png",
        f"{folder_there()}/textures/gone.png",
    ]
    assert opened["not_sent"] == [
        f"Outside the folder of the scene, and so not sent: {folder_there()}/"
        "../outside.png. Only files in the folder the scene is in, and in folders "
        f"below it, are sent, {UNLESS_A_PROJECT_IS_NAMED}"
    ]
    assert WorkstationBlender("bert").run(OBJECTS_AND_FILE)["objects"] == [
        "Camera",
        "Cube",
        "Light",
        "Prop",
    ]
    assert scene_with_files.parent.with_name("outside.png").is_file()


def test_file_that_is_in_the_workstation_where_the_scene_looks_is_not_sent(
    sandbox_for_scenes: SandboxOnThisMachine, scene_with_a_monkey: Path
) -> None:
    Path(folder_there()).mkdir(parents=True)
    shutil.copyfile(
        scene_with_a_monkey.with_name("wood.png"), Path(folder_there(), "wood.png")
    )

    opened = WorkstationBlender("bert").open_scene(scene_with_a_monkey)

    assert (opened["missing_files"], opened["files_sent"]) == ([], 0)
    assert sent_to(sandbox_for_scenes, scene_with_a_monkey.parent) == [
        "monkey.blend -> monkey.blend"
    ]


def test_files_that_are_too_many_bytes_together_stay_missing_and_the_answer_names_them(
    sandbox_for_scenes: SandboxOnThisMachine,
    scene_with_files: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wood = scene_with_files.with_name("textures") / "wood.png"
    monkeypatch.setattr(scene_files, "MAX_BYTES", wood.stat().st_size)

    opened = WorkstationBlender("bert").open_scene(scene_with_files)

    assert sent_to(sandbox_for_scenes, scene_with_files.parent) == [
        "launch.blend -> launch.blend",
        "textures/wood.png -> textures/wood.png",
    ]
    assert opened["files_sent"] == 1
    assert f"{folder_there()}/library/props.blend" in opened["missing_files"]
    assert opened["not_sent"][1:] == [
        f"Beside the scene, and not sent: {folder_there()}/library/props.blend. The "
        f"files sent with a scene may be 1,000 files and {wood.stat().st_size / 2**30:g} "
        "GiB together."
    ]


def test_files_that_are_too_many_stay_missing_and_the_answer_names_them(
    sandbox_for_scenes: SandboxOnThisMachine,
    scene_with_files: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(scene_files, "MAX_FILES", 1)

    opened = WorkstationBlender("bert").open_scene(scene_with_files)

    assert sent_to(sandbox_for_scenes, scene_with_files.parent) == [
        "launch.blend -> launch.blend",
        "library/props.blend -> library/props.blend",
    ]
    assert opened["not_sent"][1:] == [
        f"Beside the scene, and not sent: {folder_there()}/library/textures/"
        f"metal.png, {folder_there()}/textures/wood.png. The files sent with a "
        "scene may be 1 files and 1 GiB together."
    ]


def test_scene_that_still_names_files_after_the_last_round_says_which_were_not_sent(
    sandbox_for_scenes: SandboxOnThisMachine,
    scene_with_files: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(scene_files, "MAX_ROUNDS", 1)

    opened = WorkstationBlender("bert").open_scene(scene_with_files)

    assert opened["files_sent"] == 2
    assert opened["not_sent"][1:] == [
        f"Beside the scene, and not sent: {folder_there()}/library/textures/"
        "metal.png. The scene was opened 1 times, each time with the files it had "
        "named, and still named more."
    ]


def test_files_that_modal_never_takes_fail_in_time_and_the_scene_stays_open_without_them(
    sandbox_for_scenes: SandboxOnThisMachine,
    scene_with_a_monkey: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    taken_after_all = threading.Event()
    copy = sandbox_for_scenes.filesystem.copy_from_local

    def never_takes_a_texture(local_path: Path, remote_path: str) -> None:
        if local_path.suffix == ".png":
            taken_after_all.wait(HANG_SECONDS)
        copy(local_path, remote_path)

    monkeypatch.setattr(
        sandbox_for_scenes.filesystem, "copy_from_local", never_takes_a_texture
    )
    monkeypatch.setattr(workstation_blender, "SCENE_SECONDS", 2.0)
    began = time.monotonic()

    with pytest.raises(WorkstationError) as failure:
        WorkstationBlender("bert").open_scene(scene_with_a_monkey)

    taken_after_all.set()
    assert time.monotonic() - began < HANG_SECONDS / 2
    assert str(failure.value) == (
        "Modal did not answer within 2 seconds when the files beside "
        f"{scene_with_a_monkey} were sent to workstation bert. The scene is open "
        "there without them. Try again."
    )
    assert WorkstationBlender("bert").run(OBJECTS_AND_FILE)["file"] == (
        f"{folder_there()}/monkey.blend"
    )


@pytest.fixture
def film(project_template: Path, tmp_path: Path) -> Path:
    return shutil.copytree(project_template, tmp_path / "film")


def there_of_the_film(names: Sequence[str] = FILES_OF_THE_FILM) -> str:
    return ", ".join(f"{folder_there()}/shots/../{name}" for name in names)


def test_scene_is_sent_with_the_files_it_uses_from_the_folder_of_its_project(
    sandbox_for_scenes: SandboxOnThisMachine, film: Path, scene_size: tuple[int, int]
) -> None:
    scene = film / "shots" / "launch.blend"

    opened = WorkstationBlender("bert").open_scene(scene, film)

    assert sent_to(sandbox_for_scenes, film) == [
        "shots/launch.blend -> shots/launch.blend",
        "library/props.blend -> library/props.blend",
        *(f"{plate} -> {plate}" for plate in PLATES),
        "textures/wood.png -> textures/wood.png",
        "library/textures/metal.png -> library/textures/metal.png",
    ]
    assert opened == {
        "file": f"{folder_there()}/shots/launch.blend",
        "engine": "CYCLES",
        "frame_start": 1,
        "frame_end": 4,
        "resolution": list(scene_size),
        "missing_files": [],
        "files_sent": 7,
        "not_sent": [],
        "project": folder_there(),
    }
    assert WorkstationBlender("bert").run(OBJECTS_AND_FILE) == {
        "objects": ["Camera", "Cube", "Light", "Plane", "Prop"],
        "file": f"{folder_there()}/shots/launch.blend",
    }
    for name in FILES_OF_THE_FILM:
        assert Path(folder_there(), name).read_bytes() == (film / name).read_bytes()


def test_file_of_a_sequence_that_is_on_neither_machine_is_named_as_missing(
    sandbox_for_scenes: SandboxOnThisMachine, film: Path
) -> None:
    (film / "plates" / "screen_0003.png").unlink()

    opened = WorkstationBlender("bert").open_scene(
        film / "shots" / "launch.blend", film
    )

    assert opened["missing_files"] == [there_of_the_film(["plates/screen_0003.png"])]
    assert (opened["files_sent"], opened["not_sent"]) == (6, [])
    assert not Path(folder_there(), "plates", "screen_0003.png").exists()
    assert Path(folder_there(), "plates", "screen_0004.png").is_file()


def test_files_of_a_sequence_in_the_folder_of_the_scene_are_sent_without_a_project(
    sandbox_for_scenes: SandboxOnThisMachine, film: Path, blender: Path
) -> None:
    scene = film / "launch.blend"
    subprocess.run(
        [
            blender,
            "--background",
            "--factory-startup",
            film / "shots" / "launch.blend",
            "--python-exit-code",
            "1",
            "--python-expr",
            f"import bpy; bpy.ops.wm.save_as_mainfile(filepath={str(scene)!r})",
        ],
        check=True,
        capture_output=True,
        timeout=PROGRAM_SECONDS,
    )

    opened = WorkstationBlender("bert").open_scene(scene)

    assert sent_to(sandbox_for_scenes, film) == [
        "launch.blend -> launch.blend",
        "library/props.blend -> library/props.blend",
        *(f"{plate} -> {plate}" for plate in PLATES),
        "textures/wood.png -> textures/wood.png",
        "library/textures/metal.png -> library/textures/metal.png",
    ]
    assert (opened["missing_files"], opened["files_sent"]) == ([], 7)
    assert "project" not in opened


def test_files_of_a_sequence_are_sent_for_the_frames_of_the_scene_and_no_others(
    sandbox_for_scenes: SandboxOnThisMachine, film: Path, blender: Path
) -> None:
    scene = film / "shots" / "launch.blend"
    shutil.copyfile(
        film / "plates" / "screen_0004.png", film / "plates" / "screen_0005.png"
    )
    subprocess.run(
        [
            blender,
            "--background",
            "--factory-startup",
            scene,
            "--python-exit-code",
            "1",
            "--python-expr",
            SET_THE_RANGE.format(start=2, end=3) + "bpy.ops.wm.save_mainfile()",
        ],
        check=True,
        capture_output=True,
        timeout=PROGRAM_SECONDS,
    )

    opened = WorkstationBlender("bert").open_scene(scene, film)

    assert (opened["missing_files"], opened["files_sent"]) == ([], 6)
    assert sorted(path.name for path in Path(folder_there(), "plates").iterdir()) == [
        "screen_0001.png",
        "screen_0002.png",
        "screen_0003.png",
    ]


def test_scene_whose_project_is_not_named_gets_the_files_of_its_own_folder_only(
    sandbox_for_scenes: SandboxOnThisMachine, film: Path
) -> None:
    scene = film / "shots" / "launch.blend"
    named = [
        f"{folder_there()}/../{name}"
        for name in ("library/props.blend", *PLATES, "textures/wood.png")
    ]

    opened = WorkstationBlender("bert").open_scene(scene)

    assert sent_to(sandbox_for_scenes, film) == ["shots/launch.blend -> launch.blend"]
    assert opened["file"] == f"{folder_there()}/launch.blend"
    assert (opened["missing_files"], opened["files_sent"]) == (named, 0)
    assert opened["not_sent"] == [
        f"Outside the folder of the scene, and so not sent: {', '.join(named)}. Only "
        "files in the folder the scene is in, and in folders below it, are sent, "
        f"{UNLESS_A_PROJECT_IS_NAMED}"
    ]
    assert "project" not in opened


def test_scene_gets_no_file_from_outside_the_folder_that_was_named_as_its_project(
    sandbox_for_scenes: SandboxOnThisMachine,
    film: Path,
    blender: Path,
    tmp_path: Path,
) -> None:
    scene = film / "shots" / "launch.blend"
    key = tmp_path / ".ssh" / "id_rsa"
    key.parent.mkdir()
    key.write_text("a key of the user")
    (film / "textures" / "link.png").symlink_to(key)
    subprocess.run(
        [
            blender,
            "--background",
            "--factory-startup",
            scene,
            "--python-exit-code",
            "1",
            "--python-expr",
            USE_FILES,
            "--",
            "//../../.ssh/id_rsa",
            "//../textures/link.png",
        ],
        check=True,
        capture_output=True,
        timeout=PROGRAM_SECONDS,
    )
    held_back = [
        f"{folder_there()}/shots/../../.ssh/id_rsa",
        f"{folder_there()}/shots/../textures/link.png",
    ]

    opened = WorkstationBlender("bert").open_scene(scene, film)

    assert opened["missing_files"] == held_back
    assert opened["files_sent"] == 7
    assert opened["not_sent"] == [
        f"Outside the project folder {film}, and so not sent: "
        f"{', '.join(held_back)}. Only files in that folder, and in folders below "
        "it, are sent."
    ]
    assert all(
        here.is_relative_to(film) for here, _ in sandbox_for_scenes.filesystem.copied
    )
    assert not any(
        path.is_file() and path.read_bytes() == key.read_bytes()
        for path in Path(workstation_blender.SANDBOX.scenes).rglob("*")
    )


def test_files_of_a_project_that_are_too_many_stay_missing_and_the_answer_names_them(
    sandbox_for_scenes: SandboxOnThisMachine,
    film: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(scene_files, "MAX_FILES", 1)

    opened = WorkstationBlender("bert").open_scene(
        film / "shots" / "launch.blend", film
    )

    assert sent_to(sandbox_for_scenes, film) == [
        "shots/launch.blend -> shots/launch.blend",
        "library/props.blend -> library/props.blend",
    ]
    assert opened["not_sent"] == [
        f"In the project folder, and not sent: {there_of_the_film(FILES_OF_THE_FILM[1:])}. "
        "The files sent with a scene may be 1 files and 1 GiB together."
    ]


def test_scene_of_a_project_that_still_names_files_after_the_last_round_says_which(
    sandbox_for_scenes: SandboxOnThisMachine,
    film: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(scene_files, "MAX_ROUNDS", 1)

    opened = WorkstationBlender("bert").open_scene(
        film / "shots" / "launch.blend", film
    )

    assert opened["files_sent"] == 6
    assert opened["not_sent"] == [
        f"In the project folder, and not sent: {there_of_the_film(['library/textures/metal.png'])}. "
        "The scene was opened 1 times, each time with the files it had named, and "
        "still named more."
    ]


def test_files_of_a_project_that_modal_never_takes_fail_in_time_with_a_line_that_names_it(
    sandbox_for_scenes: SandboxOnThisMachine,
    film: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scene = film / "shots" / "launch.blend"
    taken_after_all = threading.Event()
    copy = sandbox_for_scenes.filesystem.copy_from_local

    def never_takes_a_texture(local_path: Path, remote_path: str) -> None:
        if local_path.suffix == ".png":
            taken_after_all.wait(HANG_SECONDS)
        copy(local_path, remote_path)

    monkeypatch.setattr(
        sandbox_for_scenes.filesystem, "copy_from_local", never_takes_a_texture
    )
    monkeypatch.setattr(workstation_blender, "SCENE_SECONDS", 2.0)

    with pytest.raises(WorkstationError) as failure:
        WorkstationBlender("bert").open_scene(scene, film)

    taken_after_all.set()
    assert str(failure.value) == (
        f"Modal did not answer within 2 seconds when the files {scene} uses from "
        f"{film} were sent to workstation bert. The scene is open there without "
        "them. Try again."
    )


@pytest.mark.parametrize(
    ("project", "refusal"),
    [
        (
            "film/textures",
            "{root}/film/shots/launch.blend is not in the project folder "
            "{root}/film/textures. The project folder is the folder the scene file "
            "is in, or a folder above that one.",
        ),
        (
            "film/shots/launch.blend",
            "{root}/film/shots/launch.blend is not a folder on this machine, so it "
            "names no project.",
        ),
    ],
)
def test_scene_is_not_sent_for_a_project_folder_it_is_not_in(
    sandbox_for_scenes: SandboxOnThisMachine,
    film: Path,
    project: str,
    refusal: str,
) -> None:
    root = film.parent

    with pytest.raises(WorkstationError) as failure:
        WorkstationBlender("bert").open_scene(
            film / "shots" / "launch.blend", root / project
        )

    assert str(failure.value) == refusal.format(root=root)
    assert sandbox_for_scenes.filesystem.copied == []


def test_limits_of_the_files_sent_with_a_scene() -> None:
    assert (scene_files.MAX_FILES, scene_files.MAX_BYTES, scene_files.MAX_ROUNDS) == (
        1000,
        2**30,
        10,
    )
    assert scene_files.limit() == "1,000 files and 1 GiB"


@pytest.fixture
def folder_of_a_scene(tmp_path: Path) -> Path:
    folder = tmp_path / "project" / "shots"
    (folder / "textures").mkdir(parents=True)
    (folder / "launch.blend").write_bytes(b"a scene")
    (folder / "textures" / "wood.png").write_bytes(b"wood")
    (tmp_path / "project" / "secret.txt").write_text("not of the scene")
    return folder


@pytest.mark.parametrize(
    ("there", "where", "here"),
    [
        ("/root/scenes/ab/textures/wood.png", Where.WITHIN, "textures/wood.png"),
        (
            "/root/scenes/ab/textures/../textures/wood.png",
            Where.WITHIN,
            "textures/wood.png",
        ),
        ("/root/scenes/ab/textures/gone.png", Where.NOT_HERE, "textures/gone.png"),
        ("/root/scenes/ab/textures", Where.NOT_HERE, "textures"),
        ("/root/scenes/ab/../secret.txt", Where.OUTSIDE, ""),
        ("/root/scenes/ab/textures/../../secret.txt", Where.OUTSIDE, ""),
        ("/root/scenes/abc/textures/wood.png", Where.OUTSIDE, ""),
        ("/root/scenes/ab", Where.OUTSIDE, ""),
        ("/root/scenes", Where.OUTSIDE, ""),
        ("/etc/passwd", Where.OUTSIDE, ""),
        ("/Users/alice/textures/wood.png", Where.OUTSIDE, ""),
        ("textures/wood.png", Where.OUTSIDE, ""),
    ],
)
def test_file_the_scene_names_is_looked_for_in_the_folder_of_the_scene_and_nowhere_else(
    folder_of_a_scene: Path, there: str, where: Where, here: str
) -> None:
    folder = Folder(folder_of_a_scene, "/root/scenes/ab")

    found = on_this_machine(folder, there)

    assert found == (where, folder_of_a_scene / here)


def test_link_that_leads_out_of_the_folder_of_the_scene_is_not_followed(
    folder_of_a_scene: Path,
) -> None:
    folder = Folder(folder_of_a_scene, "/root/scenes/ab")
    (folder_of_a_scene / "textures" / "out.png").symlink_to(
        folder_of_a_scene.parent / "secret.txt"
    )
    (folder_of_a_scene / "textures" / "within.png").symlink_to(
        folder_of_a_scene / "textures" / "wood.png"
    )
    missing = [
        "/root/scenes/ab/textures/out.png",
        "/root/scenes/ab/textures/within.png",
    ]

    sending = to_send(folder, missing, Sent())

    assert sending == [
        (folder_of_a_scene / "textures" / "within.png", missing[1]),
    ]
    assert not_sent(folder, missing[:1], Sent()) == [
        "Outside the folder of the scene, and so not sent: /root/scenes/ab/textures/"
        "out.png. Only files in the folder the scene is in, and in folders below "
        f"it, are sent, {UNLESS_A_PROJECT_IS_NAMED}"
    ]


@pytest.mark.parametrize(
    ("there", "where", "here"),
    [
        (
            "/root/scenes/ab/shots/textures/wood.png",
            Where.WITHIN,
            "shots/textures/wood.png",
        ),
        ("/root/scenes/ab/shots/../secret.txt", Where.WITHIN, "secret.txt"),
        ("/root/scenes/ab/shots/../shots/../secret.txt", Where.WITHIN, "secret.txt"),
        ("/root/scenes/ab/shots/../gone.png", Where.NOT_HERE, "gone.png"),
        ("/root/scenes/ab/shots", Where.NOT_HERE, "shots"),
        ("/root/scenes/ab/shots/../../.ssh/id_rsa", Where.OUTSIDE, ""),
        ("/root/scenes/ab/shots/../../../../home/alice/.ssh/id_rsa", Where.OUTSIDE, ""),
        ("/root/scenes/ab/../.ssh/id_rsa", Where.OUTSIDE, ""),
        ("/root/scenes/abc/secret.txt", Where.OUTSIDE, ""),
        ("/root/scenes/ab", Where.OUTSIDE, ""),
        ("/root/.ssh/id_rsa", Where.OUTSIDE, ""),
        ("shots/textures/wood.png", Where.OUTSIDE, ""),
    ],
)
def test_file_the_scene_names_is_looked_for_in_the_folder_of_the_project_when_one_is_named(
    folder_of_a_scene: Path, there: str, where: Where, here: str
) -> None:
    project = folder_of_a_scene.parent
    (project.parent / ".ssh").mkdir()
    (project.parent / ".ssh" / "id_rsa").write_text("a key of the user")
    folder = Folder(project, "/root/scenes/ab", of_a_project=True)

    found = on_this_machine(folder, there)

    assert found == (where, project / here)


def test_link_that_leads_out_of_the_folder_of_the_project_is_not_followed(
    folder_of_a_scene: Path,
) -> None:
    project = folder_of_a_scene.parent
    outside = project.parent / "key"
    outside.write_text("a key of the user")
    (project / "out.png").symlink_to(outside)
    (project / "linked").symlink_to(project.parent, target_is_directory=True)
    (project / "within.png").symlink_to(project / "secret.txt")
    folder = Folder(project, "/root/scenes/ab", of_a_project=True)
    missing = [
        "/root/scenes/ab/linked/key",
        "/root/scenes/ab/out.png",
        "/root/scenes/ab/within.png",
    ]

    sending = to_send(folder, missing, Sent())

    assert sending == [(project / "within.png", missing[2])]
    assert not_sent(folder, missing[:2], Sent()) == [
        f"Outside the project folder {project}, and so not sent: /root/scenes/ab/"
        "linked/key, /root/scenes/ab/out.png. Only files in that folder, and in "
        "folders below it, are sent."
    ]


def test_file_the_scene_names_in_two_ways_is_sent_once_to_the_path_without_its_dots(
    folder_of_a_scene: Path,
) -> None:
    project = folder_of_a_scene.parent
    folder = Folder(project, "/root/scenes/ab", of_a_project=True)
    sent = Sent()
    missing = [
        "/root/scenes/ab/secret.txt",
        "/root/scenes/ab/shots/../secret.txt",
        "/root/scenes/ab/shots/../shots/textures/wood.png",
    ]

    sending = to_send(folder, missing, sent)

    assert sending == [
        (project / "secret.txt", "/root/scenes/ab/secret.txt"),
        (
            project / "shots" / "textures" / "wood.png",
            "/root/scenes/ab/shots/textures/wood.png",
        ),
    ]
    assert (sent.files, sent.bytes) == (2, len("not of the scene") + len("wood"))


@pytest.mark.parametrize(
    ("folder", "file", "path"),
    [
        ("film", "film/launch.blend", "launch.blend"),
        ("film", "film/shots/launch.blend", "shots/launch.blend"),
        ("film/shots/..", "film/shots/launch.blend", "shots/launch.blend"),
        ("film", "film/shots/../shots/launch.blend", "shots/launch.blend"),
        ("film/", "film/shots/launch.blend", "shots/launch.blend"),
        ("film/shots", "film/launch.blend", None),
        ("film", "films/launch.blend", None),
        ("film", "film/../launch.blend", None),
        ("film/textures", "film/shots/launch.blend", None),
    ],
)
def test_place_of_a_scene_in_its_project_is_its_path_below_the_folder_of_the_project(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    folder: str,
    file: str,
    path: str | None,
) -> None:
    expected = None if path is None else PurePosixPath(path)

    assert path_in(tmp_path / folder, tmp_path / file) == expected
    monkeypatch.chdir(tmp_path)
    assert path_in(Path(folder), tmp_path / file) == expected
    assert path_in(tmp_path / folder, Path(file)) == expected


def test_files_are_counted_and_taken_in_the_order_of_their_paths_while_they_fit(
    folder_of_a_scene: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = Folder(folder_of_a_scene, "/root/scenes/ab")
    for name, size in (("a.png", 6), ("b.png", 6), ("c.png", 3)):
        (folder_of_a_scene / name).write_bytes(b"x" * size)
    monkeypatch.setattr(scene_files, "MAX_BYTES", 10)
    sent = Sent()
    missing = [f"/root/scenes/ab/{name}" for name in ("c.png", "b.png", "a.png")]

    sending = to_send(folder, missing, sent)

    assert [there for _, there in sending] == [
        "/root/scenes/ab/a.png",
        "/root/scenes/ab/c.png",
    ]
    assert (sent.files, sent.bytes) == (2, 9)


@pytest.fixture
def volume_for_scenes(
    sandbox_for_scenes: SandboxOnThisMachine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> "VolumeOnThisMachine":
    root = tmp_path / "volume"
    mounted = root / "workstations" / "bert"
    mounted.mkdir(parents=True)
    session = tmp_path / "session"
    session.mkdir()
    machine = replace(
        workstation_blender.SANDBOX, session=str(session), storage=str(mounted)
    )
    monkeypatch.setattr(workstation_blender, "SANDBOX", machine)
    session_of_the_sandbox(session, "scenes")
    return VolumeOnThisMachine("scenes", LocalFolderStorage(root))


def test_snapshot_of_a_scene_that_was_sent_with_its_files_holds_those_files(
    sandbox_for_scenes: SandboxOnThisMachine,
    volume_for_scenes: "VolumeOnThisMachine",
    scene_with_files: Path,
) -> None:
    blender = WorkstationBlender("bert")
    blender.open_scene(scene_with_files)
    blender.run(DROP_THE_IMAGES_THAT_ARE_NOT_THERE)

    manifest = blender.save_snapshot(volume_for_scenes)

    saved = f"snapshots/{manifest.snapshot_id}"
    assert [found.key for found in volume_for_scenes.list()] == [
        f"{saved}/files.tar.zst",
        f"{saved}/manifest.json",
        f"{saved}/scene.blend",
    ]
    assert sorted(Path(file.path).name for file in manifest.files) == [
        "metal.png",
        "props.blend",
        "scene.blend",
        "wood.png",
    ]
    assert manifest.findings == ()


def test_job_from_a_snapshot_of_a_scene_sent_with_the_folder_of_its_project_finds_its_files(
    sandbox_for_scenes: SandboxOnThisMachine,
    volume_for_scenes: "VolumeOnThisMachine",
    film: Path,
    blender: Path,
    blender_version: str,
    read_pixels: Callable[[Path], bytes],
    tmp_path: Path,
) -> None:
    scene = film / "shots" / "launch.blend"
    frames = [1, 2, 3, 4]
    subprocess.run(
        [
            blender,
            "--background",
            "--python-exit-code",
            "1",
            "--python",
            RENDER_SCRIPT,
            "--",
            blender_version,
            scene,
            tmp_path / "on this machine",
            *map(str, frames),
        ],
        check=True,
        capture_output=True,
        timeout=PROGRAM_SECONDS,
    )
    workstation_of_bert = WorkstationBlender("bert")
    opened = workstation_of_bert.open_scene(scene, film)

    manifest = workstation_of_bert.save_snapshot(
        volume_for_scenes, project=Path(opened["project"])
    )

    shutil.rmtree(film)
    shutil.rmtree(opened["project"])
    storage = volume_for_scenes.folder
    spec = JobSpec(
        snapshot_id=manifest.snapshot_id,
        blender_version=manifest.blender_version,
        frame_start=manifest.frame_start,
        frame_end=manifest.frame_end,
        frame_rate=manifest.frame_rate,
    )
    storage.put(spec_key(JOB_ID), spec.to_json().encode())
    assert render_chunk(storage, JOB_ID, Chunk(1, 4), blender=blender) == frames
    from_the_snapshot = []
    for frame in frames:
        rendered = tmp_path / f"from the snapshot {frame}.png"
        storage.get_file(frame_key(JOB_ID, frame), rendered)
        from_the_snapshot.append(read_pixels(rendered))
    on_this_machine = [
        read_pixels(tmp_path / "on this machine" / f"{frame}.png") for frame in frames
    ]
    assert from_the_snapshot == on_this_machine
    assert len(set(on_this_machine)) == len(frames)
    assert manifest.findings == ()
    assert sorted(file.path for file in manifest.files) == sorted(
        ["scene.blend", *(f"files/00000001/{name}" for name in FILES_OF_THE_FILM)]
    )


def test_snapshot_of_a_scene_with_a_file_of_a_sequence_missing_is_refused_in_a_workstation(
    sandbox_for_scenes: SandboxOnThisMachine,
    volume_for_scenes: "VolumeOnThisMachine",
    film: Path,
) -> None:
    (film / "plates" / "screen_0003.png").unlink()
    blender = WorkstationBlender("bert")
    blender.open_scene(film / "shots" / "launch.blend", film)
    finding = Finding(
        severity="error",
        check="missing_file",
        message=(
            f"Files of the image sequence {folder_there()}/plates/screen_0001.png "
            "that the frames of the scene use are missing: "
            f"{folder_there()}/plates/screen_0003.png."
        ),
    )

    with pytest.raises(PreflightError) as refused:
        blender.save_snapshot(volume_for_scenes)

    assert refused.value.findings == (finding,)
    assert [found.key for found in volume_for_scenes.list()] == []
    assert blender.save_snapshot(volume_for_scenes, force=True).findings == (finding,)


def test_snapshot_is_refused_when_the_frames_were_made_more_after_the_scene_was_sent(
    sandbox_for_scenes: SandboxOnThisMachine,
    volume_for_scenes: "VolumeOnThisMachine",
    film: Path,
    blender: Path,
) -> None:
    scene = film / "shots" / "launch.blend"
    subprocess.run(
        [
            blender,
            "--background",
            "--factory-startup",
            scene,
            "--python-exit-code",
            "1",
            "--python-expr",
            SET_THE_RANGE.format(start=2, end=3) + "bpy.ops.wm.save_mainfile()",
        ],
        check=True,
        capture_output=True,
        timeout=PROGRAM_SECONDS,
    )
    workstation_of_bert = WorkstationBlender("bert")
    opened = workstation_of_bert.open_scene(scene, film)
    workstation_of_bert.run(SET_THE_RANGE.format(start=1, end=4))

    with pytest.raises(PreflightError) as refused:
        workstation_of_bert.save_snapshot(volume_for_scenes)

    assert opened["missing_files"] == []
    assert [finding.message for finding in refused.value.findings] == [
        f"Files of the image sequence {folder_there()}/plates/screen_0001.png that "
        "the frames of the scene use are missing: "
        f"{folder_there()}/plates/screen_0004.png."
    ]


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


def up_that_answers(started: dict[str, Any]) -> Callable[..., dict[str, Any]]:
    def up(
        name: str,
        volume: str | None,
        before_the_answer: Callable[[dict[str, Any]], dict[str, Any]],
    ) -> dict[str, Any]:
        return before_the_answer(dict(started))

    return up


def test_up_command_with_a_scene_opens_it_in_the_workstation_it_started(
    sandbox_for_scenes: SandboxOnThisMachine,
    scene_with_a_monkey: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    started = {"workstation": "bert", "state": "running"}
    monkeypatch.setattr(workstation, "up", up_that_answers(started))

    status = main(["up", "--name", "bert", "--scene", str(scene_with_a_monkey)])

    assert status == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["scene"]["file"] == f"{folder_there()}/monkey.blend"
    assert printed["scene"]["files_sent"] == 1
    assert {key: printed[key] for key in started} == started
    assert list(printed) == [*started, "scene"]


def test_up_command_with_a_scene_and_a_project_sends_the_files_of_the_project(
    sandbox_for_scenes: SandboxOnThisMachine,
    film: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    started = {"workstation": "bert", "state": "running"}
    monkeypatch.setattr(workstation, "up", up_that_answers(started))
    monkeypatch.chdir(film / "shots")

    status = main(
        ["up", "--name", "bert", "--scene", "launch.blend", "--project", ".."]
    )

    assert status == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["scene"]["file"] == f"{folder_there()}/shots/launch.blend"
    assert printed["scene"]["project"] == folder_there()
    assert (printed["scene"]["files_sent"], printed["scene"]["missing_files"]) == (
        7,
        [],
    )
    assert list(printed) == [*started, "scene"]


def test_up_command_starts_no_workstation_for_a_project_without_a_scene(
    sandbox_for_scenes: SandboxOnThisMachine,
    film: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(workstation, "up", lambda name, volume: pytest.fail("It ran."))

    status = main(["up", "--name", "bert", "--project", str(film)])

    captured = capsys.readouterr()
    assert status == 1
    assert captured.out == ""
    assert captured.err == (
        f"berd up: {film} was named as the folder of a project, and no scene file "
        "of that project to open. No workstation was started.\n"
    )


def test_up_command_starts_no_workstation_for_a_scene_outside_the_project_it_names(
    sandbox_for_scenes: SandboxOnThisMachine,
    film: Path,
    scene_with_a_monkey: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(workstation, "up", lambda name, volume: pytest.fail("It ran."))
    arguments = ["--scene", str(scene_with_a_monkey), "--project", str(film)]

    status = main(["up", "--name", "bert", *arguments])

    captured = capsys.readouterr()
    assert status == 1
    assert captured.out == ""
    assert captured.err == (
        f"berd up: {scene_with_a_monkey} is not in the project folder {film}. The "
        "project folder is the folder the scene file is in, or a folder above that "
        "one. No workstation was started.\n"
    )
    assert sandbox_for_scenes.filesystem.copied == []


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
        f"berd up: {scene} is not a file on this machine, so there is no scene "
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


SYNC_THAT_RECORDS = """#!/bin/sh
find "$1" -type f | sort > "{record}"
"""
SYNC_THAT_FAILS = """#!/bin/sh
echo "sync: error syncing '$1': Input/output error" >&2
exit 1
"""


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
    assert command == ("python", "-m", "berd.in_workstation", "snapshot")
    assert options == {
        "workdir": "/root",
        "env": {
            PORT_VARIABLE: "9876",
            in_workstation.USED_VARIABLE: workstation_blender.SANDBOX.used_marker,
        },
    }
    machine = workstation_blender.SANDBOX
    assert json.loads(sandbox.processes[0].stdin.written) == {
        "volume": "scenes",
        "session_file": machine.session_file,
        "folder": machine.storage,
        "project": "/work/launch film",
        "force": True,
    }
    assert (SANDBOX.storage, SANDBOX.session_file) == (
        "/mnt/berd",
        "/run/berd/session.json",
    )


def sync_is(program: str, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder.mkdir()
    sync = folder / "sync"
    sync.write_text(program)
    sync.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")


def test_side_in_the_workstation_syncs_the_mounted_folder_after_it_wrote_the_snapshot(
    sandbox: SandboxOnThisMachine,
    volume: VolumeOnThisMachine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    record = tmp_path / "there-at-the-sync"
    sync_is(SYNC_THAT_RECORDS.format(record=record), tmp_path / "programs", monkeypatch)

    manifest = WorkstationBlender("bert").save_snapshot(volume)

    written = f"{workstation_blender.SANDBOX.storage}/snapshots/{manifest.snapshot_id}"
    assert record.read_text().splitlines() == [
        f"{written}/manifest.json",
        f"{written}/scene.blend",
    ]


def test_snapshot_of_a_workstation_whose_sync_fails_is_not_put_where_jobs_look(
    sandbox: SandboxOnThisMachine,
    volume: VolumeOnThisMachine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sync_is(SYNC_THAT_FAILS, tmp_path / "programs", monkeypatch)

    with pytest.raises(WorkstationError, match="returned non-zero exit status 1"):
        WorkstationBlender("bert").save_snapshot(volume)

    assert [key for key in keys_of(volume) if key.startswith("snapshots/")] == []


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
        "stores in modal://other. Set BERD_STORAGE to modal://scenes."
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
        "has nowhere to save a snapshot. Stop it with `berd down --name bert` "
        "and start it again with BERD_STORAGE=modal://scenes. What is "
        "open in it is lost by that."
    )
    assert keys_of(volume) == []


def test_snapshot_of_a_workstation_goes_into_no_storage_but_a_modal_volume(
    sandbox: SandboxOnThisMachine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MODAL_TOKEN_ID", "ak-of-this-machine")
    monkeypatch.setenv("MODAL_TOKEN_SECRET", "as-of-this-machine")

    with pytest.raises(SnapshotError) as failure:
        WorkstationBlender("bert").save_snapshot(LocalFolderStorage(tmp_path))

    assert str(failure.value) == (
        "A snapshot of workstation bert is saved in a Modal Volume, which the "
        "workstation mounts. Set BERD_STORAGE to modal://<volume> for "
        "`berd up` and for this command."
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


def test_snapshot_command_in_a_shell_finds_the_workstation_of_this_machine_by_itself(
    sandbox: SandboxOnThisMachine,
    volume: VolumeOnThisMachine,
    machine_name_file: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    machine_name_file.parent.mkdir(parents=True, exist_ok=True)
    machine_name_file.write_text("bert\n")
    monkeypatch.setattr(workstation_blender, "token_found", lambda: True)
    monkeypatch.setenv(PORT_VARIABLE, "1")
    monkeypatch.delenv(WORKSTATION_VARIABLE, raising=False)
    monkeypatch.setattr(cli, "chosen_storage", lambda setting: volume)

    status = main(["snapshot"])

    assert status == 0
    printed = json.loads(capsys.readouterr().out)
    assert keys_of(volume) == [
        f"snapshots/{printed['snapshot_id']}/manifest.json",
        f"snapshots/{printed['snapshot_id']}/scene.blend",
    ]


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
    assert captured.err == "berd snapshot: Workstation bert could not snapshot: \n"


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
    name = f"berd-test-{uuid.uuid4().hex[:12]}"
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
    moved = blender.run(MOVE_THE_CUBE)
    seen = look("viewport", blender)
    manifest = blender.save_snapshot(storage)

    assert started["storage"] == f"modal://{storage.volume}"
    assert re.fullmatch(r"/root/scenes/[0-9a-f]{8}/monkey\.blend", opened["file"])
    assert opened == {
        "file": opened["file"],
        "engine": "CYCLES",
        "frame_start": 3,
        "frame_end": 8,
        "resolution": [320, 180],
        "missing_files": [],
        "files_sent": 1,
        "not_sent": [],
    }
    assert objects == {
        "objects": ["Camera", "Cube", "Light", "Suzanne"],
        "file": opened["file"],
    }
    assert (manifest.frame_start, manifest.frame_end) == (3, 8)
    assert moved == {"z": 2.5}
    assert seen.image.startswith(JPEG_MAGIC)
    saved = f"snapshots/{manifest.snapshot_id}"
    assert [found.key for found in storage.list()] == [
        f"{saved}/files.tar.zst",
        f"{saved}/manifest.json",
        f"{saved}/scene.blend",
    ]
    assert sorted(Path(file.path).name for file in manifest.files) == [
        "scene.blend",
        "wood.png",
    ]
    assert read_manifest(storage, manifest.snapshot_id) == manifest
    with pytest.raises(SnapshotError, match="saves its snapshots in modal://"):
        blender.save_snapshot(ModalVolumeStorage("another-volume"))
    with pytest.raises(BlenderError, match="ZeroDivisionError"):
        blender.run("1 / 0")
    assert workstation.down("bert", test_app)["state"] == "stopped"
    with pytest.raises(BlenderUnreachableError, match="No workstation named bert"):
        blender.run("result = {}")


@pytest.mark.modal
def test_workstation_on_modal_takes_a_scene_with_the_folder_of_its_project_and_saves_it(
    test_app: str, modal_volume_storage: ModalVolumeStorage, film: Path
) -> None:
    storage = modal_volume_storage
    workstation.up(
        "bert", test_app, **SMALL, idle=timedelta(minutes=2), volume=storage.volume
    )
    blender = WorkstationBlender("bert", test_app)

    opened = blender.open_scene(film / "shots" / "launch.blend", film)
    objects = blender.run(OBJECTS_AND_FILE)
    manifest = blender.save_snapshot(storage, project=Path(opened["project"]))

    assert re.fullmatch(r"/root/scenes/[0-9a-f]{8}", opened["project"])
    assert opened["file"] == f"{opened['project']}/shots/launch.blend"
    assert (opened["missing_files"], opened["files_sent"], opened["not_sent"]) == (
        [],
        7,
        [],
    )
    assert objects == {
        "objects": ["Camera", "Cube", "Light", "Plane", "Prop"],
        "file": opened["file"],
    }
    assert manifest.findings == ()
    assert sorted(Path(file.path).name for file in manifest.files) == [
        "metal.png",
        "props.blend",
        "scene.blend",
        "screen_0001.png",
        "screen_0002.png",
        "screen_0003.png",
        "screen_0004.png",
        "wood.png",
    ]
    assert read_manifest(storage, manifest.snapshot_id) == manifest
    assert workstation.down("bert", test_app)["state"] == "stopped"
