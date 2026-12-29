import contextlib
import fcntl
import io
import json
import logging
import os
import re
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from importlib.metadata import version
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit

import modal
import pytest
from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES
from cryptography.hazmat.primitives.ciphers import Cipher, modes
from modal.exception import (
    AlreadyExistsError,
    AuthError,
    ConflictError,
    InvalidError,
    NotFoundError,
    ResourceExhaustedError,
)

from berd import workstation, workstation_tools
from berd.backends import modal_app, modal_rate_limit
from berd.backends.chunk_start import DEFAULT_START_MINUTES
from berd.backends.modal_app import BLENDER, WORKER_PLATFORM
from berd.backends.modal_prices import (
    CORES_ABOVE_THE_REQUEST,
    GPU_SANDBOX_CPU_CORE_HOUR,
    GPU_SANDBOX_MEMORY_GIB_HOUR,
    GPU_SECOND,
    SANDBOX_CPU_CORE_HOUR,
    SANDBOX_MEMORY_GIB_HOUR,
)
from berd.cli import main
from berd.core.blender_lock import pinned_blenders
from berd.core.live_blender import LiveBlender
from berd.core.modal_sign_in import NO_TOKEN, token_found
from berd.core.storage_setting import STORAGE_VARIABLE
from berd.core.time_limit import (
    NOT_ABOUT_WORK_LEFT_BEHIND,
    SHUTDOWN_WITH_WORK_LEFT,
)
from berd.workstation import (
    APP_NAME,
    CPU_CORES,
    DEFAULT_NAME,
    GPU,
    GPU_PACKAGES,
    IDLE,
    LIFETIME,
    MEMORY_MIB,
    VIEWER_PACKAGES,
    WORKSTATION_VARIABLE,
    Machine,
    ToldOfTheWait,
    WorkstationError,
    down,
    ready_check,
    start_command,
    up,
    viewer_link,
    workstation_image,
)

pytestmark = pytest.mark.usefixtures("machine_has_a_modal_token")
PROGRAM_SECONDS = 120
WINDOW_SECONDS = 120
ENDS_WITHIN = timedelta(seconds=WINDOW_SECONDS)
DISPLAYS = range(60, 99)
TAKEN_BY_A_TEST = str(Path(tempfile.gettempdir()) / "berd-test-display-{number}")
PACKAGE = Path(workstation.__file__).parent
URL = "https://a-ta-01-6p3fp-nrgpa.w.modal.host"
TOKEN = "header.payload.signature-of_the.token"
SESSION = {
    "control": "c0ntRoL1",
    "watch": "wAtch0n2",
    "ends_at": 1795810517,
    "idle_seconds": 600,
    "volume": None,
    "cpu": 2.0,
    "memory_mib": 4096,
}
RECORDS_ITS_ARGUMENTS = """#!/bin/sh
printf '%s\\n' "$@" > "$0.arguments"
exit {status}
"""
RUNS_WHAT_FOLLOWS_ITS_OPTIONS = """#!/bin/sh
printf '%s\\n' "$1" "$2" > "$0.arguments"
shift 2
exec "$@"
"""
SAYS_THE_IDLE_TIME_OF_THE_DISPLAY = """#!/bin/sh
cat "$0.milliseconds"
"""
STAYS = """#!/bin/sh
printf '%s\\n' "$@" > "$0.arguments"
exec sleep 60
"""
FAILS = """#!/bin/sh
exit {status}
"""
SCREEN_PROGRAMS = {
    "Xtigervnc": "tigervnc-standalone-server",
    "tigervncpasswd": "tigervnc-tools",
}
TAKES_NO_VIEWER = b"RFB 003.003\n"
ASKS_A_PASSWORD = 2
LISTENS = "0A"
THIS_MACHINE_ITSELF = {"0100007F", "00000000000000000000000001000000"}
SHIFT_KEY = 0xFFE1
LOADED_INTO_BLENDER = """
import os

with open("/proc/self/maps") as maps:
    libraries = {line.split()[-1].rsplit("/", 1)[-1] for line in maps if ".so" in line}
result = {
    "virtualgl": sorted(name for name in libraries if "faker" in name),
    "draws_on": os.environ.get("VGL_DISPLAY"),
}
"""
CHECK_SECONDS = 0.2
IDLE_WHILE_USED = timedelta(seconds=3)
USED_EVERY = 0.25
USES = 18
GPU_IN_EVERY_BLENDER = (
    Path(__file__).resolve().parent / "blender_scripts" / "gpu_in_every_blender"
)
UNUSED_FOR_GOOD = "3600000"
JUST_USED = "0"
ENDED_BY_THE_WATCH = 128 + signal.SIGTERM
RECORDS_ITS_DISPLAY = """#!/bin/sh
printf '%s\\n' "$DISPLAY" "$BLENDER_MCP_PORT" "$@" > "$0.arguments"
exit {status}
"""
WITHOUT_CYCLES = """#!/bin/sh
exec {blender} --python-expr \
  'import bpy; bpy.ops.preferences.addon_disable(module="cycles")' "$@"
"""
SPLASH = """
import sys
from pathlib import Path

import bpy

Path(sys.argv[-1]).with_name("splash").write_text(
    str(bpy.context.preferences.view.show_splash)
)
"""
COMMAND = """
import sys

from berd.cli import main

sys.exit(main(sys.argv[1:]))
"""
SELECTED_FOR_CYCLES = """
import bpy

preferences = bpy.context.preferences.addons["cycles"].preferences
result = {
    "backend": preferences.compute_device_type,
    "used": [device.name for device in preferences.devices if device.use],
}
"""
OBJECTS_AND_WINDOWS = """
import bpy

result = {
    "objects": sorted(found.name for found in bpy.data.objects),
    "windows": len(bpy.context.window_manager.windows),
}
"""
ASK_BLENDER_IN_THE_SANDBOX = f"""
import json
import sys

sys.path.insert(0, "/root")
from berd.core.live_blender import LiveBlender

print(json.dumps(LiveBlender(port=9876).run({OBJECTS_AND_WINDOWS!r})))
"""
SECURITY_TYPES_OF_THE_SCREEN = """
import socket

screen = socket.create_connection(("localhost", 5900), timeout=10)
screen.recv(12)
screen.sendall(b"RFB 003.008\\n")
count = screen.recv(1)[0]
print(",".join(str(kind) for kind in screen.recv(count)))
"""
VNC_PASSWORD = "2"
DRAWN_IN_SOFTWARE = {"type": "CPU", "name": "llvmpipe (LLVM 19.1.7, 256 bits)"}
DRAWN_BY_THE_CARD = {
    "type": "OPENGL",
    "name": "NVIDIA RTX PRO 6000 Blackwell Server Edition/PCIe/SSE2",
}
RENDERS_ON_THE_CPU = [{"type": "CPU", "name": "AMD EPYC 9R14"}]
RENDERS_ON_THE_CARD = [
    {"type": "OPTIX", "name": "NVIDIA RTX PRO 6000 Blackwell Server Edition"}
]


def stand_in(folder: Path, name: str, script: str, status: int = 0) -> Path:
    program = folder / name
    program.write_text(script.format(status=status))
    program.chmod(0o755)
    return program


def arguments_of(program: Path) -> list[str]:
    return Path(f"{program}.arguments").read_text().splitlines()


class Viewer:
    def __init__(self, port: int, password: str, alone: bool = False) -> None:
        self.screen = socket.create_connection(("127.0.0.1", port), timeout=10)
        if self.read(12) == TAKES_NO_VIEWER:
            self.read(4)
            raise ConnectionRefusedError(
                self.read(struct.unpack(">I", self.read(4))[0]).decode()
            )
        self.screen.sendall(b"RFB 003.008\n")
        self.asked_for = list(self.read(self.read(1)[0]))
        self.screen.sendall(bytes([ASKS_A_PASSWORD]))
        key = bytes(
            int(f"{byte:08b}"[::-1], 2) for byte in password.encode().ljust(8, b"\0")
        )
        encryptor = Cipher(TripleDES(key * 3), modes.ECB()).encryptor()
        self.screen.sendall(encryptor.update(self.read(16)))
        (refused,) = struct.unpack(">I", self.read(4))
        self.let_in = not refused
        if self.let_in:
            self.screen.sendall(bytes([not alone]))
            self.size = struct.unpack(">HH", self.read(4))
            self.read(16)
            self.read(struct.unpack(">I", self.read(4))[0])

    def read(self, count: int) -> bytes:
        data = b""
        while len(data) < count:
            more = self.screen.recv(count - len(data))
            if not more:
                raise ConnectionError("The screen closed the connection.")
            data += more
        return data

    def moves_the_mouse(self) -> None:
        for x in (200, 260, 320):
            self.screen.sendall(struct.pack(">BBHH", 5, 0, x, 240))

    def presses_a_key(self) -> None:
        for pressed in (1, 0):
            self.screen.sendall(struct.pack(">BBxxI", 4, pressed, SHIFT_KEY))

    def is_shown_the_screen(self) -> bool:
        try:
            self.screen.sendall(struct.pack(">BBHHHH", 3, 0, 0, 0, 1, 1))
            return self.read(1) == b"\0"
        except OSError:
            return False


def listeners_on(port: int) -> set[str]:
    addresses = set()
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        for line in Path(table).read_text().splitlines()[1:]:
            _, local, _, state, *_ = line.split()
            address, _, local_port = local.rpartition(":")
            if state == LISTENS and int(local_port, 16) == port:
                addresses.add(address)
    return addresses


def free_display(kept: list[int]) -> int:
    for number in sorted(DISPLAYS, key=lambda _: uuid.uuid4().int):
        taken = (Path(f"/tmp/.X11-unix/X{number}"), Path(f"/tmp/.X{number}-lock"))
        if any(path.exists() for path in taken):
            continue
        with contextlib.suppress(OSError):
            mine = os.open(
                TAKEN_BY_A_TEST.format(number=number), os.O_CREAT | os.O_RDWR
            )
            try:
                fcntl.flock(mine, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                os.close(mine)
                raise
            kept.append(mine)
            return number
    pytest.fail("No free display number for a virtual display.")


@dataclass
class Started:
    machine: Machine
    programs: Path
    process: subprocess.Popen[bytes]
    started_at: datetime
    lifetime: timedelta
    idle: timedelta
    output: Path
    errors: Path

    def display_was_used(self, milliseconds_ago: str) -> None:
        said = self.programs / "xprintidle.milliseconds"
        new = said.with_name("xprintidle.new")
        new.write_text(milliseconds_ago)
        new.replace(said)

    def marker_of_its_use(self) -> Path:
        marker = Path(self.machine.used_marker)
        deadline = time.monotonic() + PROGRAM_SECONDS
        while not marker.exists():
            if self.process.poll() is not None or time.monotonic() > deadline:
                pytest.fail("The start command did not make the marker of its use.")
            time.sleep(0.05)
        return marker

    def runs_for(self, seconds: float) -> bool:
        try:
            self.process.wait(timeout=seconds)
        except subprocess.TimeoutExpired:
            return True
        return False

    def wait_for_the_screen(self) -> None:
        deadline = time.monotonic() + PROGRAM_SECONDS
        while not listeners_on(self.machine.screen_port):
            if time.monotonic() > deadline:
                pytest.fail("The start command did not show a screen.")
            time.sleep(0.05)

    def viewer(self, password: str, alone: bool = False) -> Viewer:
        self.wait_for_the_screen()
        return Viewer(self.machine.screen_port, self.session[password], alone)

    def display_idle_seconds(self) -> float:
        display = {**os.environ, "DISPLAY": f":{self.machine.display}"}
        idle = subprocess.run(
            ["xprintidle"], env=display, check=True, capture_output=True, text=True
        )
        return int(idle.stdout) / 1000

    def wait_for_the_window(self) -> None:
        deadline = time.monotonic() + WINDOW_SECONDS
        marker = Path(self.machine.window_marker)
        while not marker.exists():
            if self.process.poll() is not None or time.monotonic() > deadline:
                pytest.fail("The start command did not open Blender's window.")
            time.sleep(0.05)

    @property
    def session(self) -> dict[str, Any]:
        return json.loads(Path(self.machine.session_file).read_text())


Start = Callable[..., Started]


def needed(programs: dict[str, str]) -> None:
    missing = [
        f"{program} (package {package})"
        for program, package in programs.items()
        if shutil.which(program) is None
    ]
    if missing:
        pytest.fail(
            f"The start command of a workstation needs {' and '.join(missing)}. "
            'DEVELOPMENT.md says how to install it, under "The screen of a '
            'workstation".'
        )


@pytest.fixture
def start(tmp_path: Path, port_of_this_test: Callable[[], int]) -> Iterator[Start]:
    if sys.platform != "linux":
        pytest.skip("The start command of a workstation runs on Linux.")
    needed(SCREEN_PROGRAMS)
    started: list[Started] = []
    displays: list[int] = []

    def start_on_this_machine(
        blender: Path | str,
        screen_status: int = 0,
        volume: str | None = None,
        idle: timedelta = timedelta(minutes=7),
        display_used: str | None = JUST_USED,
        display_status: int = 0,
        environment: dict[str, str] | None = None,
        through_virtualgl: bool = False,
        passwords_status: int = 0,
        **size: Any,
    ) -> Started:
        programs = tmp_path / "programs"
        programs.mkdir()
        if screen_status:
            stand_in(programs, "Xtigervnc", FAILS, screen_status)
        if passwords_status:
            stand_in(programs, "tigervncpasswd", FAILS, passwords_status)
        stand_in(programs, "websockify", RECORDS_ITS_ARGUMENTS)
        if through_virtualgl:
            needed({"vglrun": "virtualgl, which is not in Debian or Ubuntu"})
        else:
            stand_in(programs, "vglrun", RUNS_WHAT_FOLLOWS_ITS_OPTIONS)
        if display_used is None:
            needed({"xprintidle": "xprintidle"})
        else:
            stand_in(
                programs,
                "xprintidle",
                SAYS_THE_IDLE_TIME_OF_THE_DISPLAY + "exit {status}\n",
                display_status,
            )
            (programs / "xprintidle.milliseconds").write_text(display_used)
        machine = Machine(
            blender=str(blender),
            package=str(PACKAGE),
            session=str(tmp_path / "session"),
            display=free_display(displays),
            screen_port=port_of_this_test(),
            viewer_port=port_of_this_test(),
            blender_port=port_of_this_test(),
            scenes=str(tmp_path / "scenes"),
        )
        lifetime, output = timedelta(hours=3), tmp_path / "output-of-the-start-command"
        errors = tmp_path / "errors-of-the-start-command"
        with output.open("w") as said, errors.open("w") as said_as_errors:
            process = subprocess.Popen(
                [
                    "bash",
                    "-c",
                    start_command(lifetime, idle, machine, volume=volume, **size),
                ],
                env={
                    **os.environ,
                    **(environment or {}),
                    "PATH": f"{programs}{os.pathsep}{os.environ['PATH']}",
                },
                stdout=said,
                stderr=said_as_errors,
                start_new_session=True,
            )
        started.append(
            Started(
                machine,
                programs,
                process,
                datetime.now(UTC),
                lifetime,
                idle,
                output,
                errors,
            )
        )
        return started[-1]

    yield start_on_this_machine
    for workstation_here in started:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(workstation_here.process.pid, signal.SIGTERM)
        workstation_here.process.wait()
        print(
            "The start command and Blender printed:",
            workstation_here.output.read_text(errors="replace"),
            "They printed as errors:",
            workstation_here.errors.read_text(errors="replace"),
            sep="\n",
        )
    for mine in displays:
        os.close(mine)


def test_start_command_opens_blender_with_a_window_on_a_display_of_its_own(
    start: Start, blender: Path
) -> None:
    started = start(blender)

    started.wait_for_the_window()

    assert started.process.poll() is None
    assert Path(f"/tmp/.X11-unix/X{started.machine.display}").exists()


def test_blender_of_the_start_command_runs_python_it_is_sent_on_its_port(
    start: Start, blender: Path
) -> None:
    started = start(blender)
    started.wait_for_the_window()

    answer = LiveBlender(port=started.machine.blender_port).run(OBJECTS_AND_WINDOWS)

    assert answer == {"objects": ["Camera", "Cube", "Light"], "windows": 1}


def test_blender_of_the_start_command_marks_its_window_with_what_draws_and_renders(
    start: Start, blender: Path
) -> None:
    started = start(blender)
    started.wait_for_the_window()

    marker = Path(started.machine.window_marker)
    window = json.loads(marker.read_text())

    assert list(window) == ["drawn_by", "renders_on"]
    assert window["drawn_by"]["type"] == "CPU"
    assert window["drawn_by"]["name"]
    (cpu,) = window["renders_on"]
    assert cpu["type"] == "CPU"
    assert cpu["name"]
    assert list(marker.parent.glob(".*.part")) == []


def test_window_is_marked_also_when_blender_cannot_say_what_renders(
    start: Start, blender: Path, tmp_path: Path
) -> None:
    without_cycles = tmp_path / "blender-without-cycles"
    without_cycles.write_text(WITHOUT_CYCLES.format(blender=blender))
    without_cycles.chmod(0o755)
    started = start(without_cycles)

    started.wait_for_the_window()

    assert json.loads(Path(started.machine.window_marker).read_text()) == {}


def test_start_command_makes_one_password_to_control_and_another_to_watch(
    start: Start, tmp_path: Path
) -> None:
    started = start(stand_in(tmp_path, "blender", RECORDS_ITS_DISPLAY))

    assert started.process.wait(timeout=PROGRAM_SECONDS) == 0
    session = started.session
    control, watch = session["control"], session["watch"]
    assert control != watch
    for password in (control, watch):
        assert len(password) == 8
        assert password.isascii() and password.isalnum()
    passwords = Path(started.machine.passwords_file)
    of_both = subprocess.run(
        ["tigervncpasswd", "-f"],
        input=f"{control}\n{watch}\n".encode(),
        check=True,
        capture_output=True,
    )
    assert passwords.read_bytes() == of_both.stdout
    assert len(of_both.stdout) == 16
    assert control.encode() not in of_both.stdout
    for secret in (passwords, Path(started.machine.session_file)):
        assert stat.S_IMODE(secret.stat().st_mode) == 0o600
    assert stat.S_IMODE(Path(started.machine.session).stat().st_mode) == 0o700


def test_start_command_writes_when_the_workstation_ends_and_how_long_it_may_idle(
    start: Start, tmp_path: Path
) -> None:
    started = start(stand_in(tmp_path, "blender", RECORDS_ITS_DISPLAY))

    assert started.process.wait(timeout=PROGRAM_SECONDS) == 0
    session = started.session
    ends_at = datetime.fromtimestamp(session["ends_at"], UTC)
    latest = started.started_at + started.lifetime
    assert latest - timedelta(seconds=2) <= ends_at <= latest + ENDS_WITHIN
    assert session["idle_seconds"] == started.idle.total_seconds()


@pytest.mark.parametrize("volume", ["scenes_of-2026.11", None])
def test_start_command_writes_the_volume_the_workstation_saves_snapshots_in(
    start: Start, tmp_path: Path, volume: str | None
) -> None:
    started = start(stand_in(tmp_path, "blender", RECORDS_ITS_DISPLAY), volume=volume)

    assert started.process.wait(timeout=PROGRAM_SECONDS) == 0
    assert started.session["volume"] == volume
    assert list(started.session) == [
        "control",
        "watch",
        "ends_at",
        "idle_seconds",
        "volume",
        "cpu",
        "memory_mib",
        "gpu",
        "name",
    ]


@pytest.mark.parametrize(
    ("size", "written"),
    [
        ({}, {"cpu": 2.0, "memory_mib": 4096}),
        ({"cpu": 0.5, "memory": 1024}, {"cpu": 0.5, "memory_mib": 1024}),
        ({"cpu": 8, "memory": 32768}, {"cpu": 8.0, "memory_mib": 32768}),
    ],
)
def test_start_command_writes_the_size_the_workstation_is_made_with(
    start: Start, tmp_path: Path, size: dict[str, Any], written: dict[str, Any]
) -> None:
    started = start(stand_in(tmp_path, "blender", RECORDS_ITS_DISPLAY), **size)

    assert started.process.wait(timeout=PROGRAM_SECONDS) == 0
    session = started.session
    assert {key: session[key] for key in written} == written


def test_start_command_shows_the_screen_to_the_machine_itself_only_and_asks_a_password(
    start: Start, tmp_path: Path
) -> None:
    started = start(stand_in(tmp_path, "blender", STAYS))

    viewer = started.viewer("control")

    assert viewer.asked_for == [ASKS_A_PASSWORD]
    listeners = listeners_on(started.machine.screen_port)
    assert listeners
    assert listeners <= THIS_MACHINE_ITSELF
    assert viewer.size == (1920, 1080)


def test_screen_takes_the_password_that_controls_and_the_one_that_watches_and_no_other(
    start: Start, tmp_path: Path
) -> None:
    started = start(stand_in(tmp_path, "blender", STAYS))
    started.wait_for_the_screen()
    port = started.machine.screen_port

    assert started.viewer("control").let_in
    assert started.viewer("watch").let_in
    assert not Viewer(port, "n0tAp4ss").let_in
    assert not Viewer(port, "").let_in


def test_screen_takes_no_new_viewer_after_five_wrong_passwords_and_keeps_who_is_there(
    start: Start, tmp_path: Path
) -> None:
    started = start(stand_in(tmp_path, "blender", STAYS))
    there = started.viewer("control")
    port = started.machine.screen_port

    for _ in range(5):
        assert not Viewer(port, "n0tAp4ss").let_in

    with pytest.raises(OSError, match="Too many security failures"):
        started.viewer("control")
    assert there.is_shown_the_screen()


def test_screen_shows_two_viewers_at_once_also_when_the_second_asks_for_it_alone(
    start: Start, tmp_path: Path
) -> None:
    started = start(stand_in(tmp_path, "blender", STAYS))
    first = started.viewer("control")

    second = started.viewer("watch", alone=True)

    assert second.is_shown_the_screen()
    assert first.is_shown_the_screen()


def test_mouse_and_keys_are_use_of_the_display_with_the_password_that_controls_only(
    start: Start, tmp_path: Path
) -> None:
    started = start(stand_in(tmp_path, "blender", STAYS), display_used=None)
    controls, watches = started.viewer("control"), started.viewer("watch")
    time.sleep(1.2)
    assert started.display_idle_seconds() > 1

    watches.moves_the_mouse()
    watches.presses_a_key()
    assert watches.is_shown_the_screen()
    assert started.display_idle_seconds() > 1

    controls.moves_the_mouse()
    assert controls.is_shown_the_screen()
    assert started.display_idle_seconds() < 0.5

    time.sleep(1.2)
    assert started.display_idle_seconds() > 1
    controls.presses_a_key()
    assert controls.is_shown_the_screen()
    assert started.display_idle_seconds() < 0.5


def test_start_command_serves_the_viewer_page_and_the_screen_on_the_viewer_port(
    start: Start, tmp_path: Path
) -> None:
    started = start(stand_in(tmp_path, "blender", RECORDS_ITS_DISPLAY))

    assert started.process.wait(timeout=PROGRAM_SECONDS) == 0
    assert recorded(started.programs / "websockify") == [
        "--web",
        "/usr/share/novnc",
        str(started.machine.viewer_port),
        f"localhost:{started.machine.screen_port}",
    ]


def test_start_command_runs_blender_on_the_display_with_the_scripts_for_window_and_port(
    start: Start, tmp_path: Path
) -> None:
    blender = stand_in(tmp_path, "blender", RECORDS_ITS_DISPLAY)
    started = start(blender)

    assert started.process.wait(timeout=PROGRAM_SECONDS) == 0
    assert arguments_of(blender) == [
        f":{started.machine.display}",
        str(started.machine.blender_port),
        "--python",
        str(PACKAGE / "blender_scripts" / "announce_window.py"),
        "--python",
        str(PACKAGE / "blender_scripts" / "python_socket.py"),
        "--",
        started.machine.window_marker,
    ]
    for script in ("announce_window.py", "python_socket.py"):
        assert (PACKAGE / "blender_scripts" / script).is_file()


def test_start_command_ends_when_blender_quits_with_the_status_of_blender(
    start: Start, tmp_path: Path
) -> None:
    started = start(stand_in(tmp_path, "blender", RECORDS_ITS_DISPLAY, status=7))

    assert started.process.wait(timeout=PROGRAM_SECONDS) == 7


def test_start_command_fails_before_blender_when_the_screen_cannot_be_shown(
    start: Start, tmp_path: Path
) -> None:
    blender = stand_in(tmp_path, "blender", RECORDS_ITS_DISPLAY)
    started = start(blender, screen_status=3)

    assert started.process.wait(timeout=PROGRAM_SECONDS) == 3
    assert not Path(f"{blender}.arguments").exists()
    assert not (started.programs / "websockify.arguments").exists()


def test_start_command_fails_when_the_passwords_of_the_screen_cannot_be_kept(
    start: Start, tmp_path: Path
) -> None:
    blender = stand_in(tmp_path, "blender", RECORDS_ITS_DISPLAY)

    started = start(blender, passwords_status=4)

    assert started.process.wait(timeout=PROGRAM_SECONDS) == 4
    assert not Path(f"{blender}.arguments").exists()
    assert not listeners_on(started.machine.screen_port)


@pytest.fixture
def watched_often(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(workstation, "UNUSED_CHECK_SECONDS", CHECK_SECONDS)


def recorded(program: Path) -> list[str]:
    deadline = time.monotonic() + PROGRAM_SECONDS
    while not Path(f"{program}.arguments").exists():
        assert time.monotonic() < deadline, f"{program.name} was not started."
        time.sleep(0.05)
    return arguments_of(program)


def test_start_command_with_a_gpu_runs_blender_through_the_card_and_selects_optix(
    start: Start, tmp_path: Path
) -> None:
    blender = stand_in(tmp_path, "blender", STAYS)

    started = start(blender, gpu=GPU)

    scripts = PACKAGE / "blender_scripts"
    assert recorded(blender) == [
        "--python",
        str(scripts / "use_optix.py"),
        "--python",
        str(scripts / "announce_window.py"),
        "--python",
        str(scripts / "python_socket.py"),
        "--",
        started.machine.window_marker,
    ]
    assert arguments_of(started.programs / "vglrun") == ["-d", "egl"]
    assert (scripts / "use_optix.py").is_file()
    assert started.runs_for(1)


def test_start_command_without_a_gpu_goes_through_no_card_and_watches_no_use(
    start: Start, tmp_path: Path
) -> None:
    blender = stand_in(tmp_path, "blender", RECORDS_ITS_DISPLAY)

    started = start(blender)

    assert started.process.wait(timeout=PROGRAM_SECONDS) == 0
    assert "use_optix.py" not in " ".join(arguments_of(blender))
    assert not (started.programs / "vglrun.arguments").exists()
    assert not Path(started.machine.used_marker).exists()


@pytest.mark.parametrize("gpu", [GPU, None])
def test_start_command_writes_the_gpu_of_the_workstation_into_its_session(
    start: Start, tmp_path: Path, gpu: str | None
) -> None:
    started = start(stand_in(tmp_path, "blender", RECORDS_ITS_DISPLAY), gpu=gpu)

    assert started.process.wait(timeout=PROGRAM_SECONDS) == 0
    assert started.session["gpu"] == gpu
    assert GPU == "RTX-PRO-6000"


@pytest.mark.parametrize("name", ["ws-3f9a1c0b.B_2", None])
def test_start_command_writes_the_name_of_the_workstation_into_its_session(
    start: Start, tmp_path: Path, name: str | None
) -> None:
    started = start(stand_in(tmp_path, "blender", RECORDS_ITS_DISPLAY), name=name)

    assert started.process.wait(timeout=PROGRAM_SECONDS) == 0
    assert started.session["name"] == name


def test_start_command_with_a_gpu_ends_when_blender_quits_with_the_status_of_blender(
    start: Start, tmp_path: Path
) -> None:
    blender = stand_in(tmp_path, "blender", RECORDS_ITS_DISPLAY, status=7)

    started = start(blender, gpu=GPU)

    assert started.process.wait(timeout=PROGRAM_SECONDS) == 7


@pytest.mark.usefixtures("watched_often")
def test_workstation_with_a_gpu_ends_when_nobody_has_used_it_for_the_idle_time(
    start: Start, tmp_path: Path
) -> None:
    idle = timedelta(seconds=2)
    began = time.monotonic()

    started = start(
        stand_in(tmp_path, "blender", STAYS),
        gpu=GPU,
        idle=idle,
        display_used=UNUSED_FOR_GOOD,
    )

    assert started.process.wait(timeout=PROGRAM_SECONDS) == ENDED_BY_THE_WATCH
    assert time.monotonic() - began >= idle.total_seconds() - 1
    assert started.output.read_text().splitlines()[-1] == (
        "Nobody has used this workstation for 2 seconds: it ends."
    )


@pytest.mark.usefixtures("watched_often")
def test_workstation_with_a_gpu_runs_on_while_mouse_or_keys_are_used_in_its_viewer(
    start: Start, tmp_path: Path
) -> None:
    started = start(
        stand_in(tmp_path, "blender", STAYS),
        gpu=GPU,
        idle=timedelta(seconds=1),
        display_used=JUST_USED,
    )

    assert started.runs_for(4)
    started.display_was_used(UNUSED_FOR_GOOD)
    assert started.process.wait(timeout=PROGRAM_SECONDS) == ENDED_BY_THE_WATCH


@pytest.mark.usefixtures("watched_often")
def test_workstation_with_a_gpu_runs_on_while_who_controls_it_moves_the_mouse(
    start: Start, tmp_path: Path
) -> None:
    started = start(
        stand_in(tmp_path, "blender", STAYS),
        gpu=GPU,
        idle=timedelta(seconds=2),
        display_used=None,
    )
    controls = started.viewer("control")

    for _ in range(12):
        controls.moves_the_mouse()
        assert started.runs_for(0.5)

    assert started.process.wait(timeout=PROGRAM_SECONDS) == ENDED_BY_THE_WATCH


@pytest.mark.usefixtures("watched_often")
def test_workstation_with_a_gpu_ends_though_who_only_watches_it_moves_the_mouse(
    start: Start, tmp_path: Path
) -> None:
    idle = timedelta(seconds=2)
    started = start(
        stand_in(tmp_path, "blender", STAYS), gpu=GPU, idle=idle, display_used=None
    )
    watches = started.viewer("watch")
    began = time.monotonic()

    while started.runs_for(0.3) and time.monotonic() - began < 3 * idle.total_seconds():
        watches.moves_the_mouse()
        watches.presses_a_key()

    assert started.process.poll() == ENDED_BY_THE_WATCH
    assert started.output.read_text().splitlines()[-1] == (
        "Nobody has used this workstation for 2 seconds: it ends."
    )


@pytest.mark.usefixtures("watched_often")
def test_workstation_with_a_gpu_runs_on_while_calls_of_berd_mark_it_as_used(
    start: Start, tmp_path: Path
) -> None:
    started = start(
        stand_in(tmp_path, "blender", STAYS),
        gpu=GPU,
        idle=IDLE_WHILE_USED,
        display_used=UNUSED_FOR_GOOD,
    )
    used = started.marker_of_its_use()

    for _ in range(USES):
        os.utime(used)
        assert started.runs_for(USED_EVERY)

    assert started.process.wait(timeout=PROGRAM_SECONDS) == ENDED_BY_THE_WATCH


@pytest.mark.usefixtures("watched_often")
def test_workstation_with_a_gpu_runs_on_while_files_of_a_scene_arrive(
    start: Start, tmp_path: Path
) -> None:
    started = start(
        stand_in(tmp_path, "blender", STAYS),
        gpu=GPU,
        idle=IDLE_WHILE_USED,
        display_used=UNUSED_FOR_GOOD,
    )
    scenes = Path(started.machine.scenes)
    scenes.mkdir()
    started.marker_of_its_use()

    for arrived in range(USES):
        (scenes / f"texture-{arrived}.png").write_bytes(b"a texture")
        assert started.runs_for(USED_EVERY)

    assert started.process.wait(timeout=PROGRAM_SECONDS) == ENDED_BY_THE_WATCH


@pytest.mark.usefixtures("watched_often")
def test_workstation_with_a_gpu_ends_when_it_cannot_tell_whether_it_is_used(
    start: Start, tmp_path: Path
) -> None:
    started = start(
        stand_in(tmp_path, "blender", STAYS),
        gpu=GPU,
        idle=timedelta(minutes=10),
        display_used=JUST_USED,
        display_status=1,
    )

    assert started.process.wait(timeout=PROGRAM_SECONDS) == ENDED_BY_THE_WATCH
    assert started.output.read_text().splitlines()[-1] == (
        "Nobody has used this workstation for 600 seconds: it ends."
    )


def test_blender_of_a_workstation_with_a_gpu_opens_its_window_through_virtualgl(
    start: Start, blender: Path
) -> None:
    started = start(blender, gpu=GPU, through_virtualgl=True)

    started.wait_for_the_window()

    loaded = LiveBlender(port=started.machine.blender_port).run(LOADED_INTO_BLENDER)
    assert loaded["draws_on"] == "egl"
    assert "libvglfaker.so" in loaded["virtualgl"]
    assert json.loads(Path(started.machine.window_marker).read_text())["drawn_by"]
    assert started.viewer("watch").is_shown_the_screen()


def test_blender_of_a_workstation_with_a_gpu_takes_the_optix_devices_it_finds(
    start: Start, blender: Path
) -> None:
    listed = {"BLENDER_SYSTEM_SCRIPTS": str(GPU_IN_EVERY_BLENDER)}
    started = start(blender, gpu=GPU, environment=listed)
    started.wait_for_the_window()

    window = json.loads(Path(started.machine.window_marker).read_text())
    selected = LiveBlender(port=started.machine.blender_port).run(SELECTED_FOR_CYCLES)

    assert window["renders_on"] == [{"type": "OPTIX", "name": "A GPU"}]
    assert selected == {"backend": "OPTIX", "used": ["A GPU"]}


def test_blender_of_a_workstation_with_a_gpu_that_finds_no_card_says_the_cpu(
    start: Start, blender: Path
) -> None:
    started = start(blender, gpu=GPU)
    started.wait_for_the_window()

    window = json.loads(Path(started.machine.window_marker).read_text())
    selected = LiveBlender(port=started.machine.blender_port).run(SELECTED_FOR_CYCLES)

    assert [device["type"] for device in window["renders_on"]] == ["CPU"]
    assert selected["used"] == []


def test_start_command_in_the_sandbox_uses_the_blender_and_the_package_of_the_image() -> (
    None
):
    command = start_command(LIFETIME, IDLE)

    assert command.splitlines()[-1] == (
        f"exec {BLENDER} --python "
        "/root/berd/blender_scripts/announce_window.py --python "
        "/root/berd/blender_scripts/python_socket.py -- "
        "/run/berd/window"
    )
    assert "export DISPLAY=:1 BLENDER_MCP_PORT=9876" in command.splitlines()
    assert "localhost:5900 " in command
    assert (
        "Xtigervnc :1 -geometry 1920x1080 -depth 24 -rfbport 5900 -localhost "
        "-SecurityTypes VncAuth -PasswordFile /run/berd/vnc_passwords "
        "-AlwaysShared -FrameRate 30 -nolisten tcp &"
    ) in command.splitlines()
    assert workstation.PICTURES_A_SECOND == 30
    assert Machine() == Machine(
        blender=BLENDER,
        package="/root/berd",
        session="/run/berd",
        display=1,
        screen_port=5900,
        viewer_port=6080,
        blender_port=9876,
    )


def test_blender_without_a_window_marks_none_and_shows_no_splash(
    blender: Path, tmp_path: Path
) -> None:
    marker = tmp_path / "window"

    subprocess.run(
        [
            blender,
            "--background",
            "--factory-startup",
            "--python-exit-code",
            "1",
            "--python",
            PACKAGE / "blender_scripts" / "announce_window.py",
            "--python-expr",
            SPLASH,
            "--",
            marker,
        ],
        check=True,
        capture_output=True,
        timeout=PROGRAM_SECONDS,
    )

    assert not marker.exists()
    assert (tmp_path / "splash").read_text() == "False"


@pytest.mark.parametrize(
    ("window_marked", "viewer_answers", "blender_answers", "ready"),
    [
        (True, True, True, True),
        (False, True, True, False),
        (True, False, True, False),
        (True, True, False, False),
    ],
)
def test_workstation_is_ready_when_the_window_is_marked_and_viewer_and_blender_answer(
    tmp_path: Path,
    window_marked: bool,
    viewer_answers: bool,
    blender_answers: bool,
    ready: bool,
) -> None:
    with (
        socket.create_server(("127.0.0.1", 0)) as viewer,
        socket.create_server(("127.0.0.1", 0)) as blender,
    ):
        machine = Machine(
            session=str(tmp_path),
            viewer_port=viewer.getsockname()[1],
            blender_port=blender.getsockname()[1],
        )
        if window_marked:
            Path(machine.window_marker).touch()
        if not viewer_answers:
            viewer.close()
        if not blender_answers:
            blender.close()

        completed = subprocess.run(
            ["bash", "-c", ready_check(machine)],
            capture_output=True,
            timeout=PROGRAM_SECONDS,
        )

    assert (completed.returncode == 0) is ready


def test_viewer_link_carries_the_token_in_its_query_and_the_password_in_its_fragment() -> (
    None
):
    link = urlsplit(viewer_link(URL, TOKEN, "c0ntRoL1"))

    assert f"{link.scheme}://{link.netloc}" == URL
    assert link.path == "/vnc.html"
    assert parse_qs(link.query) == {
        "autoconnect": ["1"],
        "resize": ["scale"],
        "quality": ["3"],
        "_modal_connect_token": [TOKEN],
    }
    assert link.fragment == "password=c0ntRoL1"


def test_watch_link_tells_the_viewer_to_send_no_input() -> None:
    link = urlsplit(viewer_link(URL, TOKEN, "wAtch0n2", watch_only=True))

    assert parse_qs(link.query) == {
        "autoconnect": ["1"],
        "resize": ["scale"],
        "quality": ["3"],
        "view_only": ["1"],
        "_modal_connect_token": [TOKEN],
    }
    assert link.fragment == "password=wAtch0n2"


@pytest.mark.parametrize("watch_only", [False, True])
def test_link_asks_the_viewer_for_quality_3_while_the_picture_moves(
    watch_only: bool,
) -> None:
    link = urlsplit(viewer_link(URL, TOKEN, "c0ntRoL1", watch_only=watch_only))

    assert parse_qs(link.query)["quality"] == ["3"]


PATIENCE = 0.3
START_PATIENCE = 0.6
LONG_PATIENCE = 10
CHECK_FOR_A_MACHINE = 0.02
HANG_SECONDS = 20
LOOKUP_OF_THE_WORKSTATION = "lookup of the workstation"
LOOKUP_OF_THE_APP = "lookup of the app"
BUILD_OF_THE_IMAGE = "build of the image"
START = "start"
WAIT_UNTIL_READY = "wait until ready"
COMMAND_IN_THE_SANDBOX = "command in the sandbox"
CONNECT_TOKEN = "connect token"
TERMINATE = "terminate"
POLL = "poll"
COMMANDS_FOR_BERT = (
    "run `berd up --name bert` again for its links, or `berd down --name bert` "
    "to stop it."
)
BERT_RUNS = f"Workstation bert runs and costs until it ends: {COMMANDS_FOR_BERT}"
MAY_STILL_RUN = (
    "The workstation may still start or run, and then it costs: stop it with "
    "`berd down --name bert`."
)
WAS_STOPPED = "The workstation was stopped, so nothing runs and nothing costs."
STOPPED_AT_CTRL_C = "The start of workstation bert was stopped at Ctrl-C."
NOTHING_RUNS = "Nothing runs and nothing costs."
NOT_STARTED_IN_TIME = (
    "Modal did not answer within 0.6 seconds when workstation bert was to be started."
)


class Silence:
    def __init__(self) -> None:
        self.never_answered: set[str] = set()
        self.over = threading.Event()

    def answer(self, request: str) -> None:
        if request in self.never_answered:
            self.over.wait(HANG_SECONDS)


class ProcessStandIn:
    def __init__(self, output: str, error: str = "", status: int = 0) -> None:
        self.stdout = io.StringIO(output)
        self.stderr = io.StringIO(error)
        self.status = status

    def wait(self) -> int:
        return self.status


@dataclass
class SandboxStandIn:
    session: str = field(default_factory=lambda: json.dumps(SESSION))
    window: str = ""
    not_ready: Exception | None = None
    exit_status: int | None = None
    cannot_read: bool = False
    waited_for: list[int] = field(default_factory=list)
    commands: list[tuple[str, ...]] = field(default_factory=list)
    token_ports: list[int] = field(default_factory=list)
    terminated: list[bool] = field(default_factory=list)
    silence: Silence = field(default_factory=Silence)

    def wait_until_ready(self, *, timeout: int) -> None:
        self.silence.answer(WAIT_UNTIL_READY)
        self.waited_for.append(timeout)
        if self.not_ready is not None:
            raise self.not_ready

    def exec(self, *command: str) -> ProcessStandIn:
        self.silence.answer(COMMAND_IN_THE_SANDBOX)
        self.commands.append(command)
        if self.cannot_read:
            return ProcessStandIn("", "cat: no such file\n", status=1)
        return ProcessStandIn(f"{self.session}\n{self.window}")

    def create_connect_token(self, *, port: int) -> SimpleNamespace:
        self.silence.answer(CONNECT_TOKEN)
        self.token_ports.append(port)
        return SimpleNamespace(url=URL, token=f"{TOKEN}{len(self.token_ports)}")

    def terminate(self, *, wait: bool = False) -> int | None:
        self.silence.answer(TERMINATE)
        self.terminated.append(wait)
        self.exit_status = 137
        return 137 if wait else None

    def poll(self) -> int | None:
        self.silence.answer(POLL)
        return self.exit_status

    def get_dashboard_url(self) -> str:
        return "https://modal.com/id/sb-1"


@dataclass(frozen=True)
class VolumeStandIn:
    name: str
    create: bool
    sub_path: str | None = None

    def with_mount_options(self, *, sub_path: str) -> "VolumeStandIn":
        return VolumeStandIn(self.name, self.create, sub_path)


class WorkspaceStandIn:
    def __init__(self) -> None:
        self.running: dict[tuple[str, str], SandboxStandIn] = {}
        self.created: list[tuple[tuple[str, ...], dict[str, Any]]] = []
        self.apps: list[tuple[str, bool]] = []
        self.new_sandbox = SandboxStandIn
        self.started_meanwhile: SandboxStandIn | None = None
        self.refusals: list[str] = []
        self.silence = Silence()
        self.build_seconds = 0.0
        self.asked_modal: list[str] = []
        self.has_a_machine = threading.Event()
        self.has_a_machine.set()

    def from_name(self, app_name: str, name: str) -> SandboxStandIn:
        self.silence.answer(LOOKUP_OF_THE_WORKSTATION)
        if (app_name, name) not in self.running:
            raise NotFoundError("Sandbox not found")
        if self.running[app_name, name].terminated:
            raise NotFoundError("Sandbox not found")
        self.running[app_name, name].silence = self.silence
        return self.running[app_name, name]

    def lookup(self, name: str, *, create_if_missing: bool = False) -> str:
        self.silence.answer(LOOKUP_OF_THE_APP)
        self.apps.append((name, create_if_missing))
        if self.refusals:
            raise ResourceExhaustedError(self.refusals.pop(0))
        return f"app of {name}"

    def built_image(self, blender: Any, gpu: str | None, app: str) -> Any:
        self.asked_modal.append(BUILD_OF_THE_IMAGE)
        self.silence.answer(BUILD_OF_THE_IMAGE)
        time.sleep(self.build_seconds)
        return (blender, gpu) if gpu else blender

    def create(self, *command: str, **options: Any) -> SandboxStandIn:
        self.asked_modal.append(START)
        self.silence.answer(START)
        key = (options["app"].removeprefix("app of "), options["name"])
        if self.started_meanwhile is not None:
            self.running[key] = self.started_meanwhile
        if key in self.running and not self.running[key].terminated:
            raise AlreadyExistsError(f'sandbox name "{key[1]}" is already in use')
        self.created.append((command, options))
        sandbox = self.running[key] = self.new_sandbox()
        sandbox.silence = self.silence
        hangs_at = time.monotonic() + HANG_SECONDS
        while not (sandbox.terminated or self.has_a_machine.wait(0.01)):
            assert time.monotonic() < hangs_at
        if sandbox.terminated:
            del self.running[key]
            raise ConflictError("Sandbox was cancelled by user")
        return sandbox


@pytest.fixture
def workspace(monkeypatch: pytest.MonkeyPatch) -> Iterator[WorkspaceStandIn]:
    stand_in_workspace = WorkspaceStandIn()
    monkeypatch.setattr(modal.Sandbox, "from_name", stand_in_workspace.from_name)
    monkeypatch.setattr(modal.Sandbox, "create", stand_in_workspace.create)
    monkeypatch.setattr(modal.App, "lookup", stand_in_workspace.lookup)
    monkeypatch.setattr(workstation, "built_image", stand_in_workspace.built_image)
    monkeypatch.setattr(workstation, "ANSWER_SECONDS", LONG_PATIENCE)
    monkeypatch.setattr(workstation, "START_SECONDS", LONG_PATIENCE)
    monkeypatch.setattr(workstation, "MACHINE_MINUTES", LONG_PATIENCE / 60)
    monkeypatch.setattr(workstation, "MACHINE_CHECK_SECONDS", CHECK_FOR_A_MACHINE)
    monkeypatch.setattr(workstation, "REQUEST_SECONDS", CHECK_FOR_A_MACHINE)
    yield stand_in_workspace
    stand_in_workspace.silence.over.set()
    stand_in_workspace.has_a_machine.set()


@pytest.fixture
def short_patience(
    workspace: WorkspaceStandIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workstation, "ANSWER_SECONDS", PATIENCE)
    monkeypatch.setattr(workstation, "START_SECONDS", START_PATIENCE)
    monkeypatch.setattr(workstation, "MACHINE_MINUTES", START_PATIENCE / 60)


def test_up_starts_a_sandbox_under_the_name_that_runs_the_start_command(
    workspace: WorkspaceStandIn,
) -> None:
    up("bert", "studio")

    ((command, options),) = workspace.created
    assert command == ("bash", "-c", start_command(LIFETIME, IDLE, name="bert"))
    assert workspace.apps == [("studio", True)]
    assert options["app"] == "app of studio"
    assert options["name"] == "bert"
    assert options["image"] == pinned_blenders(WORKER_PLATFORM)[0]


def test_up_gives_the_sandbox_its_size_its_lifetime_and_the_time_it_may_idle(
    workspace: WorkspaceStandIn,
) -> None:
    up()

    ((_, options),) = workspace.created
    assert options["cpu"] == CPU_CORES == 2
    assert options["memory"] == MEMORY_MIB == 4096
    assert options["timeout"] == LIFETIME.total_seconds() == 8 * 60 * 60
    assert options["idle_timeout"] == IDLE.total_seconds() == 10 * 60
    assert (DEFAULT_NAME, APP_NAME) == ("workstation", "berd-workstations")
    assert list(workspace.running) == [(APP_NAME, DEFAULT_NAME)]


def test_up_asks_for_no_gpu_and_opens_no_port_of_the_sandbox(
    workspace: WorkspaceStandIn,
) -> None:
    up()

    ((_, options),) = workspace.created
    assert set(options) == {
        "app",
        "name",
        "image",
        "cpu",
        "memory",
        "timeout",
        "idle_timeout",
        "readiness_probe",
        "volumes",
    }
    assert options["volumes"] == {}


def test_up_with_a_volume_mounts_the_folder_of_the_workstation_in_it_and_nothing_else(
    workspace: WorkspaceStandIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workstation, "volume_named", VolumeStandIn)

    started = up("bert", volume="scenes")

    ((command, options),) = workspace.created
    assert options["volumes"] == {
        "/mnt/berd": VolumeStandIn("scenes", True, "/workstations/bert")
    }
    assert command == (
        "bash",
        "-c",
        start_command(LIFETIME, IDLE, volume="scenes", name="bert"),
    )
    assert started["storage"] is None


def test_up_writes_the_size_it_asks_modal_for_into_the_workstation(
    workspace: WorkspaceStandIn,
) -> None:
    up("bert", cpu=0.5, memory=1024)

    ((command, options),) = workspace.created
    assert (options["cpu"], options["memory"]) == (0.5, 1024)
    assert command == (
        "bash",
        "-c",
        start_command(LIFETIME, IDLE, cpu=0.5, memory=1024, name="bert"),
    )
    assert command != ("bash", "-c", start_command(LIFETIME, IDLE, name="bert"))


@pytest.mark.parametrize(
    ("size", "at_rest", "every_core_busy"),
    [
        ({"cpu": 2.0, "memory_mib": 4096}, 0.38, 2.65),
        ({"cpu": 0.5, "memory_mib": 1024}, 0.09, 2.37),
        ({"cpu": 8.0, "memory_mib": 32768}, 1.9, 4.17),
    ],
)
def test_up_tells_what_an_hour_costs_at_rest_and_with_every_core_busy_from_its_size(
    workspace: WorkspaceStandIn,
    size: dict[str, Any],
    at_rest: float,
    every_core_busy: float,
) -> None:
    session = json.dumps(SESSION | size)
    workspace.running[APP_NAME, "bert"] = SandboxStandIn(session=session)

    started = up("bert", cpu=64, memory=65536)

    memory = size["memory_mib"] / 1024 * SANDBOX_MEMORY_GIB_HOUR
    assert started["dollars_per_hour"] == at_rest
    assert at_rest == round(size["cpu"] * SANDBOX_CPU_CORE_HOUR + memory, 2)
    assert started["dollars_per_hour_every_core_busy"] == every_core_busy
    assert every_core_busy == round(
        (size["cpu"] + CORES_ABOVE_THE_REQUEST) * SANDBOX_CPU_CORE_HOUR + memory, 2
    )
    assert (SANDBOX_CPU_CORE_HOUR, SANDBOX_MEMORY_GIB_HOUR) == (0.1419, 0.024)
    assert CORES_ABOVE_THE_REQUEST == 16


def with_a_gpu(
    drawn_by: dict[str, str] | None = None,
    renders_on: list[dict[str, str]] | None = None,
) -> SandboxStandIn:
    window = {
        "drawn_by": drawn_by or DRAWN_BY_THE_CARD,
        "renders_on": RENDERS_ON_THE_CARD if renders_on is None else renders_on,
    }
    return SandboxStandIn(
        session=json.dumps(SESSION | {"gpu": GPU}), window=json.dumps(window)
    )


def test_up_with_a_gpu_asks_modal_for_the_card_and_the_image_that_draws_through_it(
    workspace: WorkspaceStandIn,
) -> None:
    workspace.new_sandbox = with_a_gpu

    started = up("bert", gpu=GPU)

    ((command, options),) = workspace.created
    assert options["gpu"] == GPU == "RTX-PRO-6000"
    assert options["image"] == (pinned_blenders(WORKER_PLATFORM)[0], GPU)
    assert command == (
        "bash",
        "-c",
        start_command(LIFETIME, IDLE, gpu=GPU, name="bert"),
    )
    assert (options["cpu"], options["memory"]) == (CPU_CORES, MEMORY_MIB)
    assert options["idle_timeout"] == IDLE.total_seconds()
    assert started["gpu"] == GPU
    assert started["note"] is None
    assert workspace.running[APP_NAME, "bert"].terminated == []


def test_up_tells_what_an_hour_of_a_workstation_with_a_gpu_costs_at_a_third_for_its_cores(
    workspace: WorkspaceStandIn,
) -> None:
    workspace.running[APP_NAME, "bert"] = with_a_gpu()

    started = up("bert")

    card = 3600 * GPU_SECOND[GPU]
    memory = 4 * GPU_SANDBOX_MEMORY_GIB_HOUR
    assert started["gpu"] == GPU
    assert started["dollars_per_hour"] == 3.16
    assert started["dollars_per_hour"] == round(
        2 * GPU_SANDBOX_CPU_CORE_HOUR + memory + card, 2
    )
    assert started["dollars_per_hour_every_core_busy"] == 3.91
    assert started["dollars_per_hour_every_core_busy"] == round(
        18 * GPU_SANDBOX_CPU_CORE_HOUR + memory + card, 2
    )
    assert GPU_SANDBOX_CPU_CORE_HOUR == round(SANDBOX_CPU_CORE_HOUR / 3, 4) == 0.0473
    assert GPU_SANDBOX_MEMORY_GIB_HOUR == round(SANDBOX_MEMORY_GIB_HOUR / 3, 4) == 0.008
    assert GPU_SECOND[GPU] == 0.000842
    assert workspace.created == []


def test_up_with_a_gpu_refuses_a_workstation_that_runs_without_one_and_leaves_it(
    workspace: WorkspaceStandIn,
) -> None:
    workspace.running[APP_NAME, "bert"] = SandboxStandIn()

    with pytest.raises(WorkstationError) as failure:
        up("bert", gpu=GPU)

    assert str(failure.value) == (
        "Workstation bert runs without a GPU, and a workstation that runs is not "
        "given one. Stop it with `berd down --name bert` and start it again with "
        "a GPU. What is open in it is lost by that: save a snapshot first."
    )
    assert workspace.created == []
    assert workspace.running[APP_NAME, "bert"].terminated == []


@pytest.mark.parametrize(
    ("drawn_by", "renders_on", "left_idle"),
    [
        (
            DRAWN_IN_SOFTWARE,
            RENDERS_ON_THE_CARD,
            "Blender draws its window in software, with llvmpipe (LLVM 19.1.7, "
            "256 bits)",
        ),
        (
            DRAWN_BY_THE_CARD,
            RENDERS_ON_THE_CPU,
            "Cycles finds no OptiX device and renders on AMD EPYC 9R14",
        ),
        (
            DRAWN_IN_SOFTWARE,
            RENDERS_ON_THE_CPU,
            "Blender draws its window in software, with llvmpipe (LLVM 19.1.7, "
            "256 bits) and Cycles finds no OptiX device and renders on AMD EPYC 9R14",
        ),
    ],
)
def test_up_stops_a_new_workstation_with_a_gpu_whose_card_is_left_idle(
    workspace: WorkspaceStandIn,
    drawn_by: dict[str, str],
    renders_on: list[dict[str, str]],
    left_idle: str,
) -> None:
    workspace.new_sandbox = lambda: with_a_gpu(drawn_by, renders_on)

    with pytest.raises(WorkstationError) as failure:
        up("bert", gpu=GPU)

    assert str(failure.value) == (
        f"The workstation has a GPU, RTX-PRO-6000, and {left_idle}: it pays for a "
        "card that does not do that work. The workstation was stopped, so it costs "
        "no more. Its output is at https://modal.com/id/sb-1."
    )
    assert workspace.running[APP_NAME, "bert"].terminated == [True]
    assert workspace.running[APP_NAME, "bert"].token_ports == []


def test_up_notes_a_card_left_idle_in_a_workstation_that_runs_and_leaves_it_running(
    workspace: WorkspaceStandIn,
) -> None:
    workspace.running[APP_NAME, "bert"] = with_a_gpu(DRAWN_IN_SOFTWARE)

    for gpu in (GPU, None):
        started = up("bert", gpu=gpu)

        assert started["note"] == (
            "The workstation has a GPU, RTX-PRO-6000, and Blender draws its window "
            "in software, with llvmpipe (LLVM 19.1.7, 256 bits): it pays for a card "
            "that does not do that work."
        )
        assert started["drawn_by"] == DRAWN_IN_SOFTWARE
    assert workspace.running[APP_NAME, "bert"].terminated == []


@pytest.mark.parametrize(
    "window",
    [
        {"drawn_by": DRAWN_IN_SOFTWARE, "renders_on": RENDERS_ON_THE_CPU},
        {"drawn_by": None, "renders_on": None},
        {},
    ],
)
def test_up_has_no_note_for_a_workstation_without_a_gpu_or_one_that_cannot_tell(
    workspace: WorkspaceStandIn, window: dict[str, Any]
) -> None:
    workspace.running[APP_NAME, "bert"] = SandboxStandIn(window=json.dumps(window))
    workspace.running[APP_NAME, "carla"] = SandboxStandIn(
        session=json.dumps(SESSION | {"gpu": GPU}),
        window=json.dumps({"drawn_by": None, "renders_on": None}),
    )

    assert up("bert")["note"] is None
    assert up("carla")["note"] is None


@pytest.mark.parametrize(
    "not_said",
    [{"cpu", "memory_mib"}, {"cpu"}, {"memory_mib"}],
    ids=["neither", "no cores", "no memory"],
)
def test_up_tells_no_cost_for_a_workstation_that_does_not_say_its_size(
    workspace: WorkspaceStandIn, not_said: set[str]
) -> None:
    session = {key: SESSION[key] for key in SESSION if key not in not_said}
    workspace.running[APP_NAME, "bert"] = SandboxStandIn(session=json.dumps(session))

    started = up("bert")

    assert started["dollars_per_hour"] is None
    assert started["dollars_per_hour_every_core_busy"] is None


def test_up_tells_the_command_that_stops_this_workstation(
    workspace: WorkspaceStandIn,
) -> None:
    assert up("agent-1.scene_2")["stop"] == "berd down --name agent-1.scene_2"


def test_up_tells_the_storage_the_running_workstation_was_started_with(
    workspace: WorkspaceStandIn,
) -> None:
    session = json.dumps(SESSION | {"volume": "scenes"})
    workspace.running[APP_NAME, "bert"] = SandboxStandIn(session=session)

    started = up("bert", volume="other")

    assert started["storage"] == "modal://scenes"
    assert workspace.created == []


def test_up_waits_until_the_workstation_is_ready(
    workspace: WorkspaceStandIn,
) -> None:
    up(ready_seconds=45)

    ((_, options),) = workspace.created
    probe = options["readiness_probe"]
    assert list(probe.exec_argv) == ["bash", "-c", ready_check()]
    assert workspace.running[APP_NAME, DEFAULT_NAME].waited_for == [45]


def test_up_tells_the_links_to_control_and_to_watch_and_when_the_workstation_ends(
    workspace: WorkspaceStandIn,
) -> None:
    started = up("bert")

    sandbox = workspace.running[APP_NAME, "bert"]
    assert sandbox.commands == [("cat", "/run/berd/session.json", "/run/berd/window")]
    assert sandbox.token_ports == [6080]
    assert started == {
        "workstation": "bert",
        "state": "running",
        "viewer": viewer_link(URL, f"{TOKEN}1", SESSION["control"]),
        "watch": viewer_link(URL, f"{TOKEN}1", SESSION["watch"], watch_only=True),
        "ends_at": "2026-11-27T20:15:17+00:00",
        "idle_minutes": 10,
        "storage": None,
        "gpu": None,
        "dollars_per_hour": 0.38,
        "dollars_per_hour_every_core_busy": 2.65,
        "drawn_by": None,
        "renders_on": None,
        "note": None,
        "stop": "berd down --name bert",
    }


@pytest.mark.parametrize(
    ("drawn_by", "renders_on"),
    [
        (DRAWN_IN_SOFTWARE, RENDERS_ON_THE_CPU),
        (DRAWN_BY_THE_CARD, RENDERS_ON_THE_CARD),
        (None, None),
    ],
)
def test_up_tells_what_blender_in_the_workstation_draws_and_renders_with(
    workspace: WorkspaceStandIn,
    drawn_by: dict[str, str] | None,
    renders_on: list[dict[str, str]] | None,
) -> None:
    window = json.dumps({"drawn_by": drawn_by, "renders_on": renders_on})
    workspace.running[APP_NAME, "bert"] = SandboxStandIn(window=window)

    started = up("bert")

    assert started["drawn_by"] == drawn_by
    assert started["renders_on"] == renders_on


def test_up_of_a_running_workstation_starts_no_second_one_and_tells_its_links_again(
    workspace: WorkspaceStandIn,
) -> None:
    first = up("bert")

    second = up("bert")

    assert len(workspace.created) == 1
    sandbox = workspace.running[APP_NAME, "bert"]
    assert sandbox.waited_for == [workstation.READY_SECONDS] * 2
    assert sandbox.terminated == []
    assert urlsplit(second["viewer"]).fragment == urlsplit(first["viewer"]).fragment
    assert second["ends_at"] == first["ends_at"]


def test_up_takes_the_workstation_another_up_started_at_the_same_moment(
    workspace: WorkspaceStandIn,
) -> None:
    workspace.started_meanwhile = SandboxStandIn()

    started = up("bert")

    assert workspace.created == []
    assert workspace.started_meanwhile.waited_for == [workstation.READY_SECONDS]
    assert started["state"] == "running"


def test_workstations_of_two_names_are_two_sandboxes(
    workspace: WorkspaceStandIn,
) -> None:
    up("bert")
    up("agent-1")

    assert [options["name"] for _, options in workspace.created] == ["bert", "agent-1"]


TOO_FAST = "App create rate limit exceeded. Please wait and retry."
OUT_OF_CREDIT = "The workspace has used all of its credit."
TRIES_AGAIN = (
    f"Modal limits how fast a workspace makes apps: {TOO_FAST} "
    "Trying again in {seconds} seconds.\n"
)


@pytest.fixture
def waited(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    waits: list[float] = []
    monkeypatch.setattr(modal_rate_limit, "wait_a_while", waits.append)
    return waits


def test_up_waits_and_tries_again_while_modal_says_apps_are_made_too_fast(
    workspace: WorkspaceStandIn,
    waited: list[float],
    capsys: pytest.CaptureFixture[str],
) -> None:
    workspace.refusals = [TOO_FAST, TOO_FAST]

    started = up("bert", "studio")

    assert started["state"] == "running"
    assert workspace.apps == [("studio", True)] * 3
    assert len(workspace.created) == 1
    assert waited == [10, 20]
    assert capsys.readouterr().err == (
        TRIES_AGAIN.format(seconds=10) + TRIES_AGAIN.format(seconds=20)
    )


def test_up_gives_up_with_what_modal_said_when_the_limit_does_not_lift(
    workspace: WorkspaceStandIn, waited: list[float]
) -> None:
    workspace.refusals = [TOO_FAST] * 10

    with pytest.raises(ResourceExhaustedError, match="App create rate limit exceeded"):
        up("bert")

    assert len(workspace.apps) == 4
    assert workspace.created == []
    assert waited == [10, 20, 30]


def test_waits_for_the_limit_fit_in_the_time_a_start_may_take() -> None:
    waits = sum(modal_rate_limit.WAITS_FOR_THE_RATE_LIMIT)

    assert waits < workstation.START_SECONDS


def test_up_does_not_wait_for_a_limit_that_waiting_does_not_lift(
    workspace: WorkspaceStandIn, waited: list[float]
) -> None:
    workspace.refusals = [OUT_OF_CREDIT]

    with pytest.raises(ResourceExhaustedError, match="used all of its credit"):
        up("bert")

    assert len(workspace.apps) == 1
    assert workspace.created == []
    assert waited == []


def test_up_command_tells_the_wait_on_stderr_and_the_json_stays_alone_on_stdout(
    workspace: WorkspaceStandIn,
    waited: list[float],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv(STORAGE_VARIABLE, raising=False)
    workspace.refusals = [TOO_FAST]

    status = main(["up", "--name", "bert"])

    captured = capsys.readouterr()
    assert status == 0
    assert json.loads(captured.out)["workstation"] == "bert"
    assert captured.err == TRIES_AGAIN.format(seconds=10)


def test_up_command_ends_in_one_line_when_the_limit_does_not_lift(
    workspace: WorkspaceStandIn,
    waited: list[float],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv(STORAGE_VARIABLE, raising=False)
    workspace.refusals = [TOO_FAST] * 10

    status = main(["up", "--name", "bert"])

    captured = capsys.readouterr()
    assert status == 1
    assert captured.out == ""
    assert captured.err.splitlines() == [
        *[TRIES_AGAIN.format(seconds=seconds).rstrip() for seconds in (10, 20, 30)],
        f"berd up: {TOO_FAST}",
    ]


def test_up_stops_a_workstation_whose_window_does_not_open_in_time(
    workspace: WorkspaceStandIn,
) -> None:
    workspace.new_sandbox = lambda: SandboxStandIn(
        not_ready=modal.exception.TimeoutError("Timeout expired")
    )

    with pytest.raises(WorkstationError) as failure:
        up("bert", ready_seconds=45)

    assert workspace.running[APP_NAME, "bert"].terminated == [True]
    assert str(failure.value) == (
        "Blender did not open its window in workstation bert within 45 seconds, "
        "so the workstation was stopped. Its output is at https://modal.com/id/sb-1."
    )


@pytest.mark.parametrize(
    "not_ready",
    [
        ConflictError("Sandbox has already terminated"),
        modal.exception.TimeoutError("Timeout expired"),
    ],
)
def test_up_tells_when_the_workstation_ended_before_its_viewer_was_ready(
    workspace: WorkspaceStandIn, not_ready: Exception
) -> None:
    workspace.new_sandbox = lambda: SandboxStandIn(not_ready=not_ready, exit_status=1)

    with pytest.raises(WorkstationError) as failure:
        up("bert")

    assert workspace.running[APP_NAME, "bert"].terminated == []
    assert str(failure.value) == (
        "Workstation bert ended before its viewer was ready. "
        "Its output is at https://modal.com/id/sb-1."
    )


def test_up_whose_wait_was_cut_short_says_that_the_workstation_ended_once_modal_says_so(
    workspace: WorkspaceStandIn,
) -> None:
    workspace.new_sandbox = lambda: SandboxStandIn(
        not_ready=ConflictError("Sandbox has already terminated")
    )

    with pytest.raises(workstation.NothingLeftError) as failure:
        up("bert", ready_seconds=45)

    assert workspace.running[APP_NAME, "bert"].terminated == [True]
    assert str(failure.value) == (
        "Workstation bert ended before its viewer was ready. "
        "Its output is at https://modal.com/id/sb-1."
    )


def test_up_for_a_workstation_that_ran_and_is_stopped_under_its_wait_says_that_it_ended(
    workspace: WorkspaceStandIn,
) -> None:
    up("bert")
    sandbox = workspace.running[APP_NAME, "bert"]
    sandbox.not_ready = ConflictError("Sandbox has already terminated")

    with pytest.raises(workstation.NothingLeftError) as failure:
        up("bert")

    assert str(failure.value) == (
        "Workstation bert ended before its viewer was ready. "
        "Its output is at https://modal.com/id/sb-1."
    )
    assert len(workspace.created) == 1


@pytest.mark.usefixtures("short_patience")
def test_up_whose_wait_was_cut_short_does_not_say_that_it_ended_when_modal_does_not_say_so(
    workspace: WorkspaceStandIn,
) -> None:
    workspace.new_sandbox = lambda: SandboxStandIn(
        not_ready=ConflictError("Sandbox has already terminated")
    )
    workspace.silence.never_answered = {TERMINATE}

    with pytest.raises(workstation.MayStillRunError) as failure:
        up("bert")

    assert str(failure.value) == (
        "Modal did not answer within 0.3 seconds when the end of the workstation "
        f"was waited for. {MAY_STILL_RUN}"
    )


def test_up_whose_workstation_is_stopped_by_a_down_from_elsewhere_says_that_it_ended(
    workspace: WorkspaceStandIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    sandbox = SandboxStandIn()
    workspace.new_sandbox = lambda: sandbox
    waits_for_the_window = threading.Event()
    stopped = threading.Event()
    stop_of_the_sandbox = sandbox.terminate

    def window_that_never_opens(*, timeout: int) -> None:
        waits_for_the_window.set()
        stopped.wait(HANG_SECONDS)
        raise ConflictError("Sandbox has already terminated")

    def stop_from_elsewhere(*, wait: bool = False) -> int | None:
        stopped.set()
        return stop_of_the_sandbox(wait=wait)

    monkeypatch.setattr(sandbox, "wait_until_ready", window_that_never_opens)
    monkeypatch.setattr(sandbox, "terminate", stop_from_elsewhere)
    monkeypatch.setattr(sandbox, "poll", lambda: None)
    start = workstation.in_the_background(lambda: up("bert"))
    assert waits_for_the_window.wait(HANG_SECONDS)

    answer = down("bert")

    assert answer == {"workstation": "bert", "state": "stopped"}
    failure = start.exception(HANG_SECONDS)
    assert isinstance(failure, workstation.NothingLeftError)
    assert str(failure) == (
        "Workstation bert ended before its viewer was ready. "
        "Its output is at https://modal.com/id/sb-1."
    )


def test_up_fails_with_what_the_workstation_said_when_its_session_cannot_be_read(
    workspace: WorkspaceStandIn,
) -> None:
    workspace.new_sandbox = lambda: SandboxStandIn(cannot_read=True)

    with pytest.raises(WorkstationError) as failure:
        up()

    assert str(failure.value) == (
        "cat /run/berd/session.json /run/berd/window failed in the "
        f"workstation: cat: no such file {WAS_STOPPED}"
    )
    assert workspace.running[APP_NAME, DEFAULT_NAME].terminated == [True]


@pytest.mark.usefixtures("short_patience")
@pytest.mark.parametrize(
    ("request_to_modal", "line"),
    [
        (
            LOOKUP_OF_THE_WORKSTATION,
            "Modal did not answer within 0.3 seconds when workstation bert was looked "
            "for. Nothing was started. Try again.",
        ),
        (
            LOOKUP_OF_THE_APP,
            f"{NOT_STARTED_IN_TIME} Nothing was started. Try again.",
        ),
        (
            BUILD_OF_THE_IMAGE,
            f"{NOT_STARTED_IN_TIME} Nothing was started. Try again.",
        ),
        (START, f"{NOT_STARTED_IN_TIME} {MAY_STILL_RUN}"),
        (
            WAIT_UNTIL_READY,
            "Modal did not answer within 0.3 seconds when the window of Blender was "
            f"waited for. {WAS_STOPPED}",
        ),
        (
            COMMAND_IN_THE_SANDBOX,
            "Modal did not answer within 0.3 seconds when the session of the "
            f"workstation was read. {WAS_STOPPED}",
        ),
        (
            CONNECT_TOKEN,
            "Modal did not answer within 0.3 seconds when a link to the workstation "
            f"was asked for. {WAS_STOPPED}",
        ),
    ],
)
def test_up_whose_request_modal_never_answers_fails_in_time_and_says_what_is_left(
    workspace: WorkspaceStandIn, request_to_modal: str, line: str
) -> None:
    workspace.silence.never_answered = {request_to_modal}
    began = time.monotonic()

    with pytest.raises(WorkstationError) as failure:
        up("bert", ready_seconds=0)

    assert time.monotonic() - began < HANG_SECONDS / 2
    assert str(failure.value) == line
    may_still_run = isinstance(failure.value, workstation.MayStillRunError)
    assert may_still_run is line.endswith(MAY_STILL_RUN)


@pytest.mark.usefixtures("short_patience")
@pytest.mark.parametrize(
    ("request_to_modal", "what", "left"),
    [
        (POLL, "the workstation was asked whether it has ended", WAS_STOPPED),
        (
            TERMINATE,
            "the workstation was to be stopped, because Blender did not open its "
            "window",
            MAY_STILL_RUN,
        ),
    ],
)
def test_up_that_modal_never_answers_about_a_window_that_did_not_open_says_what_is_left(
    workspace: WorkspaceStandIn, request_to_modal: str, what: str, left: str
) -> None:
    workspace.new_sandbox = lambda: SandboxStandIn(
        not_ready=modal.exception.TimeoutError("Timeout expired")
    )
    workspace.silence.never_answered = {request_to_modal}

    with pytest.raises(WorkstationError) as failure:
        up("bert", ready_seconds=0)

    assert str(failure.value) == (
        f"Modal did not answer within 0.3 seconds when {what}. {left}"
    )
    may_still_run = isinstance(failure.value, workstation.MayStillRunError)
    assert may_still_run is (left == MAY_STILL_RUN)


@pytest.mark.usefixtures("short_patience")
@pytest.mark.parametrize(
    ("request_to_modal", "what"),
    [
        (WAIT_UNTIL_READY, "the window of Blender was waited for"),
        (COMMAND_IN_THE_SANDBOX, "the session of the workstation was read"),
        (CONNECT_TOKEN, "a link to the workstation was asked for"),
    ],
)
def test_up_of_a_running_workstation_that_modal_never_answers_about_leaves_it_running(
    workspace: WorkspaceStandIn, request_to_modal: str, what: str
) -> None:
    up("bert", ready_seconds=0)
    sandbox = workspace.running[APP_NAME, "bert"]
    workspace.silence.never_answered = {request_to_modal}

    with pytest.raises(WorkstationError) as failure:
        up("bert", ready_seconds=0)

    assert str(failure.value) == (
        f"Modal did not answer within 0.3 seconds when {what}. {BERT_RUNS}"
    )
    assert sandbox.terminated == []


@pytest.mark.usefixtures("short_patience")
def test_up_again_after_a_start_that_modal_did_not_answer_starts_anew(
    workspace: WorkspaceStandIn,
) -> None:
    workspace.silence.never_answered = {CONNECT_TOKEN}
    with pytest.raises(WorkstationError):
        up("bert", ready_seconds=0)
    workspace.silence.never_answered = set()

    started = up("bert", ready_seconds=0)

    assert started["state"] == "running"
    assert len(workspace.created) == 2


@pytest.mark.usefixtures("short_patience")
@pytest.mark.parametrize(
    ("request_to_modal", "line"),
    [
        (
            LOOKUP_OF_THE_WORKSTATION,
            "Modal did not answer within 0.3 seconds when workstation bert was looked "
            "for. Nothing was stopped. Try again.",
        ),
        (
            TERMINATE,
            "Modal did not answer within 0.3 seconds when workstation bert was to be "
            "stopped. It may still run and cost: run `berd down --name bert` again.",
        ),
    ],
)
def test_down_whose_request_modal_never_answers_fails_in_time_and_says_what_may_run(
    workspace: WorkspaceStandIn, request_to_modal: str, line: str
) -> None:
    up("bert")
    workspace.silence.never_answered = {request_to_modal}
    began = time.monotonic()

    with pytest.raises(WorkstationError) as failure:
        down("bert")

    assert time.monotonic() - began < HANG_SECONDS / 2
    assert str(failure.value) == line


NO_MACHINE_YET = (
    "Modal has no machine with an RTX-PRO-6000 for workstation bert yet. The start "
    "waits for one, which costs nothing, and gives up after 10 minutes."
)
WITH_A_GPU = json.dumps(SESSION | {"gpu": GPU})


def listed_within(listed: Callable[[], bool], seconds: float = HANG_SECONDS) -> bool:
    gives_up_at = time.monotonic() + seconds
    while listed() and time.monotonic() < gives_up_at:
        time.sleep(0.01)
    return listed()


def no_machine_for(workspace: WorkspaceStandIn) -> SandboxStandIn:
    sandbox = SandboxStandIn(session=WITH_A_GPU)
    workspace.new_sandbox = lambda: sandbox
    workspace.has_a_machine.clear()
    return sandbox


def ctrl_c(*_: object, **__: object) -> None:
    raise KeyboardInterrupt


def test_up_builds_the_image_in_the_app_before_it_asks_modal_for_the_sandbox(
    workspace: WorkspaceStandIn,
) -> None:
    up("bert")

    ((_, options),) = workspace.created
    assert workspace.asked_modal == [BUILD_OF_THE_IMAGE, START]
    assert options["image"] == pinned_blenders(WORKER_PLATFORM)[0]


def test_image_of_a_workstation_is_built_in_the_app_of_the_workstations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[tuple[Any, str | None]] = []
    blender = pinned_blenders(WORKER_PLATFORM)[0]

    def image_of(blender: Any, gpu: str | None = None) -> SimpleNamespace:
        asked.append((blender, gpu))
        return SimpleNamespace(build=lambda app: f"built in {app}")

    monkeypatch.setattr(workstation, "workstation_image", image_of)

    built = workstation.built_image(blender, GPU, "the app")

    assert built == "built in the app"
    assert asked == [(blender, GPU)]


def test_up_tells_how_long_the_workstation_has_no_machine_and_then_that_it_has_one(
    workspace: WorkspaceStandIn,
) -> None:
    no_machine_for(workspace)
    told: list[float | None] = []

    def tell(seconds: float | None) -> None:
        told.append(seconds)
        if len(told) == 3:
            workspace.has_a_machine.set()

    started = up("bert", gpu=GPU, without_a_machine=tell)

    *seconds, at_last = told
    assert started["state"] == "running"
    assert at_last is None
    assert len(seconds) >= 3
    assert seconds == sorted(seconds)
    assert 0 < seconds[0] < seconds[2]


def test_up_tells_of_no_wait_when_modal_has_a_machine_at_once(
    workspace: WorkspaceStandIn,
) -> None:
    workspace.new_sandbox = lambda: SandboxStandIn(session=WITH_A_GPU)
    told: list[float | None] = []

    up("bert", gpu=GPU, without_a_machine=told.append)

    assert told == []


def test_up_gives_up_a_start_that_gets_no_machine_in_time_and_leaves_nothing_to_start(
    workspace: WorkspaceStandIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workstation, "MACHINE_MINUTES", PATIENCE / 60)
    sandbox = no_machine_for(workspace)
    told: list[float | None] = []
    began = time.monotonic()

    with pytest.raises(WorkstationError) as failure:
        up("bert", gpu=GPU, without_a_machine=told.append)

    took = time.monotonic() - began
    assert str(failure.value) == (
        "Workstation bert never started: Modal had no machine with an "
        "RTX-PRO-6000 for it within 0.005 minutes, so the start was stopped. "
        "Nothing runs and nothing costs. Try again later, or start it without "
        "a GPU."
    )
    assert PATIENCE <= took < HANG_SECONDS / 2
    assert sandbox.terminated == [True]
    assert sandbox.waited_for == []
    assert told and None not in told
    workspace.has_a_machine.set()
    assert not listed_within(lambda: (APP_NAME, "bert") in workspace.running)


def test_up_without_a_gpu_tells_of_no_wait_and_has_no_limit_for_a_machine(
    workspace: WorkspaceStandIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workstation, "MACHINE_MINUTES", PATIENCE / 6 / 60)
    workspace.has_a_machine.clear()
    threading.Timer(PATIENCE, workspace.has_a_machine.set).start()
    told: list[float | None] = []

    started = up("bert", without_a_machine=told.append)

    assert started["state"] == "running"
    assert told == []


@pytest.mark.usefixtures("short_patience")
def test_up_without_a_gpu_that_modal_does_not_answer_in_time_stops_what_it_asked_for(
    workspace: WorkspaceStandIn,
) -> None:
    sandbox = SandboxStandIn()
    workspace.new_sandbox = lambda: sandbox
    workspace.has_a_machine.clear()
    told: list[float | None] = []

    with pytest.raises(WorkstationError) as failure:
        up("bert", without_a_machine=told.append)

    assert str(failure.value) == f"{NOT_STARTED_IN_TIME} {WAS_STOPPED}"
    assert sandbox.terminated == [True]
    assert told == []


def test_up_gives_a_machine_ten_minutes_which_is_what_a_chunk_of_a_job_gets() -> None:
    assert workstation.MACHINE_MINUTES == DEFAULT_START_MINUTES == 10


def test_up_counts_the_wait_for_a_machine_from_when_the_image_is_built(
    workspace: WorkspaceStandIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workstation, "MACHINE_MINUTES", PATIENCE * 2 / 3 / 60)
    workspace.build_seconds = PATIENCE
    no_machine_for(workspace)
    told: list[float | None] = []

    def tell(seconds: float | None) -> None:
        told.append(seconds)
        workspace.has_a_machine.set()

    started = up("bert", gpu=GPU, without_a_machine=tell)

    assert started["state"] == "running"
    assert told[0] is not None
    assert told[0] < PATIENCE
    assert told[-1] is None


@pytest.mark.usefixtures("short_patience")
def test_up_gives_a_machine_its_own_time_and_not_the_time_a_build_may_take(
    workspace: WorkspaceStandIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workstation, "MACHINE_MINUTES", HANG_SECONDS / 60)
    no_machine_for(workspace)
    threading.Timer(2 * START_PATIENCE, workspace.has_a_machine.set).start()

    started = up("bert", gpu=GPU, without_a_machine=lambda seconds: None)

    assert started["state"] == "running"


@pytest.mark.usefixtures("short_patience")
def test_up_tells_of_no_wait_while_modal_does_not_have_the_workstation_under_its_name(
    workspace: WorkspaceStandIn,
) -> None:
    workspace.silence.never_answered = {START}
    told: list[float | None] = []

    with pytest.raises(WorkstationError) as failure:
        up("bert", gpu=GPU, without_a_machine=told.append)

    assert str(failure.value) == f"{NOT_STARTED_IN_TIME} {MAY_STILL_RUN}"
    assert told == []
    assert workspace.running == {}


def test_up_leaves_a_workstation_of_its_name_that_another_call_starts_while_it_builds(
    workspace: WorkspaceStandIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    of_the_other_call = SandboxStandIn()
    build = workspace.built_image
    told: list[float | None] = []

    def build_while_another_call_starts(blender: Any, gpu: str | None, app: str) -> Any:
        workspace.running[APP_NAME, "bert"] = of_the_other_call
        return build(blender, gpu, app)

    monkeypatch.setattr(workstation, "built_image", build_while_another_call_starts)
    workspace.build_seconds = PATIENCE

    started = up("bert", without_a_machine=told.append)

    assert started["state"] == "running"
    assert told == []
    assert workspace.created == []
    assert of_the_other_call.terminated == []


def test_up_leaves_the_workstation_of_another_call_when_it_is_ended_itself(
    workspace: WorkspaceStandIn,
) -> None:
    of_the_other_call = SandboxStandIn(not_ready=KeyboardInterrupt())
    workspace.started_meanwhile = of_the_other_call

    with pytest.raises(KeyboardInterrupt):
        up("bert")

    assert workspace.created == []
    assert of_the_other_call.terminated == []


@pytest.mark.usefixtures("short_patience")
def test_up_that_cannot_stop_a_start_that_got_no_machine_says_that_it_may_still_run(
    workspace: WorkspaceStandIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workstation, "MACHINE_MINUTES", PATIENCE / 60)
    no_machine_for(workspace)
    workspace.silence.never_answered = {TERMINATE}

    with pytest.raises(workstation.MayStillRunError) as failure:
        up("bert", gpu=GPU)

    assert str(failure.value) == (
        "Workstation bert never started: Modal had no machine with an RTX-PRO-6000 "
        f"for it within 0.005 minutes. {MAY_STILL_RUN}"
    )


def test_up_of_a_workstation_that_is_stopped_while_it_has_no_machine_says_so(
    workspace: WorkspaceStandIn,
) -> None:
    sandbox = no_machine_for(workspace)

    with pytest.raises(WorkstationError) as failure:
        up(
            "bert",
            gpu=GPU,
            without_a_machine=lambda seconds: sandbox.terminate(wait=True),
        )

    assert str(failure.value) == (
        "Workstation bert ended before Modal had a machine with an RTX-PRO-6000 for "
        "it: Sandbox was cancelled by user"
    )


def test_up_that_is_stopped_at_ctrl_c_while_it_has_no_machine_ends_the_start(
    workspace: WorkspaceStandIn,
) -> None:
    sandbox = no_machine_for(workspace)

    with pytest.raises(WorkstationError) as failure:
        up("bert", gpu=GPU, without_a_machine=ctrl_c)

    assert str(failure.value) == f"{STOPPED_AT_CTRL_C} {NOTHING_RUNS}"
    assert sandbox.terminated == [True]


def test_up_that_is_stopped_at_ctrl_c_the_moment_its_machine_is_there_stops_it_first(
    workspace: WorkspaceStandIn,
) -> None:
    sandbox = no_machine_for(workspace)

    def ctrl_c_when_the_machine_is_there(seconds: float | None) -> None:
        if seconds is None:
            raise KeyboardInterrupt
        workspace.has_a_machine.set()

    with pytest.raises(WorkstationError) as failure:
        up("bert", gpu=GPU, without_a_machine=ctrl_c_when_the_machine_is_there)

    assert str(failure.value) == f"{STOPPED_AT_CTRL_C} {NOTHING_RUNS}"
    assert sandbox.terminated == [True]


@pytest.mark.usefixtures("short_patience")
def test_up_that_cannot_stop_what_it_asked_for_at_ctrl_c_does_not_say_that_nothing_runs(
    workspace: WorkspaceStandIn,
) -> None:
    no_machine_for(workspace)
    workspace.silence.never_answered = {TERMINATE}

    with pytest.raises(workstation.MayStillRunError) as failure:
        up("bert", gpu=GPU, without_a_machine=ctrl_c)

    assert str(failure.value) == f"{STOPPED_AT_CTRL_C} {MAY_STILL_RUN}"


@pytest.mark.parametrize(
    ("gpu", "session"), [(None, json.dumps(SESSION)), (GPU, WITH_A_GPU)]
)
def test_up_that_is_stopped_at_ctrl_c_while_blender_starts_stops_the_workstation(
    workspace: WorkspaceStandIn, gpu: str | None, session: str
) -> None:
    sandbox = SandboxStandIn(session=session, not_ready=KeyboardInterrupt())
    workspace.new_sandbox = lambda: sandbox

    with pytest.raises(WorkstationError) as failure:
        up("bert", gpu=gpu)

    assert str(failure.value) == f"{STOPPED_AT_CTRL_C} {NOTHING_RUNS}"
    assert sandbox.terminated == [True]


@pytest.mark.parametrize("step", ["exec", "create_connect_token"])
def test_up_that_is_stopped_at_ctrl_c_once_its_window_is_open_stops_the_workstation(
    workspace: WorkspaceStandIn, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    sandbox = SandboxStandIn()
    monkeypatch.setattr(sandbox, step, ctrl_c)
    workspace.new_sandbox = lambda: sandbox

    with pytest.raises(WorkstationError) as failure:
        up("bert")

    assert str(failure.value) == f"{STOPPED_AT_CTRL_C} {NOTHING_RUNS}"
    assert sandbox.terminated == [True]


def test_up_that_is_stopped_at_ctrl_c_before_its_answer_is_whole_stops_the_workstation(
    workspace: WorkspaceStandIn,
) -> None:
    sandbox = SandboxStandIn()
    workspace.new_sandbox = lambda: sandbox

    with pytest.raises(WorkstationError) as failure:
        up("bert", before_the_answer=ctrl_c)

    assert str(failure.value) == f"{STOPPED_AT_CTRL_C} {NOTHING_RUNS}"
    assert sandbox.terminated == [True]


def test_up_that_is_stopped_at_ctrl_c_while_the_image_builds_asks_modal_for_nothing(
    workspace: WorkspaceStandIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace.silence.never_answered = {BUILD_OF_THE_IMAGE}
    monkeypatch.setattr(workstation, "wait_for", ctrl_c)

    with pytest.raises(WorkstationError) as failure:
        up("bert")

    workspace.silence.over.set()
    assert str(failure.value) == f"{STOPPED_AT_CTRL_C} {NOTHING_RUNS}"
    assert listed_within(lambda: START not in workspace.asked_modal, PATIENCE)
    assert workspace.created == []


def test_up_that_is_stopped_at_ctrl_c_while_modal_is_asked_says_that_it_may_still_run(
    workspace: WorkspaceStandIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace.silence.never_answered = {START}
    looks: list[tuple[str, str]] = []

    def look(app_name: str, name: str) -> None:
        looks.append((app_name, name))
        if len(looks) == 1:
            raise KeyboardInterrupt

    monkeypatch.setattr(workstation, "looked_for", look)

    with pytest.raises(workstation.MayStillRunError) as failure:
        up("bert", "studio", gpu=GPU)

    assert str(failure.value) == f"{STOPPED_AT_CTRL_C} {MAY_STILL_RUN}"
    assert set(looks) == {("studio", "bert")}
    assert len(looks) > 1


def test_up_that_is_ended_as_modal_answers_stops_the_workstation_modal_just_made(
    workspace: WorkspaceStandIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    sandbox = SandboxStandIn()
    workspace.new_sandbox = lambda: sandbox
    wait_for = workstation.wait_for
    waits: list[float | None] = []

    def ctrl_c_once_modal_answered(starts: Any, timeout: float | None = None) -> Any:
        waits.append(timeout)
        done = wait_for(starts, timeout=HANG_SECONDS)
        if len(waits) == 1:
            raise KeyboardInterrupt
        return done

    monkeypatch.setattr(workstation, "wait_for", ctrl_c_once_modal_answered)

    with pytest.raises(WorkstationError) as failure:
        up("bert")

    assert str(failure.value) == f"{STOPPED_AT_CTRL_C} {NOTHING_RUNS}"
    assert sandbox.terminated == [True]
    assert sandbox.waited_for == []


def test_up_that_is_ended_as_another_call_takes_the_name_leaves_that_workstation(
    workspace: WorkspaceStandIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    of_the_other_call = SandboxStandIn()
    workspace.started_meanwhile = of_the_other_call
    wait_for = workstation.wait_for
    waits: list[float | None] = []

    def ctrl_c_once_modal_refused(starts: Any, timeout: float | None = None) -> Any:
        waits.append(timeout)
        done = wait_for(starts, timeout=HANG_SECONDS)
        if len(waits) == 1:
            raise KeyboardInterrupt
        return done

    monkeypatch.setattr(workstation, "wait_for", ctrl_c_once_modal_refused)

    with pytest.raises(WorkstationError) as failure:
        up("bert")

    assert str(failure.value) == f"{STOPPED_AT_CTRL_C} {NOTHING_RUNS}"
    assert of_the_other_call.terminated == []


def test_up_whose_request_fails_stops_the_workstation_modal_made_all_the_same(
    workspace: WorkspaceStandIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    sandbox = SandboxStandIn()

    def made_and_lost(*command: str, **options: Any) -> None:
        workspace.running[APP_NAME, "bert"] = sandbox
        raise modal.exception.ConnectionError("The connection broke.")

    monkeypatch.setattr(modal.Sandbox, "create", made_and_lost)

    with pytest.raises(WorkstationError) as failure:
        up("bert")

    assert str(failure.value) == f"The connection broke. {WAS_STOPPED}"
    assert sandbox.terminated == [True]


@pytest.mark.parametrize("lookup", ["is not answered", "is refused"])
def test_up_whose_request_fails_says_that_it_may_run_when_modal_cannot_say_what_it_made(
    workspace: WorkspaceStandIn, monkeypatch: pytest.MonkeyPatch, lookup: str
) -> None:
    sandbox = SandboxStandIn()
    look = modal.Sandbox.from_name

    def refused(app_name: str, name: str) -> None:
        raise modal.exception.InternalError("Modal is having a bad time")

    def made_and_lost(*command: str, **options: Any) -> None:
        workspace.running[APP_NAME, "bert"] = sandbox
        if lookup == "is refused":
            monkeypatch.setattr(modal.Sandbox, "from_name", refused)
        else:
            workspace.silence.never_answered = {LOOKUP_OF_THE_WORKSTATION}
        raise modal.exception.ConnectionError("The connection broke.")

    monkeypatch.setattr(modal.Sandbox, "create", made_and_lost)

    with pytest.raises(workstation.MayStillRunError) as failure:
        up("bert")

    monkeypatch.setattr(modal.Sandbox, "from_name", look)
    assert str(failure.value) == f"The connection broke. {MAY_STILL_RUN}"
    assert sandbox.terminated == []


def test_up_that_is_stopped_at_ctrl_c_as_its_request_fails_does_not_say_that_nothing_runs(
    workspace: WorkspaceStandIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    wait_for = workstation.wait_for
    waits: list[float | None] = []

    def made_and_lost(*command: str, **options: Any) -> None:
        workspace.running[APP_NAME, "bert"] = SandboxStandIn()
        workspace.silence.never_answered = {LOOKUP_OF_THE_WORKSTATION}
        raise modal.exception.ConnectionError("The connection broke.")

    def ctrl_c_once_the_request_failed(
        starts: Any, timeout: float | None = None
    ) -> Any:
        waits.append(timeout)
        done = wait_for(starts, timeout=HANG_SECONDS)
        if len(waits) == 1:
            raise KeyboardInterrupt
        return done

    monkeypatch.setattr(modal.Sandbox, "create", made_and_lost)
    monkeypatch.setattr(workstation, "wait_for", ctrl_c_once_the_request_failed)

    with pytest.raises(workstation.MayStillRunError) as failure:
        up("bert")

    assert str(failure.value) == f"{STOPPED_AT_CTRL_C} {MAY_STILL_RUN}"


def test_up_whose_request_fails_and_made_nothing_says_only_what_modal_said(
    workspace: WorkspaceStandIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused(*command: str, **options: Any) -> None:
        raise modal.exception.InvalidError("Invalid Sandbox name.")

    monkeypatch.setattr(modal.Sandbox, "create", refused)

    with pytest.raises(InvalidError, match="Invalid Sandbox name"):
        up("bert")


def test_up_that_loses_its_token_on_the_way_says_so_as_modal_does(
    workspace: WorkspaceStandIn,
) -> None:
    workspace.new_sandbox = lambda: SandboxStandIn(
        not_ready=AuthError("Token missing.")
    )

    with pytest.raises(AuthError, match="Token missing"):
        up("bert")


def test_up_that_is_told_to_end_as_modal_answers_does_not_wait_for_the_window(
    workspace: WorkspaceStandIn,
) -> None:
    sandbox = SandboxStandIn()
    ended = threading.Event()

    def made_as_the_start_is_told_to_end() -> SandboxStandIn:
        ended.set()
        return sandbox

    workspace.new_sandbox = made_as_the_start_is_told_to_end

    with pytest.raises(workstation.StartEndedError):
        up("bert", ended=ended)

    assert sandbox.waited_for == []
    assert sandbox.terminated == [True]


def test_up_stops_the_workstation_it_made_when_its_answer_cannot_be_made_whole(
    workspace: WorkspaceStandIn,
) -> None:
    sandbox = SandboxStandIn()
    workspace.new_sandbox = lambda: sandbox

    def cannot_open(answer: dict[str, Any]) -> dict[str, Any]:
        raise WorkstationError("The scene could not be opened.")

    with pytest.raises(WorkstationError) as failure:
        up("bert", before_the_answer=cannot_open)

    assert str(failure.value) == f"The scene could not be opened. {WAS_STOPPED}"
    assert sandbox.terminated == [True]


def test_up_leaves_a_workstation_that_ran_already_when_it_is_ended_before_its_answer(
    workspace: WorkspaceStandIn,
) -> None:
    up("bert")
    sandbox = workspace.running[APP_NAME, "bert"]

    with pytest.raises(KeyboardInterrupt):
        up("bert", before_the_answer=ctrl_c)

    assert sandbox.terminated == []


def test_up_puts_what_is_done_before_the_answer_into_the_answer(
    workspace: WorkspaceStandIn,
) -> None:
    started = up("bert", before_the_answer=lambda answer: answer | {"scene": "one"})
    again = up("bert", before_the_answer=lambda answer: answer | {"scene": "two"})

    assert (started["scene"], again["scene"]) == ("one", "two")
    assert started["state"] == again["state"] == "running"


def test_up_that_is_told_to_end_while_it_has_no_machine_stops_what_it_asked_for(
    workspace: WorkspaceStandIn,
) -> None:
    sandbox = no_machine_for(workspace)
    ended = threading.Event()

    with pytest.raises(workstation.StartEndedError) as failure:
        up(
            "bert",
            gpu=GPU,
            ended=ended,
            without_a_machine=lambda seconds: ended.set(),
        )

    assert str(failure.value) == (
        f"The start of workstation bert was stopped. {NOTHING_RUNS}"
    )
    assert sandbox.terminated == [True]


def test_up_that_is_told_to_end_while_modal_is_asked_says_that_it_may_still_run(
    workspace: WorkspaceStandIn,
) -> None:
    workspace.silence.never_answered = {START}
    ended = threading.Event()
    threading.Timer(PATIENCE / 3, ended.set).start()

    with pytest.raises(workstation.MayStillRunError) as failure:
        up("bert", ended=ended)

    assert str(failure.value) == (
        f"The start of workstation bert was stopped. {MAY_STILL_RUN}"
    )
    assert workspace.created == []


def test_stop_tool_does_not_say_stopped_for_a_workstation_modal_is_still_asked_for(
    workspace: WorkspaceStandIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(STORAGE_VARIABLE, "modal://scenes")
    monkeypatch.setattr(workstation, "volume_named", VolumeStandIn)
    workspace.silence.never_answered = {START}
    workstation_tools.start(wait=PATIENCE)
    name = workstation.default_name()

    answer = workstation_tools.stop(wait=HANG_SECONDS)
    made_by_then = list(workspace.running)
    workspace.silence.over.set()
    made_later = not listed_within(lambda: (APP_NAME, name) not in workspace.running)
    again = workstation_tools.stop(wait=HANG_SECONDS)

    assert answer == workstation_tools.may_still_start(name)
    assert made_by_then == []
    assert made_later
    assert again == {"workstation": name, "state": "stopped"}
    assert workspace.running[APP_NAME, name].terminated == [True]


@pytest.mark.parametrize("modal_says_it_ended", [False, True])
def test_up_that_is_told_to_end_while_blender_starts_says_that_it_was_stopped(
    workspace: WorkspaceStandIn,
    monkeypatch: pytest.MonkeyPatch,
    modal_says_it_ended: bool,
) -> None:
    sandbox = SandboxStandIn(exit_status=137 if modal_says_it_ended else None)
    workspace.new_sandbox = lambda: sandbox
    ended = threading.Event()

    def stopped_from_outside(*, timeout: int) -> None:
        ended.set()
        raise ConflictError("Sandbox has already terminated")

    monkeypatch.setattr(sandbox, "wait_until_ready", stopped_from_outside)

    with pytest.raises(workstation.StartEndedError) as failure:
        up("bert", ended=ended)

    assert str(failure.value) == (
        f"The start of workstation bert was stopped. {NOTHING_RUNS}"
    )
    assert sandbox.terminated[-1] is True


@pytest.mark.usefixtures("short_patience")
def test_up_that_is_told_to_end_does_not_say_that_nothing_runs_when_modal_does_not_say_so(
    workspace: WorkspaceStandIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    sandbox = SandboxStandIn(exit_status=137)
    workspace.new_sandbox = lambda: sandbox
    ended = threading.Event()

    def stopped_from_outside(*, timeout: int) -> None:
        ended.set()
        workspace.silence.never_answered = {TERMINATE}
        raise ConflictError("Sandbox has already terminated")

    monkeypatch.setattr(sandbox, "wait_until_ready", stopped_from_outside)

    with pytest.raises(workstation.MayStillRunError) as failure:
        up("bert", ended=ended)

    assert str(failure.value) == (
        f"The start of workstation bert was stopped. {MAY_STILL_RUN}"
    )


@pytest.mark.usefixtures("short_patience")
@pytest.mark.parametrize(
    ("the_second_stop_is_answered", "left"),
    [(False, MAY_STILL_RUN), (True, WAS_STOPPED)],
    ids=["nor the stop after it", "the stop after it is answered"],
)
def test_up_that_is_told_to_end_names_no_window_when_modal_does_not_answer_its_stop(
    workspace: WorkspaceStandIn,
    monkeypatch: pytest.MonkeyPatch,
    the_second_stop_is_answered: bool,
    left: str,
) -> None:
    sandbox = SandboxStandIn()
    workspace.new_sandbox = lambda: sandbox
    ended = threading.Event()
    stop_of_the_sandbox = sandbox.terminate
    stops: list[bool] = []

    def stopped_from_outside(*, timeout: int) -> None:
        ended.set()
        raise ConflictError("Sandbox has already terminated")

    def stop_that_is_not_answered_at_first(*, wait: bool = False) -> int | None:
        stops.append(wait)
        if len(stops) == 1 or not the_second_stop_is_answered:
            workspace.silence.over.wait(HANG_SECONDS)
        return stop_of_the_sandbox(wait=wait)

    monkeypatch.setattr(sandbox, "wait_until_ready", stopped_from_outside)
    monkeypatch.setattr(sandbox, "terminate", stop_that_is_not_answered_at_first)

    with pytest.raises(WorkstationError) as failure:
        up("bert", ended=ended)

    assert str(failure.value) == (
        "Modal did not answer within 0.3 seconds when the end of the workstation "
        f"was waited for. {left}"
    )
    assert "window" not in str(failure.value)


def test_up_that_is_told_to_end_as_its_wait_for_a_machine_is_cancelled_says_that_it_was_stopped(
    workspace: WorkspaceStandIn,
) -> None:
    sandbox = no_machine_for(workspace)
    ended = threading.Event()

    def stopped_from_outside(seconds: float | None) -> None:
        sandbox.terminate(wait=True)
        ended.set()

    with pytest.raises(workstation.StartEndedError) as failure:
        up("bert", gpu=GPU, ended=ended, without_a_machine=stopped_from_outside)

    assert str(failure.value) == (
        f"The start of workstation bert was stopped. {NOTHING_RUNS}"
    )


def test_stop_tool_during_the_start_of_blender_has_the_start_say_that_it_was_stopped(
    workspace: WorkspaceStandIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(STORAGE_VARIABLE, "modal://scenes")
    monkeypatch.setattr(workstation, "volume_named", VolumeStandIn)
    sandbox = SandboxStandIn()
    workspace.new_sandbox = lambda: sandbox
    waits_for_the_window = threading.Event()
    stopped = threading.Event()
    stop_of_the_sandbox = sandbox.terminate

    def window_that_never_opens(*, timeout: int) -> None:
        waits_for_the_window.set()
        stopped.wait(HANG_SECONDS)
        raise ConflictError("Sandbox has already terminated")

    def stop_of_the_tool(*, wait: bool = False) -> int | None:
        stopped.set()
        return stop_of_the_sandbox(wait=wait)

    monkeypatch.setattr(sandbox, "wait_until_ready", window_that_never_opens)
    monkeypatch.setattr(sandbox, "terminate", stop_of_the_tool)
    workstation_tools.start(wait=PATIENCE)
    name = workstation.default_name()
    (start,) = workstation_tools.UNDER_WAY.starts.values()
    assert waits_for_the_window.wait(HANG_SECONDS)

    answer = workstation_tools.stop(wait=HANG_SECONDS)

    assert answer == {"workstation": name, "state": "stopped"}
    assert str(start.exception(HANG_SECONDS)) == (
        f"The start of workstation {name} was stopped. {NOTHING_RUNS}"
    )


def test_up_that_is_told_to_end_while_the_image_builds_asks_modal_for_nothing(
    workspace: WorkspaceStandIn,
) -> None:
    workspace.build_seconds = PATIENCE
    ended = threading.Event()
    threading.Timer(PATIENCE / 3, ended.set).start()

    with pytest.raises(workstation.StartEndedError) as failure:
        up("bert", ended=ended)

    assert str(failure.value) == (
        f"The start of workstation bert was stopped. {NOTHING_RUNS}"
    )
    assert listed_within(lambda: START not in workspace.asked_modal, 2 * PATIENCE)
    assert workspace.created == []


def test_up_that_is_told_to_end_before_its_answer_is_whole_stops_the_workstation(
    workspace: WorkspaceStandIn,
) -> None:
    sandbox = SandboxStandIn()
    workspace.new_sandbox = lambda: sandbox
    ended = threading.Event()

    def told_to_end(answer: dict[str, Any]) -> dict[str, Any]:
        ended.set()
        return answer

    with pytest.raises(workstation.StartEndedError):
        up("bert", ended=ended, before_the_answer=told_to_end)

    assert sandbox.terminated == [True]


def test_start_that_is_ended_does_not_fill_the_exit_with_the_tracebacks_of_modals_client(
    workspace: WorkspaceStandIn, caplog: pytest.LogCaptureFixture
) -> None:
    asyncio_log = logging.getLogger("asyncio")
    asyncio_log.removeFilter(NOT_ABOUT_WORK_LEFT_BEHIND)
    no_machine_for(workspace)
    with pytest.raises(WorkstationError):
        up("bert", gpu=GPU, without_a_machine=ctrl_c)

    with caplog.at_level(logging.ERROR, logger="asyncio"):
        asyncio_log.error(SHUTDOWN_WITH_WORK_LEFT)
        asyncio_log.error("another error of asyncio")

    assert caplog.messages == ["another error of asyncio"]


def test_look_for_a_workstation_that_modal_does_not_answer_finds_none_in_time(
    workspace: WorkspaceStandIn,
) -> None:
    workspace.running[APP_NAME, "bert"] = SandboxStandIn()
    workspace.silence.never_answered = {LOOKUP_OF_THE_WORKSTATION}
    began = time.monotonic()

    found = workstation.looked_for(APP_NAME, "bert")

    assert found is None
    assert time.monotonic() - began < HANG_SECONDS / 2


def test_look_for_a_workstation_that_modal_refuses_finds_none(
    workspace: WorkspaceStandIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused(app_name: str, name: str) -> None:
        raise modal.exception.InternalError("Modal is having a bad time")

    monkeypatch.setattr(modal.Sandbox, "from_name", refused)

    assert workstation.looked_for(APP_NAME, "bert") is None


def test_wait_for_a_machine_is_told_after_10_seconds_then_every_30_and_when_it_ends() -> (
    None
):
    lines: list[str] = []
    told = ToldOfTheWait("bert", GPU, lines.append)

    for seconds in (5.0, 9.9, 10.0, 15.0, 29.9, 30.0, 35.0, 55.0, 61.3, 65.0, None):
        told(seconds)

    assert lines == [
        f"{NO_MACHINE_YET} Ctrl-C ends it.",
        "Workstation bert has waited 30 seconds for a machine with an RTX-PRO-6000.",
        "Workstation bert has waited 61 seconds for a machine with an RTX-PRO-6000.",
        "Workstation bert has a machine with an RTX-PRO-6000 now.",
    ]


def test_wait_for_a_machine_without_a_gpu_is_told_without_a_card() -> None:
    lines: list[str] = []
    told = ToldOfTheWait("bert", None, lines.append)

    for seconds in (10.0, 30.0, None):
        told(seconds)

    assert lines == [
        "Modal has no machine for workstation bert yet. The start waits for one, "
        "which costs nothing, and gives up after 10 minutes. Ctrl-C ends it.",
        "Workstation bert has waited 30 seconds for a machine.",
        "Workstation bert has a machine now.",
    ]


def test_wait_for_a_machine_that_ends_within_10_seconds_is_not_told() -> None:
    lines: list[str] = []
    told = ToldOfTheWait("bert", GPU, lines.append)

    for seconds in (5.0, 9.9, None):
        told(seconds)

    assert lines == []


def test_up_command_tells_the_wait_for_a_machine_on_stderr_and_the_json_stays_alone(
    workspace: WorkspaceStandIn,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv(STORAGE_VARIABLE, raising=False)
    monkeypatch.setattr(workstation, "MACHINE_MINUTES", 10.0)
    monkeypatch.setattr(workstation, "FIRST_WORD_SECONDS", CHECK_FOR_A_MACHINE)
    no_machine_for(workspace)
    threading.Timer(PATIENCE, workspace.has_a_machine.set).start()

    status = main(["up", "--name", "bert", "--gpu"])

    captured = capsys.readouterr()
    assert status == 0
    assert json.loads(captured.out)["workstation"] == "bert"
    assert captured.err.splitlines() == [
        f"{NO_MACHINE_YET} Ctrl-C ends it.",
        "Workstation bert has a machine with an RTX-PRO-6000 now.",
    ]


def test_up_command_that_gets_no_machine_exits_1_with_the_reason_as_its_last_line(
    workspace: WorkspaceStandIn,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv(STORAGE_VARIABLE, raising=False)
    monkeypatch.setattr(workstation, "MACHINE_MINUTES", PATIENCE / 60)
    monkeypatch.setattr(workstation, "FIRST_WORD_SECONDS", CHECK_FOR_A_MACHINE)
    no_machine_for(workspace)

    status = main(["up", "--name", "bert", "--gpu"])

    captured = capsys.readouterr()
    assert status == 1
    assert captured.out == ""
    assert captured.err.splitlines() == [
        "Modal has no machine with an RTX-PRO-6000 for workstation bert yet. The "
        "start waits for one, which costs nothing, and gives up after 0.005 minutes. "
        "Ctrl-C ends it.",
        "berd up: Workstation bert never started: Modal had no machine with an "
        "RTX-PRO-6000 for it within 0.005 minutes, so the start was stopped. Nothing "
        "runs and nothing costs. Try again later, or start it without a GPU.",
    ]


def test_up_command_that_is_stopped_at_ctrl_c_exits_1_with_one_line(
    workspace: WorkspaceStandIn,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv(STORAGE_VARIABLE, raising=False)
    sandbox = SandboxStandIn(not_ready=KeyboardInterrupt())
    workspace.new_sandbox = lambda: sandbox

    status = main(["up", "--name", "bert"])

    captured = capsys.readouterr()
    assert status == 1
    assert captured.out == ""
    assert captured.err == f"berd up: {STOPPED_AT_CTRL_C} {NOTHING_RUNS}\n"
    assert sandbox.terminated == [True]


@pytest.mark.usefixtures("short_patience")
@pytest.mark.parametrize("command", ["up", "down"])
def test_command_that_modal_never_answers_exits_1_with_one_line(
    workspace: WorkspaceStandIn,
    command: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    monkeypatch.setenv(STORAGE_VARIABLE, str(tmp_path))
    workspace.silence.never_answered = {LOOKUP_OF_THE_WORKSTATION}

    status = main([command, "--name", "bert"])

    captured = capsys.readouterr()
    assert status == 1
    assert captured.out == ""
    assert captured.err == (
        f"berd {command}: Modal did not answer within 0.3 seconds when workstation "
        f"bert was looked for. Nothing was {'started' if command == 'up' else 'stopped'}. "
        "Try again.\n"
    )


def test_down_stops_the_running_workstation_and_waits_until_it_has_ended(
    workspace: WorkspaceStandIn,
) -> None:
    up("bert", "studio")
    sandbox = workspace.running["studio", "bert"]

    stopped = down("bert", "studio")

    assert sandbox.terminated == [True]
    assert stopped == {"workstation": "bert", "state": "stopped"}


def test_down_leaves_a_workstation_of_another_name_running(
    workspace: WorkspaceStandIn,
) -> None:
    up("bert")
    up("agent-1")

    down("agent-1")

    assert workspace.running[APP_NAME, "bert"].terminated == []
    assert workspace.running[APP_NAME, "agent-1"].terminated == [True]


def test_down_without_a_running_workstation_says_so_and_starts_nothing(
    workspace: WorkspaceStandIn,
) -> None:
    stopped = down("bert")

    assert stopped == {"workstation": "bert", "state": "not running"}
    assert workspace.created == []
    assert workspace.apps == []


class ImageStandIn:
    def __init__(self, steps: tuple[Any, ...] = ()) -> None:
        self.steps = steps

    def apt_install(self, *packages: str) -> "ImageStandIn":
        return ImageStandIn((*self.steps, ("apt_install", packages)))

    def pip_install(self, *packages: str) -> "ImageStandIn":
        return ImageStandIn((*self.steps, ("pip_install", packages)))

    def run_commands(self, *commands: str) -> "ImageStandIn":
        return ImageStandIn((*self.steps, ("run_commands", commands)))


def test_workstation_image_is_the_blender_image_with_viewer_and_packer_then_the_package(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    blender = pinned_blenders(WORKER_PLATFORM)[0]
    monkeypatch.setattr(
        workstation, "blender_image", lambda pinned: ImageStandIn((pinned,))
    )
    monkeypatch.setattr(
        workstation,
        "with_the_package",
        lambda image: ImageStandIn((*image.steps, "the package")),
    )

    image = workstation_image(blender)

    packer = f"blender-asset-tracer=={version('blender-asset-tracer')}"
    assert image.steps == (
        blender,
        ("apt_install", VIEWER_PACKAGES),
        ("pip_install", (packer,)),
        "the package",
    )
    assert set(VIEWER_PACKAGES) == {
        "novnc",
        "tigervnc-standalone-server",
        "tigervnc-tools",
        "websockify",
    }
    assert modal_app.blender_image is not None


def test_image_of_a_workstation_with_a_gpu_adds_virtualgl_on_top_of_the_other_image(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    blender = pinned_blenders(WORKER_PLATFORM)[0]
    monkeypatch.setattr(
        workstation, "blender_image", lambda pinned: ImageStandIn((pinned,))
    )
    monkeypatch.setattr(
        workstation,
        "with_the_package",
        lambda image: ImageStandIn((*image.steps, "the package")),
    )

    without, with_a_card = workstation_image(blender), workstation_image(blender, GPU)

    assert with_a_card.steps == (
        *without.steps[:-1],
        ("apt_install", GPU_PACKAGES),
        ("run_commands", (workstation.fetch_virtualgl(),)),
        "the package",
    )
    assert set(GPU_PACKAGES) == {"libglu1-mesa", "libxtst6", "libxv1", "xprintidle"}


def test_virtualgl_is_fetched_by_its_checksum_and_installed_only_when_it_matches() -> (
    None
):
    fetch = workstation.fetch_virtualgl()

    steps = [step.strip() for step in fetch.split(";")]
    assert steps == [
        "set -eu",
        "curl -fsSL --retry 3 -o /tmp/virtualgl.deb "
        "https://github.com/VirtualGL/virtualgl/releases/download/3.1.5/"
        "virtualgl_3.1.5_amd64.deb",
        "echo 'df3f7788ce41b182a47c0d298e5cd6d2d63579522cb41825970b7726e825485e  "
        "/tmp/virtualgl.deb' | sha256sum -c -",
        "dpkg -i /tmp/virtualgl.deb",
        "rm /tmp/virtualgl.deb",
        "command -v vglrun",
    ]


@pytest.mark.parametrize("command", ["up", "down"])
def test_help_names_the_commands_of_the_workstation(
    command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit):
        main(["--help"])

    listed = [line.split()[0] for line in capsys.readouterr().out.splitlines() if line]
    assert command in listed


def test_up_prints_what_it_started(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    started = {"workstation": "bert", "state": "running", "viewer": URL}
    names = []
    monkeypatch.delenv(STORAGE_VARIABLE, raising=False)
    monkeypatch.setattr(
        workstation, "up", lambda name, volume: names.append((name, volume)) or started
    )

    status = main(["up", "--name", "bert"])

    assert status == 0
    assert names == [("bert", None)]
    assert json.loads(capsys.readouterr().out) == started


def test_up_with_the_gpu_option_asks_for_the_gpu_and_without_it_for_none(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    asked_for = []
    monkeypatch.delenv(STORAGE_VARIABLE, raising=False)
    monkeypatch.setattr(
        workstation, "up", lambda name, **options: asked_for.append(options) or {}
    )

    assert main(["up", "--name", "bert", "--gpu"]) == 0
    assert main(["up", "--name", "bert"]) == 0

    assert asked_for == [{"volume": None, "gpu": "RTX-PRO-6000"}, {"volume": None}]


def test_help_of_up_says_what_a_gpu_costs_and_what_ends_a_workstation_that_has_one(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit):
        main(["up", "--help"])

    help_of_up = " ".join(capsys.readouterr().out.split())
    assert "--gpu" in help_of_up
    assert "an RTX-PRO-6000" in help_of_up
    assert (
        "It costs while it runs: about $0.38 an hour at rest and $2.65 with every "
        "core busy." in help_of_up
    )
    assert (
        "It costs about $3.16 an hour at rest and $3.91 with every core busy, and "
        "it also ends" in help_of_up
    )
    assert "nobody has used it for 10 minutes although a viewer is open" in help_of_up
    assert "(default: no GPU)" in help_of_up


@pytest.mark.parametrize(
    ("setting", "volume"),
    [("modal://scenes", "scenes"), ("/some/folder", None), ("", None)],
)
def test_up_mounts_the_volume_of_the_storage_and_nothing_for_another_storage(
    setting: str, volume: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    volumes = []
    monkeypatch.setenv(STORAGE_VARIABLE, setting)
    monkeypatch.setattr(
        workstation, "up", lambda name, volume: volumes.append(volume) or {}
    )

    assert main(["up"]) == 0

    assert volumes == [volume]


def test_up_with_a_storage_that_names_no_volume_exits_1_with_the_reason_on_one_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(STORAGE_VARIABLE, "modal://not a volume")
    monkeypatch.setattr(workstation, "up", lambda name, volume: pytest.fail("It ran."))

    status = main(["up"])

    captured = capsys.readouterr()
    assert status == 1
    assert captured.out == ""
    assert captured.err.startswith(
        "berd up: 'not a volume' is not the name of a Modal Volume"
    )
    assert captured.err.count("\n") == 1


@pytest.fixture
def named(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    names: list[tuple[str, str]] = []
    for command in ("up", "down"):
        monkeypatch.setattr(
            workstation,
            command,
            lambda name, command=command, **options: (
                names.append((command, name)) or {}
            ),
        )
    monkeypatch.delenv(WORKSTATION_VARIABLE, raising=False)
    return names


def test_commands_without_a_name_take_the_one_made_for_this_machine_and_keep_it(
    named: list[tuple[str, str]], machine_name_file: Path
) -> None:
    assert not machine_name_file.exists()

    assert [main(["up"]), main(["down"]), main(["up"])] == [0, 0, 0]

    (name,) = {name for _, name in named}
    assert [command for command, _ in named] == ["up", "down", "up"]
    assert re.fullmatch(r"ws-[0-9a-f]{8}", name)
    assert machine_name_file.read_text() == f"{name}\n"
    assert [path.name for path in machine_name_file.parent.iterdir()] == [
        "workstation-name"
    ]


def test_two_machines_get_two_names(
    machine_name_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    here = workstation.name_of_this_machine()
    elsewhere = machine_name_file.with_name("of-another-machine")
    monkeypatch.setattr(workstation, "name_file", lambda: elsewhere)

    there = workstation.name_of_this_machine()

    assert here != there
    assert workstation.name_of_this_machine() == there


def test_name_a_user_wrote_into_the_file_is_the_name_of_the_machine(
    named: list[tuple[str, str]], machine_name_file: Path
) -> None:
    machine_name_file.parent.mkdir(parents=True)
    machine_name_file.write_text("studio-mac_2\n")

    assert main(["down"]) == 0

    assert named == [("down", "studio-mac_2")]
    assert machine_name_file.read_text() == "studio-mac_2\n"


def test_name_that_is_kept_is_read_from_a_folder_that_takes_no_new_file(
    named: list[tuple[str, str]], machine_name_file: Path
) -> None:
    name = workstation.name_of_this_machine()
    folder = machine_name_file.parent
    before = (sorted(folder.iterdir()), folder.stat().st_mtime_ns)
    folder.chmod(0o500)
    try:
        status = main(["down"])
    finally:
        folder.chmod(0o700)

    assert status == 0
    assert named == [("down", name)]
    assert (sorted(folder.iterdir()), folder.stat().st_mtime_ns) == before


def test_setting_and_name_on_the_command_line_win_and_make_no_name_for_the_machine(
    named: list[tuple[str, str]],
    machine_name_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(WORKSTATION_VARIABLE, "of-the-setting")

    main(["up"])
    main(["up", "--name", "bert"])
    monkeypatch.delenv(WORKSTATION_VARIABLE)
    main(["down", "--name", "bert"])

    assert named == [("up", "of-the-setting"), ("up", "bert"), ("down", "bert")]
    assert not machine_name_file.exists()


def test_help_makes_no_name_for_the_machine(
    machine_name_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for arguments in (["--help"], ["up", "--help"], ["down", "--help"]):
        with pytest.raises(SystemExit):
            main(arguments)

    assert not machine_name_file.exists()
    assert "kept in workstation-name" in " ".join(capsys.readouterr().out.split())


@pytest.mark.parametrize("command", ["up", "down"])
def test_command_says_on_one_line_when_the_name_of_the_machine_cannot_be_kept(
    command: str,
    named: list[tuple[str, str]],
    machine_name_file: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    machine_name_file.parent.parent.joinpath("berd").write_text("a file")

    status = main([command])

    captured = capsys.readouterr()
    assert status == 1
    assert named == []
    assert captured.out == ""
    assert captured.err.startswith(
        f"berd {command}: The name of this machine's workstation is kept in "
        f"{machine_name_file}, and that did not work: "
    )
    assert captured.err.endswith(
        "Name the workstation with --name or $BERD_WORKSTATION.\n"
    )
    assert captured.err.count("\n") == 1


@pytest.mark.parametrize("kept", ["", "has space", "../elsewhere", "x" * 64])
def test_command_refuses_a_file_that_holds_no_name_and_leaves_it(
    kept: str,
    named: list[tuple[str, str]],
    machine_name_file: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    machine_name_file.parent.mkdir(parents=True)
    machine_name_file.write_text(kept)

    status = main(["up"])

    assert status == 1
    assert named == []
    assert capsys.readouterr().err.startswith(
        f"berd up: {machine_name_file} holds {kept!r}, which is not a name of a "
        "workstation."
    )
    assert machine_name_file.read_text() == kept


def test_workstation_whose_name_file_is_lost_still_ends_when_idle(
    workspace: WorkspaceStandIn, machine_name_file: Path
) -> None:
    lost = workstation.default_name()
    up(lost)
    machine_name_file.unlink()

    assert workstation.default_name() != lost
    ((_, options),) = workspace.created
    assert options["name"] == lost
    assert options["idle_timeout"] == IDLE.total_seconds() == 10 * 60
    assert options["timeout"] == LIFETIME.total_seconds()


@pytest.fixture
def machine_without_a_modal_token(
    machine_has_a_modal_token: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workstation, "token_found", token_found)


@pytest.mark.usefixtures("machine_without_a_modal_token")
@pytest.mark.parametrize("command", [["up"], ["down"], ["up", "--scene", "no.blend"]])
def test_command_without_a_modal_token_makes_no_name_and_says_the_one_line_of_the_token(
    command: list[str],
    named: list[tuple[str, str]],
    machine_name_file: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    status = main(command)

    captured = capsys.readouterr()
    assert status == 1
    assert named == []
    assert captured.out == ""
    assert captured.err == f"berd {command[0]}: {NO_TOKEN}\n"
    assert not machine_name_file.exists()
    assert not machine_name_file.parent.exists()


@pytest.mark.usefixtures("machine_without_a_modal_token")
def test_command_without_a_modal_token_goes_on_with_a_name_that_is_kept_or_given(
    named: list[tuple[str, str]],
    machine_name_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    main(["up", "--name", "bert"])
    monkeypatch.setenv(WORKSTATION_VARIABLE, "of-the-setting")
    main(["up"])
    monkeypatch.delenv(WORKSTATION_VARIABLE)
    assert not machine_name_file.exists()
    machine_name_file.parent.mkdir(parents=True)
    machine_name_file.write_text("ws-0a1b2c3d\n")

    main(["down"])

    assert named == [("up", "bert"), ("up", "of-the-setting"), ("down", "ws-0a1b2c3d")]
    assert machine_name_file.read_text() == "ws-0a1b2c3d\n"


@pytest.mark.usefixtures("machine_without_a_modal_token")
def test_token_line_names_the_variable_that_is_set_alone(
    named: list[tuple[str, str]],
    machine_name_file: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("MODAL_TOKEN_ID", "ak-made-up")

    assert main(["up"]) == 1

    told = capsys.readouterr().err
    assert told.startswith(
        "berd up: No Modal token was found: MODAL_TOKEN_ID is set in the "
        "environment berd was started with and MODAL_TOKEN_SECRET is not"
    )
    assert told.count("\n") == 1
    assert not machine_name_file.exists()


def test_down_prints_what_it_stopped(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stopped = {"workstation": "bert", "state": "stopped"}
    names = []
    monkeypatch.setattr(workstation, "down", lambda name: names.append(name) or stopped)

    status = main(["down", "--name", "bert"])

    assert status == 0
    assert names == ["bert"]
    assert json.loads(capsys.readouterr().out) == stopped


@pytest.mark.parametrize("command", ["up", "down"])
def test_command_names_the_workstation_it_is_given(
    command: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    names = []
    monkeypatch.setattr(
        workstation, command, lambda name, **options: names.append(name) or {}
    )

    main([command, "--name", "agent-1.scene_2"])

    assert names == ["agent-1.scene_2"]


@pytest.mark.parametrize("command", ["up", "down"])
@pytest.mark.parametrize(
    "name", ["", "has space", "ünïcode", "a/b", "x" * 64, ".", "..", ".a", "a.", "a\n"]
)
def test_command_refuses_a_name_that_modal_or_a_folder_of_the_storage_would_not_take(
    command: str,
    name: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        workstation, command, lambda name, **options: pytest.fail("It ran.")
    )

    with pytest.raises(SystemExit) as exit_:
        main([command, "--name", name])

    assert exit_.value.code == 2
    assert (
        f"{name!r} is not a name of 1 to 63 letters, digits, dots, dashes and "
        "underscores that neither starts nor ends with a dot" in capsys.readouterr().err
    )


def test_name_of_63_characters_is_taken(monkeypatch: pytest.MonkeyPatch) -> None:
    names = []
    monkeypatch.setattr(workstation, "down", lambda name: names.append(name) or {})

    main(["down", "--name", "x" * 63])

    assert names == ["x" * 63]


@pytest.mark.parametrize("command", ["up", "down"])
def test_command_that_fails_exits_1_with_the_reason_on_one_line(
    command: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fails(name: str, **options: Any) -> dict[str, Any]:
        raise WorkstationError("Workstation bert ended before its viewer was ready.")

    monkeypatch.setattr(workstation, command, fails)

    status = main([command])

    captured = capsys.readouterr()
    assert status == 1
    assert captured.out == ""
    assert captured.err == (
        f"berd {command}: Workstation bert ended before its viewer was ready.\n"
    )


@pytest.mark.parametrize("command", ["up", "down"])
def test_command_that_modal_refuses_exits_1_with_what_modal_said_on_one_line(
    command: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refused(name: str, **options: Any) -> dict[str, Any]:
        raise InvalidError(
            "Invalid Sandbox name: 'sb-1'.\n\nNames cannot conflict with App ID strings."
        )

    monkeypatch.setattr(workstation, command, refused)

    status = main([command])

    captured = capsys.readouterr()
    assert status == 1
    assert captured.out == ""
    assert captured.err == (
        f"berd {command}: Invalid Sandbox name: 'sb-1'. "
        "Names cannot conflict with App ID strings.\n"
    )


@pytest.mark.parametrize("command", ["up", "down"])
def test_command_without_a_modal_token_exits_1_and_names_the_variables_to_set(
    command: str, tmp_path: Path
) -> None:
    without_a_token = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith("MODAL_")
    }

    completed = subprocess.run(
        [sys.executable, "-c", COMMAND, command],
        cwd=tmp_path,
        env={
            **without_a_token,
            "HOME": str(tmp_path),
            "XDG_DATA_HOME": str(tmp_path / "data"),
        },
        capture_output=True,
        text=True,
        timeout=PROGRAM_SECONDS,
    )

    assert completed.returncode == 1
    assert completed.stdout == ""
    assert completed.stderr == f"berd {command}: {NO_TOKEN}\n"
    assert not list((tmp_path / "data").rglob("workstation-name"))
    assert not list(tmp_path.rglob("workstation-name"))


SMALL = {"cpu": 0.5, "memory": 1024}


def answer_of(link: str, with_token: bool = True) -> int:
    address = link.partition("#")[0]
    if not with_token:
        address = address.partition("&_modal_connect_token=")[0]
    try:
        with urllib.request.urlopen(address, timeout=60) as response:
            return response.status
    except urllib.error.HTTPError as refused:
        return refused.code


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
def test_workstation_on_modal_shows_its_viewer_to_who_has_the_link_until_it_is_stopped(
    test_app: str,
) -> None:
    started = up("bert", test_app, **SMALL, idle=timedelta(minutes=2))
    sandbox = modal.Sandbox.from_name(test_app, "bert")

    again = up("bert", test_app, idle=timedelta(minutes=2))

    assert started["dollars_per_hour"] == again["dollars_per_hour"] == 0.09
    assert started["dollars_per_hour_every_core_busy"] == 2.37
    assert started["drawn_by"]["type"] == again["drawn_by"]["type"] == "CPU"
    assert [device["type"] for device in started["renders_on"]] == ["CPU"]
    assert started["stop"] == "berd down --name bert"
    app = modal.App.lookup(test_app)
    assert [found.object_id for found in modal.Sandbox.list(app_id=app.app_id)] == [
        sandbox.object_id
    ]
    assert urlsplit(again["viewer"]).fragment == urlsplit(started["viewer"]).fragment
    assert again["ends_at"] == started["ends_at"]
    assert sandbox.tunnels() == {}
    for link in (started["viewer"], started["watch"], again["viewer"]):
        assert answer_of(link) == 200
        assert answer_of(link, with_token=False) == 401
    types = workstation.output_of(sandbox, "python", "-c", SECURITY_TYPES_OF_THE_SCREEN)
    assert types.strip() == VNC_PASSWORD
    answer = workstation.output_of(sandbox, "python", "-c", ASK_BLENDER_IN_THE_SANDBOX)
    assert json.loads(answer) == {"objects": ["Camera", "Cube", "Light"], "windows": 1}

    stopped = down("bert", test_app)

    assert stopped == {"workstation": "bert", "state": "stopped"}
    assert sandbox.poll() is not None
    assert workstation.running(test_app, "bert") is None
    assert answer_of(started["viewer"]) != 200
    assert down("bert", test_app) == {"workstation": "bert", "state": "not running"}


@pytest.mark.modal
def test_start_on_modal_that_is_ended_while_modal_is_asked_is_stopped_and_leaves_nothing(
    test_app: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    ask_modal = modal.Sandbox.create
    made: list[modal.Sandbox] = []
    ended = threading.Event()
    start_is_over = threading.Event()

    def answered_late(*command: str, **options: Any) -> modal.Sandbox:
        made.append(ask_modal(*command, **options))
        ended.set()
        start_is_over.wait(120)
        return made[0]

    monkeypatch.setattr(modal.Sandbox, "create", answered_late)

    try:
        with pytest.raises(workstation.StartEndedError) as failure:
            up("bert", test_app, **SMALL, ended=ended)
    finally:
        start_is_over.set()

    assert str(failure.value) == (
        "The start of workstation bert was stopped. Nothing runs and nothing costs."
    )
    assert workstation.running(test_app, "bert") is None
    assert all(sandbox.poll() is not None for sandbox in made)


@pytest.mark.modal
def test_start_on_modal_that_is_ended_at_ctrl_c_before_its_answer_is_stopped(
    test_app: str,
) -> None:
    def ctrl_c(answer: dict[str, Any]) -> dict[str, Any]:
        raise KeyboardInterrupt

    with pytest.raises(WorkstationError) as failure:
        up("bert", test_app, **SMALL, before_the_answer=ctrl_c)

    assert str(failure.value) == (
        "The start of workstation bert was stopped at Ctrl-C. Nothing runs and "
        "nothing costs."
    )
    assert workstation.running(test_app, "bert") is None
    app = modal.App.lookup(test_app)
    assert all(
        sandbox.poll() is not None for sandbox in modal.Sandbox.list(app_id=app.app_id)
    )


@pytest.mark.modal
def test_start_on_modal_that_is_ended_before_modal_has_its_workstation_may_still_run(
    test_app: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    ask_modal = modal.Sandbox.create
    made: list[modal.Sandbox] = []
    ended = threading.Event()
    may_ask = threading.Event()
    answered = threading.Event()

    def asked_late(*command: str, **options: Any) -> modal.Sandbox:
        ended.set()
        may_ask.wait(120)
        try:
            made.append(ask_modal(*command, **options))
        finally:
            answered.set()
        return made[0]

    monkeypatch.setattr(modal.Sandbox, "create", asked_late)

    try:
        with pytest.raises(workstation.MayStillRunError) as failure:
            up("bert", test_app, **SMALL, idle=timedelta(minutes=2), ended=ended)
        found_meanwhile = workstation.running(test_app, "bert")
    finally:
        may_ask.set()
        answered.wait(120)
    stopped = down("bert", test_app)

    assert str(failure.value) == (
        "The start of workstation bert was stopped. The workstation may still "
        "start or run, and then it costs: stop it with `berd down --name bert`."
    )
    assert found_meanwhile is None
    assert stopped == {"workstation": "bert", "state": "stopped"}
    assert workstation.running(test_app, "bert") is None
    assert [sandbox.poll() is not None for sandbox in made] == [True]


@pytest.mark.modal
def test_start_on_modal_that_is_stopped_while_blender_starts_says_that_it_was_stopped(
    test_app: str,
) -> None:
    ended = threading.Event()
    start = workstation.in_the_background(
        lambda: up("bert", test_app, **SMALL, idle=timedelta(minutes=2), ended=ended)
    )
    while workstation.running(test_app, "bert") is None and not start.done():
        time.sleep(0.2)

    ended.set()
    stopped = down("bert", test_app)

    assert stopped == {"workstation": "bert", "state": "stopped"}
    failure = start.exception(180)
    assert isinstance(failure, workstation.StartEndedError)
    assert str(failure) == (
        "The start of workstation bert was stopped. Nothing runs and nothing costs."
    )
    assert workstation.running(test_app, "bert") is None


@pytest.mark.modal
def test_start_on_modal_whose_workstation_is_stopped_elsewhere_says_that_it_ended(
    test_app: str,
) -> None:
    start = workstation.in_the_background(
        lambda: up("bert", test_app, **SMALL, idle=timedelta(minutes=2))
    )
    while workstation.running(test_app, "bert") is None and not start.done():
        time.sleep(0.2)

    stopped = down("bert", test_app)

    assert stopped == {"workstation": "bert", "state": "stopped"}
    failure = start.exception(180)
    assert isinstance(failure, workstation.NothingLeftError)
    assert re.fullmatch(
        r"Workstation bert ended before its viewer was ready\. "
        r"Its output is at https://modal\.com/\S+\.",
        str(failure),
    )
    assert workstation.running(test_app, "bert") is None


@pytest.mark.modal
def test_workstation_on_modal_that_nobody_can_name_any_more_ends_on_its_own(
    test_app: str, machine_name_file: Path
) -> None:
    idle = timedelta(seconds=20)
    name = workstation.default_name()
    up(name, test_app, **SMALL, idle=idle)
    sandbox = modal.Sandbox.from_name(test_app, name)
    machine_name_file.unlink()
    assert workstation.default_name() != name

    deadline = time.monotonic() + 3 * idle.total_seconds()
    while sandbox.poll() is None and time.monotonic() < deadline:
        time.sleep(1)

    assert sandbox.poll() is not None
    assert workstation.running(test_app, name) is None
