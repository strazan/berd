import asyncio
import contextlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import threading
import time
import tomllib
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import modal
import pytest
from google.protobuf.empty_pb2 import Empty
from grpclib import GRPCError, Status
from grpclib.const import Cardinality, Handler
from grpclib.server import Server, Stream
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import ImageContent
from modal.exception import AuthError
from modal_proto import api_pb2

from berd import (
    ai_clients,
    blender_addon,
    blender_executable,
    mcp_server,
    modal_token,
    setup,
    workstation,
)
from berd.ai_clients import backed_up, claude_desktop_config
from berd.blender_executable import executable_of, pinned_build
from berd.cli import command_line, main
from berd.core.blender_lock import PinnedBlender, pinned_blenders
from berd.core.live_blender import (
    PORT_VARIABLE,
    BlenderUnreachableError,
    LiveBlender,
)
from berd.modal_token import NOT_KEPT, OTHER, SAME
from berd.setup import Kept, Stored, Token

BERD = Path(sys.executable).with_name("berd")
SETUP_SECONDS = 120
START_SECONDS = 120
STATES = ("ok", "missing", "unchecked", "skipped")
VERSION = "5.2.5"
SERVER = {"command": str(BERD), "args": ["mcp"]}
IN_THE_ENVIRONMENT = Token(
    where="the environment (MODAL_TOKEN_ID and MODAL_TOKEN_SECRET)",
    from_environment=True,
    accepted=True,
)
IN_THE_CONFIG = Token(where="Modal's config /home/alice/.modal.toml", accepted=True)
NO_TOKEN = Token(where=None)
DRAWS = (
    "Blender draws in the background, for a render with EEVEE or Workbench on this "
    "machine"
)
DRAWING_ON_THIS_SYSTEM = {"EEVEE": ("ok", DRAWS)} if sys.platform == "linux" else {}
NO_EGL = (
    "Couldn't open libEGL.so.1: libEGL.so.1: cannot open shared object file: "
    "No such file or directory"
)
SIGN_IN_FIX = "`berd setup` in a terminal signs in to Modal with the browser"
ACCEPTED = (
    "token from the environment (MODAL_TOKEN_ID and MODAL_TOKEN_SECRET), "
    "accepted by Modal."
)
MODALS_CONFIG = "/home/alice/.modal.toml"
STORE_STEP = "`berd setup --store-token`"
NOT_FOUND = (
    "No {client} was found on this machine: the entry is for one that is "
    "installed later."
)
NOT_SET_UP = "Not set up yet: {names}. Its line above says what to do."
OPEN_BLENDER = (
    "Open Blender ({way}) and start {clients} again. The AI client then {does}"
)
OPEN_BLENDER_AND_NO_CLIENT = (
    "Open Blender ({way}). No AI client was found on this machine: one that is "
    "installed later then {does} In a shell, `berd look`, `berd python`, "
    "`berd snapshot` and `berd submit` do the same."
)
RENDERS = "sees and renders the scene that is open."
RENDERS_HERE = (
    "sees the scene that is open and renders it on this machine. A render on Modal "
    "waits for Modal to be set up."
)
RENDERS_CYCLES_HERE = (
    "sees the scene that is open and renders it on this machine when its render "
    "engine is Cycles. A scene that renders with EEVEE or Workbench waits for what "
    "the line EEVEE names, and a render on Modal for Modal to be set up."
)
RENDERS_NO_VIDEO = (
    "sees the scene that is open, as its viewport and as a quick preview render. It "
    "renders no video yet: on Modal that waits for Modal to be set up, and on this "
    "machine for ffmpeg."
)
FROM_A_SHELL = (
    "In a shell, `berd up` starts the same Blender, and `berd look` and "
    "`berd python` see and change its scene: they find the workstation of this "
    "machine by themselves."
)
NO_DISPLAY = (
    "This machine has no display, so nobody can open Blender on it. {start} "
    "{clients} again. The AI client then gets a Blender on Modal with the tool "
    "start_workstation, which costs money while it runs; the render-flow skill says "
    f"when and how. {FROM_A_SHELL}"
)
NO_DISPLAY_AND_NO_CLIENT = (
    "This machine has no display, so nobody can open Blender on it, and no AI "
    "client was found on it. {in_a_shell} the commands of berd take a scene to a "
    "video on Modal, in this order: `berd up`, `berd look`, `berd python`, "
    "`berd snapshot`, `berd down`, `berd submit`, `berd status`, `berd "
    "preview` and `berd video`. `berd up` starts a Blender on Modal, which costs "
    "money while it runs; `berd down` stops it. The guide of berd, GUIDE.md in its "
    'source archive, has each step with what it takes, as step 5 of "An agent with '
    'only a Modal token". An AI client that is installed later does the same with '
    "the tool start_workstation; the render-flow skill says when and how."
)
SCENE_FILE = (
    "A scene file that is rendered as it is needs no Blender on Modal: `berd "
    "snapshot --scene FILE` saves its snapshot with a Blender of this machine, and "
    "`berd submit` with the snapshot id starts its job. The tool save_snapshot "
    "takes the file as scene."
)
BRINGS_BLENDER = (
    " This machine has no Blender yet: `berd blender install` brings Blender "
    "5.2.5, a download of {megabytes} MB, and asks nothing."
)
JOB_RENDERS_HERE = " Without a Modal token the job renders on this machine."
PINNED_ARCHIVE_BYTES = 123 * 1024 * 1024 + 456
LINUX = "linux-x86_64"
NO_BUILD_FOR_THIS_MACHINE = (
    "berd pins no Blender build for linux-aarch64. Install Blender 5.2.5 "
    "yourself and set BERD_BLENDER to its executable."
)
GUIDE = Path(__file__).resolve().parent.parent / "GUIDE.md"
ONLY_IN_THE_ENVIRONMENT = (
    f"{ACCEPTED} It is only in the environment: an AI client that does not pass "
    "its environment on to its MCP servers has no token then. "
    f"{STORE_STEP} stores it in Modal's config, where every client finds it."
)
IN_BOTH = (
    f"{ACCEPTED} Modal's config {{path}} holds it too, so the MCP servers of every "
    "AI client find it."
)
NOT_IN_THE_CONFIG = Kept(NOT_KEPT, MODALS_CONFIG)
SAME_IN_THE_CONFIG = Kept(SAME, MODALS_CONFIG)
STORED = Stored(path=MODALS_CONFIG, changed=True)
TOKEN_ID = "ak-of-the-stand-in"
TOKEN_SECRET = "as-of-the-stand-in"
EARLIER_CONFIG = """[earlier]
token_id = "ak-of-an-earlier-workspace"
token_secret = "as-of-an-earlier-workspace"
active = true
"""
MODAL_SERVICE = "/modal.client.ModalClient/"
REAL_MODAL_STEPS = (setup.token_state, setup.kept_for_clients, setup.store_token)
STARTS_THE_SERVER = setup.tools_of
THEIR_CONFIG = {
    "theme": "dark",
    "mcpServers": {
        "notes": {"command": "/usr/local/bin/notes-mcp", "args": []},
        "berd": {
            "command": "/usr/bin/ssh",
            "args": ["-T", "blender-ws", "/opt/berd/bin/berd", "mcp"],
        },
    },
}
BLENDER = f"""#!{sys.executable}
import json
import os
import sys
import zipfile
from pathlib import Path

arguments = sys.argv[1:]
if "--python-expr" in arguments:
    drew_with = Path(__file__).with_name("drew-with")
    if not drew_with.exists():
        drew_with.write_text(json.dumps(sorted(os.environ)))
    nothing_to_draw_with = Path(__file__).with_name("nothing-to-draw-with")
    if nothing_to_draw_with.exists():
        print(nothing_to_draw_with.read_text(), flush=True)
        os.abort()
    sys.exit()
settings = Path(os.environ["BLENDER_USER_RESOURCES"])
addon = settings / "extensions" / "user_default" / "berd"
enabled = settings / "enabled"
with (settings.parent / "blenders-started").open("a") as started:
    print(sys.argv[0], file=started)
if arguments == ["--version"]:
    print("Blender VERSION LTS")
elif "--command" in arguments:
    zipfile.ZipFile(arguments[-1]).extractall(addon)
    enabled.touch()
    print('STATUS Installed "berd"')
else:
    state = {{"enabled": enabled.exists(), "folder": str(addon)}}
    Path(arguments[-1]).write_text(json.dumps(state))
"""
BLENDER_THAT_TAKES_NO_ADDON = f"""#!{sys.executable}
import json
import sys
from pathlib import Path

if sys.argv[1:] == ["--version"]:
    print("Blender VERSION LTS")
elif "--command" in sys.argv:
    print("Blender cannot write its preferences")
elif "--python-expr" in sys.argv:
    sys.exit()
else:
    Path(sys.argv[-1]).write_text(json.dumps({{"enabled": False, "folder": None}}))
"""
CLAUDE = f"""#!{sys.executable}
import json
import os
import sys
from pathlib import Path

folder = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home())
config = folder / ".claude.json"
with Path(__file__).with_name("claude-calls").open("a") as calls:
    print(json.dumps(sys.argv[1:]), file=calls)
settings = json.loads(config.read_text()) if config.exists() else {{}}
servers = settings.setdefault("mcpServers", {{}})
if sys.argv[2] == "remove":
    servers.pop(sys.argv[-1], None)
elif REFUSES:
    sys.exit("Invalid configuration")
else:
    servers[sys.argv[-2]] = json.loads(sys.argv[-1])
config.write_text(json.dumps(settings))
"""
MODAL_SIGN_IN = f"""#!{sys.executable}
import sys
from pathlib import Path

print("The web browser should have opened for you to authenticate.")
Path(sys.argv[1]).write_text("signed in")
sys.exit(int(sys.argv[2]))
"""
SERVER_THAT_SAYS_WHAT_IT_GOT = f"""#!/bin/sh
printf '%s\\n' "${{{{ONLY_IN_THE_SHELL:-absent}}}}" "$BERD_FFMPEG" "$HOME" > '{{seen}}'
exec '{BERD}' "$@"
"""
SERVER_THAT_LEAVES = f"""#!{sys.executable}
import sys

sys.exit("berd: no module named mcp")
"""


@dataclass
class Modal:
    token: Token = IN_THE_ENVIRONMENT
    after_sign_in: Token | None = None
    terminal: bool = False
    sign_ins: int = 0
    kept: Kept = NOT_IN_THE_CONFIG
    stores: Stored = STORED
    kept_once_stored: Kept = SAME_IN_THE_CONFIG
    stored: int = 0

    def token_state(self) -> Token:
        return self.token

    def kept_for_clients(self) -> Kept:
        return self.kept

    def store_token(self) -> Stored:
        self.stored += 1
        if self.stores.problem is None:
            self.kept = self.kept_once_stored
        return self.stores

    def sign_in(self) -> bool:
        self.sign_ins += 1
        if self.after_sign_in is None:
            return False
        self.token = self.after_sign_in
        return True

    def at_a_terminal(self) -> bool:
        return self.terminal


@dataclass
class Machine:
    home: Path
    tools: Path
    settings: Path
    modal: Modal
    blender: Path
    cursor_config: Path = field(init=False)
    desktop_config: Path = field(init=False)
    claude_code_config: Path = field(init=False)
    addon: Path = field(init=False)

    def __post_init__(self) -> None:
        self.cursor_config = self.home / ".cursor" / "mcp.json"
        self.desktop_config = claude_desktop_config(self.home, sys.platform)
        self.claude_code_config = self.home / ".claude.json"
        self.addon = self.settings / "extensions" / "user_default" / "berd"

    def tool(self, name: str, script: str) -> Path:
        return program(self.tools / name, script)

    def install_claude(self, refuses: bool = False) -> Path:
        self.tool("claude", CLAUDE.replace("REFUSES", str(refuses)))
        return self.tools / "claude-calls"

    def blenders_started(self) -> list[str]:
        started = self.settings.parent / "blenders-started"
        return started.read_text().splitlines() if started.exists() else []

    def files(self) -> dict[Path, tuple[bytes, int, int]]:
        return {
            path: (path.read_bytes(), path.stat().st_mtime_ns, path.stat().st_ino)
            for folder in (self.home, self.settings)
            for path in sorted(folder.rglob("*"))
            if path.is_file()
        }


def program(path: Path, script: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(script.replace("VERSION", VERSION))
    path.chmod(0o755)
    return path


@pytest.fixture(scope="session")
def answers_of_this_berd() -> dict[tuple[str, ...], list[str]]:
    return {}


@pytest.fixture
def machine(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    answers_of_this_berd: dict[tuple[str, ...], list[str]],
) -> Machine:
    home = tmp_path / "home"
    tools = tmp_path / "tools"
    settings = tmp_path / "blender-user"
    for folder in (home, tools, settings):
        folder.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", str(tools))
    monkeypatch.setenv("BLENDER_USER_RESOURCES", str(settings))
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    for name in (
        "XDG_DATA_HOME",
        "CLAUDE_CONFIG_DIR",
        blender_executable.BLENDER_VARIABLE,
        setup.FFMPEG_VARIABLE,
    ):
        monkeypatch.delenv(name, raising=False)
    faked = Modal()
    monkeypatch.setattr(setup, "token_state", faked.token_state)
    monkeypatch.setattr(setup, "kept_for_clients", faked.kept_for_clients)
    monkeypatch.setattr(setup, "store_token", faked.store_token)
    monkeypatch.setattr(setup, "sign_in", faked.sign_in)
    monkeypatch.setattr(setup, "at_a_terminal", faked.at_a_terminal)

    async def started_once_for_each_kind_of_entry(server: dict[str, Any]) -> list[str]:
        if server["command"] != str(BERD):
            return await STARTS_THE_SERVER(server)
        kind = (*server["args"], *sorted(server.get("env") or ()))
        if kind not in answers_of_this_berd:
            answers_of_this_berd[kind] = await STARTS_THE_SERVER(server)
        return answers_of_this_berd[kind]

    monkeypatch.setattr(setup, "tools_of", started_once_for_each_kind_of_entry)
    monkeypatch.setattr(ai_clients, "MAC_APP_FOLDERS", (Path("~/Applications"),))
    installed = executable_of(pinned_build(), blender_executable.install_root())
    return Machine(home, tools, settings, faked, program(installed, BLENDER))


@pytest.fixture
def starts_the_server(machine: Machine, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(setup, "tools_of", STARTS_THE_SERVER)


def berd_setup(*options: str) -> int:
    return main(["setup", *options])


def servers_in(config: Path) -> dict[str, Any]:
    return json.loads(config.read_text())["mcpServers"]


def check_of(output: str) -> dict[str, tuple[str, str]]:
    check: dict[str, tuple[str, str]] = {}
    for line in output.split("\n\n")[1].splitlines():
        state, _, rest = line.partition("  ")
        if state in STATES:
            name, _, detail = rest.strip().partition("  ")
            check[name] = (state, detail.strip())
        else:
            state, detail = check[name]
            check[name] = (state, f"{detail}\n{line}")
    return check


def last_line(machine: Machine, does: str, clients: str | None = None) -> str:
    way = setup.way_to_open(machine.blender)
    if clients is None:
        return OPEN_BLENDER_AND_NO_CLIENT.format(way=way, does=does)
    return OPEN_BLENDER.format(way=way, clients=clients, does=does)


def no_display(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("DISPLAY")


def cannot_draw(machine: Machine, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    machine.blender.with_name("nothing-to-draw-with").write_text(
        f"Blender 5.2.5 LTS\n{NO_EGL}"
    )


def backups_of(path: Path) -> list[Path]:
    return sorted(path.parent.glob(f"{path.name}.before-berd-*"))


@pytest.mark.usefixtures("starts_the_server")
def test_setup_with_a_token_in_the_environment_sets_everything_up_and_asks_nothing(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    assert berd_setup() == 0

    output = capsys.readouterr().out
    assert machine.modal.sign_ins == 0
    assert machine.modal.stored == 0
    assert servers_in(machine.cursor_config) == {"berd": SERVER}
    assert servers_in(machine.desktop_config) == {"berd": SERVER}
    assert (machine.home / ".cursor/skills/render-flow/SKILL.md").is_file()
    assert (machine.home / "berd-skills/render-flow.zip").is_file()
    installed = {path.name: path.read_bytes() for path in machine.addon.iterdir()}
    assert installed == blender_addon.shipped()
    assert output.startswith(
        "Using the Modal token from the environment "
        "(MODAL_TOKEN_ID and MODAL_TOKEN_SECRET)\n"
        f"Found Blender 5.2.5: {machine.blender}\n"
        f"Installed {machine.addon}\n"
        f"Wrote {machine.cursor_config}\n"
        f"Wrote {machine.desktop_config}\n"
        "Skipped Claude Code: no claude on PATH\n"
    )
    assert check_of(output) == {
        "Modal": ("ok", ONLY_IN_THE_ENVIRONMENT),
        "Blender": ("ok", f"5.2.5, {machine.blender}"),
        "Blender add-on": ("ok", f"enabled, in {machine.addon}"),
        "MCP server": ("ok", f"{BERD} mcp answers with 10 tools"),
        "Cursor": (
            "ok",
            f"berd in {machine.cursor_config}. {NOT_FOUND.format(client='Cursor')}",
        ),
        "Claude Desktop": (
            "ok",
            f"berd in {machine.desktop_config}. "
            f"{NOT_FOUND.format(client='Claude Desktop')}",
        ),
        "Claude Code": ("skipped", "no claude on PATH. Once it is there: berd setup"),
        "Skills": (
            "ok",
            "for Cursor. No Claude Desktop was found on this machine: the zip "
            f"files in {machine.home / 'berd-skills'} are for one that is "
            "installed later.",
        ),
        "ffmpeg": (
            "skipped",
            "not found. Only a render on this machine needs it. Once it is "
            "installed: berd setup",
        ),
        **DRAWING_ON_THIS_SYSTEM,
    }
    assert output.endswith(f"\n\n{last_line(machine, RENDERS)}\n")


def test_second_run_changes_no_file_and_makes_no_backup(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    machine.install_claude()
    machine.tool("ffmpeg", "#!/bin/sh\n")
    berd_setup()
    before = machine.files()
    calls = (machine.tools / "claude-calls").read_text()
    capsys.readouterr()

    assert berd_setup() == 0

    output = capsys.readouterr().out
    assert machine.files() == before
    assert (machine.tools / "claude-calls").read_text() == calls
    progress = output.split("\n\n")[0].splitlines()
    assert [line.split()[0] for line in progress[2:]] == ["Unchanged"] * 12
    assert all(state == "ok" for state, _ in check_of(output).values())


def test_machine_without_a_token_signs_in_with_modal_when_someone_is_at_a_terminal(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    machine.modal.token = NO_TOKEN
    machine.modal.terminal = True
    machine.modal.after_sign_in = IN_THE_CONFIG

    assert berd_setup() == 0

    output = capsys.readouterr().out
    assert machine.modal.sign_ins == 1
    assert output.startswith(
        "Signing in to Modal in the browser\n"
        "Using the Modal token from Modal's config /home/alice/.modal.toml\n"
    )
    assert check_of(output)["Modal"] == (
        "ok",
        "token from Modal's config /home/alice/.modal.toml, accepted by Modal.",
    )


def one_of_the_two(there: str, missing: str) -> tuple[str, str]:
    return (
        "missing",
        f"No Modal token was found: {there} is set in the environment berd was "
        f"started with and {missing} is not, and Modal's config holds none. Set "
        f"{missing} as well and run {STORE_STEP}, or unset {there} and run "
        "`berd setup` in a terminal to sign in to Modal with the browser.",
    )


def test_token_id_alone_starts_no_sign_in_at_a_terminal_and_names_the_two_ways_out(
    machine: Machine,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MODAL_TOKEN_ID", "ak-of-half-a-token")
    machine.modal.token = NO_TOKEN
    machine.modal.terminal = True
    machine.modal.after_sign_in = IN_THE_CONFIG

    assert berd_setup() == 1

    output = capsys.readouterr().out
    assert machine.modal.sign_ins == 0
    assert "Signing in" not in output
    assert check_of(output)["Modal"] == one_of_the_two(
        "MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET"
    )
    assert "ak-of-half-a-token" not in output
    assert servers_in(machine.cursor_config) == {"berd": SERVER}


def test_token_secret_alone_starts_no_sign_in_at_a_terminal_and_names_the_two_ways_out(
    machine: Machine,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MODAL_TOKEN_SECRET", "as-of-half-a-token")
    machine.modal.token = NO_TOKEN
    machine.modal.terminal = True
    machine.modal.after_sign_in = IN_THE_CONFIG

    assert berd_setup() == 1

    output = capsys.readouterr().out
    assert machine.modal.sign_ins == 0
    assert "Signing in" not in output
    assert check_of(output)["Modal"] == one_of_the_two(
        "MODAL_TOKEN_SECRET", "MODAL_TOKEN_ID"
    )
    assert "as-of-half-a-token" not in output


@pytest.mark.parametrize("options", [(), ("--store-token",)])
def test_one_variable_of_the_two_without_a_terminal_says_the_same_and_stores_nothing(
    options: tuple[str, ...],
    machine: Machine,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MODAL_TOKEN_ID", "ak-of-half-a-token")
    machine.modal.token = NO_TOKEN

    assert berd_setup(*options) == 1

    output = capsys.readouterr().out
    assert (machine.modal.sign_ins, machine.modal.stored) == (0, 0)
    assert check_of(output)["Modal"] == one_of_the_two(
        "MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET"
    )


ONE_EMPTY = (
    "No Modal token was found: {name} is set in the environment berd was started "
    "with and is empty{hidden}. Give {name} a value, or unset it; `berd setup` "
    "then says whether Modal is set up."
)
BOTH_EMPTY = (
    "No Modal token was found: MODAL_TOKEN_ID and MODAL_TOKEN_SECRET are set in the "
    "environment berd was started with and are empty{hidden}. Give them values, or "
    "unset them; `berd setup` then says whether Modal is set up."
)
HIDDEN = ", which hides the token in Modal's config"


@pytest.mark.parametrize("name", ["MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET"])
def test_variable_that_is_set_and_empty_is_named_by_setup_as_such_with_the_way_out(
    name: str,
    machine: Machine,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(name, "")
    machine.modal.token = NO_TOKEN

    assert berd_setup() == 1

    output = capsys.readouterr().out
    assert check_of(output)["Modal"] == (
        "missing",
        ONE_EMPTY.format(name=name, hidden=""),
    )
    assert "No Modal token on this machine" not in output
    assert servers_in(machine.cursor_config) == {"berd": SERVER}


@pytest.mark.parametrize(
    "empty",
    [
        ["MODAL_TOKEN_ID"],
        ["MODAL_TOKEN_SECRET"],
        ["MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET"],
    ],
)
def test_variable_that_is_set_and_empty_starts_no_sign_in_at_a_terminal(
    empty: list[str],
    machine: Machine,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in empty:
        monkeypatch.setenv(name, "")
    machine.modal.token = NO_TOKEN
    machine.modal.terminal = True
    machine.modal.after_sign_in = IN_THE_CONFIG

    assert berd_setup() == 1

    output = capsys.readouterr().out
    assert machine.modal.sign_ins == 0
    assert "Signing in" not in output
    assert check_of(output)["Modal"][0] == "missing"


@pytest.mark.parametrize("hidden", ["", HIDDEN])
def test_both_variables_set_and_empty_are_named_by_setup_in_one_line(
    hidden: str,
    machine: Machine,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if hidden:
        token_in_the_config(monkeypatch)
    monkeypatch.setenv("MODAL_TOKEN_ID", "")
    monkeypatch.setenv("MODAL_TOKEN_SECRET", "")
    machine.modal.token = NO_TOKEN

    assert berd_setup("--store-token") == 1

    output = capsys.readouterr().out
    assert machine.modal.stored == 0
    assert check_of(output)["Modal"] == ("missing", BOTH_EMPTY.format(hidden=hidden))
    assert "not set" not in check_of(output)["Modal"][1]


def test_without_a_terminal_nobody_is_asked_to_sign_in_and_the_rest_is_set_up(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    machine.modal.token = NO_TOKEN

    assert berd_setup() == 1

    output = capsys.readouterr().out
    assert machine.modal.sign_ins == 0
    assert check_of(output)["Modal"] == (
        "missing",
        f"No Modal token on this machine. {SIGN_IN_FIX}. An agent sets "
        f"MODAL_TOKEN_ID and MODAL_TOKEN_SECRET and runs {STORE_STEP}.",
    )
    assert servers_in(machine.cursor_config) == {"berd": SERVER}
    assert {state for state, _ in check_of(output).values()} == {
        "missing",
        "ok",
        "skipped",
    }
    assert output.endswith(
        f"\n\n{NOT_SET_UP.format(names='Modal')}\n{last_line(machine, RENDERS_NO_VIDEO)}\n"
    )


def test_sign_in_that_does_not_finish_leaves_modal_missing(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    machine.modal.token = NO_TOKEN
    machine.modal.terminal = True

    assert berd_setup() == 1

    assert machine.modal.sign_ins == 1
    assert check_of(capsys.readouterr().out)["Modal"][0] == "missing"


def test_token_in_the_config_that_modal_refuses_is_replaced_by_a_new_sign_in(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    machine.modal.token = replace(
        IN_THE_CONFIG, accepted=False, problem="Token not found"
    )
    machine.modal.terminal = True
    machine.modal.after_sign_in = IN_THE_CONFIG

    assert berd_setup() == 0

    assert machine.modal.sign_ins == 1
    assert check_of(capsys.readouterr().out)["Modal"][0] == "ok"


@pytest.mark.parametrize(
    ("token", "fix"),
    [
        (
            IN_THE_ENVIRONMENT,
            "Set a token Modal accepts in the variables, or unset them.",
        ),
        (IN_THE_CONFIG, f"{SIGN_IN_FIX}."),
    ],
)
def test_token_that_modal_refuses_is_missing_with_the_way_to_a_new_one(
    machine: Machine, capsys: pytest.CaptureFixture[str], token: Token, fix: str
) -> None:
    machine.modal.token = replace(token, accepted=False, problem="Token not found")
    machine.modal.terminal = token.from_environment

    assert berd_setup() == 1

    assert machine.modal.sign_ins == 0
    assert check_of(capsys.readouterr().out)["Modal"] == (
        "missing",
        f"Modal refuses the token from {token.where}: Token not found. {fix}",
    )


def test_token_that_modal_could_not_be_asked_about_is_unchecked_and_fails_nothing(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    machine.modal.token = replace(
        IN_THE_CONFIG, accepted=None, problem="No answer within 20 seconds."
    )
    machine.modal.terminal = True

    assert berd_setup() == 0

    assert machine.modal.sign_ins == 0
    assert check_of(capsys.readouterr().out)["Modal"] == (
        "unchecked",
        "token from Modal's config /home/alice/.modal.toml. Modal did not say "
        "whether it accepts it: No answer within 20 seconds.",
    )


def test_store_token_stores_the_token_of_the_environment_and_says_where(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    assert berd_setup("--store-token") == 0

    output = capsys.readouterr().out
    assert machine.modal.stored == 1
    assert output.splitlines()[:2] == [
        "Using the Modal token from the environment "
        "(MODAL_TOKEN_ID and MODAL_TOKEN_SECRET)",
        f"Stored the Modal token of the environment in {MODALS_CONFIG}",
    ]
    assert check_of(output)["Modal"] == ("ok", IN_BOTH.format(path=MODALS_CONFIG))


def test_store_token_names_the_copy_of_modals_config_it_changed(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    copy = f"{MODALS_CONFIG}.before-berd-20261127-160000-000001"
    machine.modal.stores = replace(machine.modal.stores, backup=copy)

    assert berd_setup("--store-token") == 0

    assert capsys.readouterr().out.splitlines()[1:3] == [
        f"Backed up {MODALS_CONFIG} as {copy}",
        f"Stored the Modal token of the environment in {MODALS_CONFIG}",
    ]


@pytest.mark.parametrize("options", [[], ["--store-token"]])
def test_token_that_modals_config_holds_already_is_ok_and_stored_no_second_time(
    machine: Machine, capsys: pytest.CaptureFixture[str], options: list[str]
) -> None:
    machine.modal.kept = SAME_IN_THE_CONFIG
    machine.modal.stores = Stored(path=MODALS_CONFIG)

    assert berd_setup(*options) == 0

    output = capsys.readouterr().out
    assert machine.modal.stored == len(options)
    assert (f"Unchanged {MODALS_CONFIG}\n" in output) == bool(options)
    assert "Stored" not in output
    assert check_of(output)["Modal"] == ("ok", IN_BOTH.format(path=MODALS_CONFIG))


def test_another_token_in_modals_config_is_named_with_the_step_that_replaces_it(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    machine.modal.kept = Kept(OTHER, MODALS_CONFIG)

    assert berd_setup() == 0

    assert machine.modal.stored == 0
    assert check_of(capsys.readouterr().out)["Modal"] == (
        "ok",
        f"{ACCEPTED} Modal's config {MODALS_CONFIG} holds another token, and an AI "
        "client that does not pass its environment on to its MCP servers gives "
        f"them that one. {STORE_STEP} stores the token of the environment there.",
    )


def test_token_that_could_not_be_stored_is_missing_and_the_rest_is_set_up(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    machine.modal.stores = Stored(
        path=MODALS_CONFIG, problem="[Errno 13] Permission denied"
    )

    assert berd_setup("--store-token") == 1

    check = check_of(capsys.readouterr().out)
    assert check["Modal"] == (
        "missing",
        f"{ACCEPTED} It was not stored in Modal's config: [Errno 13] Permission "
        "denied. Then: berd setup --store-token",
    )
    assert check["Cursor"][0] == "ok"


@pytest.mark.parametrize(
    ("token", "state", "detail"),
    [
        (
            replace(IN_THE_ENVIRONMENT, accepted=None, problem="No answer."),
            "missing",
            "token from the environment (MODAL_TOKEN_ID and MODAL_TOKEN_SECRET). "
            "Modal did not say whether it accepts it: No answer. So it was not "
            "stored in Modal's config. Then: berd setup --store-token",
        ),
        (
            replace(IN_THE_ENVIRONMENT, accepted=False, problem="Token not found"),
            "missing",
            "Modal refuses the token from the environment (MODAL_TOKEN_ID and "
            "MODAL_TOKEN_SECRET): Token not found. Set a token Modal accepts in "
            "the variables, or unset them.",
        ),
        (
            NO_TOKEN,
            "missing",
            f"No Modal token on this machine. {SIGN_IN_FIX}. An agent sets "
            f"MODAL_TOKEN_ID and MODAL_TOKEN_SECRET and runs {STORE_STEP}.",
        ),
        (
            IN_THE_CONFIG,
            "ok",
            "token from Modal's config /home/alice/.modal.toml, accepted by Modal.",
        ),
    ],
)
def test_store_token_stores_nothing_but_a_token_of_the_environment_modal_accepts(
    machine: Machine,
    capsys: pytest.CaptureFixture[str],
    token: Token,
    state: str,
    detail: str,
) -> None:
    machine.modal.token = token

    berd_setup("--store-token")

    assert machine.modal.stored == 0
    assert machine.modal.sign_ins == 0
    assert check_of(capsys.readouterr().out)["Modal"] == (state, detail)


@pytest.mark.parametrize(
    ("only_in_the_shell", "reason"),
    [
        (
            ["MODAL_CONFIG_PATH"],
            f": MODAL_CONFIG_PATH is set here. Unset it and run {STORE_STEP} again.",
        ),
        (
            ["MODAL_CONFIG_PATH", "MODAL_PROFILE"],
            ": MODAL_CONFIG_PATH and MODAL_PROFILE are set here. Unset them and run "
            f"{STORE_STEP} again.",
        ),
        ([], "."),
    ],
)
def test_token_stored_where_a_client_does_not_look_is_missing_with_the_reason(
    machine: Machine,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    only_in_the_shell: list[str],
    reason: str,
) -> None:
    monkeypatch.delenv("MODAL_CONFIG_PATH")
    for name in only_in_the_shell:
        monkeypatch.setenv(name, "studio")
    machine.modal.stores = Stored(path="/srv/modal.toml", changed=True)
    machine.modal.kept_once_stored = NOT_IN_THE_CONFIG

    assert berd_setup("--store-token") == 1

    assert check_of(capsys.readouterr().out)["Modal"] == (
        "missing",
        f"{ACCEPTED} It is stored in /srv/modal.toml, but a program that does not "
        f"get the environment of this shell does not find it there{reason}",
    )


def test_other_servers_and_settings_of_a_client_stay_and_the_file_is_backed_up(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    before = json.dumps(THEIR_CONFIG, indent=4)
    machine.cursor_config.parent.mkdir()
    machine.cursor_config.write_text(before)
    machine.cursor_config.chmod(0o640)

    assert berd_setup() == 0

    after = json.loads(machine.cursor_config.read_text())
    assert after == {
        "theme": "dark",
        "mcpServers": {**THEIR_CONFIG["mcpServers"], "berd": SERVER},
    }
    [backup] = backups_of(machine.cursor_config)
    assert backup.read_text() == before
    assert stat.S_IMODE(backup.stat().st_mode) == 0o640
    assert stat.S_IMODE(machine.cursor_config.stat().st_mode) == 0o640
    assert f"Backed up {machine.cursor_config} as {backup}\n" in capsys.readouterr().out
    assert backups_of(machine.desktop_config) == []


def cursor_on_path(machine: Machine, settings: Path) -> None:
    machine.tool("cursor", "#!/bin/sh\n")


def cursor_agent_on_path(machine: Machine, settings: Path) -> None:
    machine.tool("cursor-agent", "#!/bin/sh\n")


def settings_of_cursor(machine: Machine, settings: Path) -> None:
    (settings / "Cursor").mkdir(parents=True)


def cursor_app(machine: Machine, settings: Path) -> None:
    (machine.home / "Applications" / "Cursor.app").mkdir(parents=True)


def settings_of_claude_desktop(machine: Machine, settings: Path) -> None:
    (settings / "Claude").mkdir(parents=True)
    (settings / "Claude" / "config.json").write_text("{}")


def claude_app(machine: Machine, settings: Path) -> None:
    (machine.home / "Applications" / "Claude.app").mkdir(parents=True)


def client_configs(machine: Machine, platform: str) -> dict[str, Path]:
    return {
        "Cursor": machine.cursor_config,
        "Claude Desktop": claude_desktop_config(machine.home, platform),
    }


@pytest.mark.parametrize(
    ("client", "installed", "platform"),
    [
        ("Cursor", cursor_on_path, "linux"),
        ("Cursor", cursor_agent_on_path, "linux"),
        ("Cursor", settings_of_cursor, "linux"),
        ("Cursor", settings_of_cursor, "darwin"),
        ("Cursor", cursor_app, "darwin"),
        ("Claude Desktop", settings_of_claude_desktop, "linux"),
        ("Claude Desktop", settings_of_claude_desktop, "darwin"),
        ("Claude Desktop", claude_app, "darwin"),
    ],
)
def test_client_that_is_on_the_machine_is_not_said_to_be_missing_from_it(
    machine: Machine,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    client: str,
    installed: Callable[[Machine, Path], None],
    platform: str,
) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    configs = client_configs(machine, platform)
    installed(machine, configs["Claude Desktop"].parent.parent)
    other = "Claude Desktop" if client == "Cursor" else "Cursor"

    berd_setup()

    check = check_of(capsys.readouterr().out)
    assert check[client] == ("ok", f"berd in {configs[client]}")
    assert check[other] == (
        "ok",
        f"berd in {configs[other]}. {NOT_FOUND.format(client=other)}",
    )


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_what_setup_wrote_for_a_client_does_not_make_the_client_one_of_the_machine(
    machine: Machine,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    platform: str,
) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    desktop_config = client_configs(machine, platform)["Claude Desktop"]
    desktop_config.parent.mkdir(parents=True)
    desktop_config.write_text(json.dumps(THEIR_CONFIG))
    berd_setup()
    first = check_of(capsys.readouterr().out)

    berd_setup()

    second = check_of(capsys.readouterr().out)
    assert backups_of(desktop_config) != []
    assert second == first
    for client in ("Cursor", "Claude Desktop"):
        assert second[client][1].endswith(NOT_FOUND.format(client=client))


def test_zip_files_of_the_skills_are_for_a_claude_desktop_that_is_installed_later(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    assert berd_setup() == 0

    assert check_of(capsys.readouterr().out)["Skills"] == (
        "ok",
        "for Cursor. No Claude Desktop was found on this machine: the zip files in "
        f"{machine.home / 'berd-skills'} are for one that is installed later.",
    )
    assert (machine.home / "berd-skills/render-flow.zip").is_file()


def test_claude_desktop_that_is_on_the_machine_is_told_to_upload_the_zip_files(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    settings_of_claude_desktop(machine, machine.desktop_config.parent.parent)
    machine.install_claude()

    assert berd_setup() == 0

    assert check_of(capsys.readouterr().out)["Skills"] == (
        "ok",
        "for Cursor and Claude Code. Claude Desktop takes them as an upload: the "
        f"zip files in {machine.home / 'berd-skills'}, under Customize, "
        "Skills",
    )


def test_app_of_a_mac_is_no_client_of_a_linux_machine(
    machine: Machine,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    cursor_app(machine, machine.home)
    claude_app(machine, machine.home)

    assert berd_setup() == 0

    check = check_of(capsys.readouterr().out)
    for client in ("Cursor", "Claude Desktop"):
        assert check[client][1].endswith(NOT_FOUND.format(client=client))


def test_copy_of_a_file_is_readable_by_its_owner_alone_until_it_has_the_files_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "config.json"
    config.write_text('{"key": "kept to its owner"}')
    config.chmod(0o640)
    modes_before = []
    copystat = shutil.copystat

    def copy_the_mode(source: Path, copy: Path) -> None:
        modes_before.append(stat.S_IMODE(copy.stat().st_mode))
        copystat(source, copy)

    monkeypatch.setattr(shutil, "copystat", copy_the_mode)
    before = os.umask(0)
    try:
        backup = backed_up(config)
    finally:
        os.umask(before)

    assert modes_before == [0o600]
    assert stat.S_IMODE(backup.stat().st_mode) == 0o640
    assert backup.read_text() == '{"key": "kept to its owner"}'


def test_variables_someone_gave_the_server_stay_and_the_two_of_setup_are_set_anew(
    machine: Machine,
) -> None:
    ffmpeg = machine.tool("ffmpeg", "#!/bin/sh\n")
    theirs = {
        "BERD_STORAGE": "/Volumes/renders",
        "BERD_BLENDER": "/Applications/Blender 4.5.app/Contents/MacOS/Blender",
        "BERD_FFMPEG": "/old/ffmpeg",
    }
    machine.cursor_config.parent.mkdir()
    machine.cursor_config.write_text(
        json.dumps({"mcpServers": {"berd": {**SERVER, "env": theirs}}})
    )

    assert berd_setup() == 0

    assert servers_in(machine.cursor_config)["berd"] == {
        **SERVER,
        "env": {
            "BERD_STORAGE": "/Volumes/renders",
            "BERD_FFMPEG": str(ffmpeg),
        },
    }
    assert servers_in(machine.desktop_config)["berd"] == {
        **SERVER,
        "env": {"BERD_FFMPEG": str(ffmpeg)},
    }


@pytest.mark.parametrize(
    ("broken", "reason"),
    [
        ('{"mcpServers": {', "is not valid JSON"),
        ('{"mcpServers": []}', "does not hold a JSON object"),
    ],
)
def test_client_configuration_it_cannot_read_stays_as_it_is_and_the_rest_goes_on(
    machine: Machine, capsys: pytest.CaptureFixture[str], broken: str, reason: str
) -> None:
    machine.cursor_config.parent.mkdir()
    machine.cursor_config.write_text(broken)

    assert berd_setup() == 1

    state, detail = check_of(capsys.readouterr().out)["Cursor"]
    assert state == "missing"
    assert detail.startswith(f"{machine.cursor_config} {reason}")
    assert detail.endswith("Repair or remove it, then run berd setup again.")
    assert machine.cursor_config.read_text() == broken
    assert backups_of(machine.cursor_config) == []
    assert servers_in(machine.desktop_config) == {"berd": SERVER}


@pytest.mark.parametrize("folder_variable", [None, "CLAUDE_CONFIG_DIR"])
def test_claude_code_gets_the_server_through_its_own_command_once(
    machine: Machine,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    folder_variable: str | None,
) -> None:
    calls = machine.install_claude()
    config = machine.claude_code_config
    if folder_variable:
        config = machine.home / "claude-settings" / ".claude.json"
        monkeypatch.setenv(folder_variable, str(config.parent))
    config.parent.mkdir(exist_ok=True)
    config.write_text('{"userID": "alice"}')

    assert berd_setup() == 0
    first = capsys.readouterr().out
    assert berd_setup() == 0
    second = capsys.readouterr().out

    assert [json.loads(line) for line in calls.read_text().splitlines()] == [
        ["mcp", "remove", "--scope", "user", "berd"],
        ["mcp", "add-json", "--scope", "user", "berd", json.dumps(SERVER)],
    ]
    [backup] = backups_of(config)
    assert backup.read_text() == '{"userID": "alice"}'
    assert f"Backed up {config} as {backup}\n" in first
    assert "Registered berd with Claude Code\n" in first
    assert f"Unchanged {config}\n" in second
    assert check_of(second)["Claude Code"] == ("ok", f"berd in {config}")
    assert check_of(second)["Skills"][1].startswith("for Cursor and Claude Code.")
    assert (machine.home / ".claude/skills/render-flow/SKILL.md").is_file()


def test_claude_code_that_refuses_the_server_is_missing_and_the_rest_goes_on(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    machine.install_claude(refuses=True)

    assert berd_setup() == 1

    assert check_of(capsys.readouterr().out)["Claude Code"] == (
        "missing",
        f"{machine.tools / 'claude'} could not add berd: "
        "Invalid configuration. Then: berd setup",
    )
    assert (machine.home / ".cursor/skills/render-flow/SKILL.md").is_file()


def test_blender_named_in_the_environment_is_taken_and_named_to_the_server(
    machine: Machine,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    theirs = program(tmp_path / "their blender" / "blender", BLENDER)
    monkeypatch.setenv(blender_executable.BLENDER_VARIABLE, str(theirs))

    assert berd_setup() == 0

    output = capsys.readouterr().out
    assert f"Found Blender 5.2.5: {theirs}\n" in output
    assert set(machine.blenders_started()) == {str(theirs)}
    assert servers_in(machine.cursor_config)["berd"] == {
        **SERVER,
        "env": {"BERD_BLENDER": str(theirs)},
    }
    assert output.endswith(
        f"\n{OPEN_BLENDER_AND_NO_CLIENT.format(way=f"'{theirs}'", does=RENDERS)}\n"
    )


def test_machine_with_no_display_is_told_of_the_blender_on_modal_instead(
    machine: Machine,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("DISPLAY")

    assert berd_setup() == 0

    output = capsys.readouterr().out
    assert "Open Blender" not in output
    assert output.endswith(
        f"\n\n{NO_DISPLAY_AND_NO_CLIENT.format(in_a_shell='In a shell,')}\n"
        f"{SCENE_FILE}\n"
    )


def test_machine_with_no_display_and_no_token_is_told_what_the_token_is_for(
    machine: Machine,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("DISPLAY")
    machine.modal.token = NO_TOKEN

    assert berd_setup() == 1

    output = capsys.readouterr().out
    assert "Open Blender" not in output
    in_a_shell = "Once Modal has a token, in a shell,"
    assert output.endswith(
        f"\n\n{NOT_SET_UP.format(names='Modal')}\n"
        f"{NO_DISPLAY_AND_NO_CLIENT.format(in_a_shell=in_a_shell)}\n"
        f"{SCENE_FILE}{JOB_RENDERS_HERE}\n"
    )


def test_machine_with_no_display_whose_token_is_there_is_not_told_to_get_one(
    machine: Machine,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("DISPLAY")
    theirs = machine.home / ".cursor/skills/render-flow/SKILL.md"
    theirs.parent.mkdir(parents=True)
    theirs.write_text("my own render flow")

    assert berd_setup() == 1

    assert capsys.readouterr().out.endswith(
        f"\n\n{NOT_SET_UP.format(names='Skills')}\n"
        f"{NO_DISPLAY_AND_NO_CLIENT.format(in_a_shell='In a shell,')}\n"
        f"{SCENE_FILE}\n"
    )


def test_every_part_that_is_missing_is_named_in_the_last_lines(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    machine.modal.token = NO_TOKEN
    machine.cursor_config.parent.mkdir()
    machine.cursor_config.write_text("{")

    assert berd_setup() == 1

    lines = capsys.readouterr().out.split("\n\n")[2].splitlines()
    assert lines[0] == (
        "Not set up yet: Modal, Cursor. Their lines above say what to do."
    )
    assert lines[1].startswith("Open Blender (")
    assert len(lines) == 2


def test_machine_without_a_blender_is_not_told_to_open_one(
    machine: Machine,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    machine.blender.unlink()
    monkeypatch.setattr(blender_executable, "pinned_blenders", lambda platform: [])
    monkeypatch.setattr(blender_executable, "this_platform", lambda: "linux-aarch64")

    assert berd_setup() == 1

    output = capsys.readouterr().out
    assert output.endswith(f"\n\n{NOT_SET_UP.format(names='Blender')}\n")
    assert "Open Blender" not in output


def test_machine_with_no_display_is_told_of_the_commands_beside_the_tool(
    machine: Machine,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("DISPLAY")
    machine.tool("cursor", "#!/bin/sh\n")
    berd_setup()
    last_line = capsys.readouterr().out.splitlines()[-2]
    with pytest.raises(SystemExit):
        main(["--help"])
    commands = capsys.readouterr().out.split("positional arguments:")[1].split()

    named = re.findall(r"`berd (\w+)`", last_line)
    assert "the tool start_workstation" in last_line
    assert sorted(set(named)) == ["look", "python", "up"]
    assert set(named) <= set(commands)
    assert "they find the workstation of this machine by themselves" in last_line
    assert workstation.WORKSTATION_VARIABLE not in last_line


def test_machine_with_a_display_is_not_told_of_the_commands_of_a_workstation(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    assert berd_setup() == 0

    output = capsys.readouterr().out
    assert "\nOpen Blender (" in output
    assert "berd up" not in output


@pytest.mark.parametrize("has_ffmpeg", [False, True])
@pytest.mark.parametrize(
    "token",
    [
        IN_THE_ENVIRONMENT,
        IN_THE_CONFIG,
        replace(IN_THE_CONFIG, accepted=None, problem="No network."),
    ],
)
def test_machine_with_a_token_is_told_that_the_client_renders_with_or_without_ffmpeg(
    machine: Machine,
    capsys: pytest.CaptureFixture[str],
    token: Token,
    has_ffmpeg: bool,
) -> None:
    machine.modal.token = token
    if has_ffmpeg:
        machine.tool("ffmpeg", "#!/bin/sh\n")

    assert berd_setup() == 0

    output = capsys.readouterr().out
    assert check_of(output)["ffmpeg"][0] == ("ok" if has_ffmpeg else "skipped")
    assert output.endswith(f"\n\n{last_line(machine, RENDERS)}\n")


def test_machine_without_a_token_that_has_ffmpeg_is_told_it_renders_on_this_machine(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    machine.modal.token = NO_TOKEN
    machine.tool("ffmpeg", "#!/bin/sh\n")

    assert berd_setup() == 1

    assert capsys.readouterr().out.endswith(
        f"\n\n{NOT_SET_UP.format(names='Modal')}\n{last_line(machine, RENDERS_HERE)}\n"
    )


def test_machine_without_a_token_and_without_ffmpeg_is_told_that_no_video_renders_yet(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    machine.modal.token = NO_TOKEN

    assert berd_setup() == 1

    output = capsys.readouterr().out
    assert check_of(output)["ffmpeg"][0] == "skipped"
    assert output.endswith(
        f"\n\n{NOT_SET_UP.format(names='Modal')}\n"
        f"{last_line(machine, RENDERS_NO_VIDEO)}\n"
    )


@pytest.mark.parametrize(
    ("has_ffmpeg", "does"), [(True, RENDERS_HERE), (False, RENDERS_NO_VIDEO)]
)
def test_token_that_modal_refuses_promises_no_more_than_no_token_does(
    machine: Machine,
    capsys: pytest.CaptureFixture[str],
    has_ffmpeg: bool,
    does: str,
) -> None:
    machine.modal.token = replace(
        IN_THE_CONFIG, accepted=False, problem="Token not found"
    )
    if has_ffmpeg:
        machine.tool("ffmpeg", "#!/bin/sh\n")

    assert berd_setup() == 1

    assert capsys.readouterr().out.splitlines()[-1] == last_line(machine, does)


def test_machine_without_a_token_whose_blender_cannot_draw_is_promised_cycles_alone(
    machine: Machine,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    machine.modal.token = NO_TOKEN
    machine.tool("ffmpeg", "#!/bin/sh\n")
    cannot_draw(machine, monkeypatch)

    assert berd_setup() == 1

    output = capsys.readouterr().out
    assert check_of(output)["EEVEE"][0] == "skipped"
    assert output.splitlines()[-1] == last_line(machine, RENDERS_CYCLES_HERE)


def test_blender_that_cannot_draw_changes_nothing_where_no_video_renders_anyway(
    machine: Machine,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    machine.modal.token = NO_TOKEN
    cannot_draw(machine, monkeypatch)

    assert berd_setup() == 1

    assert capsys.readouterr().out.splitlines()[-1] == (
        last_line(machine, RENDERS_NO_VIDEO)
    )


def test_blender_that_cannot_draw_changes_nothing_for_a_machine_that_renders_on_modal(
    machine: Machine,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    machine.tool("ffmpeg", "#!/bin/sh\n")
    cannot_draw(machine, monkeypatch)

    assert berd_setup() == 0

    output = capsys.readouterr().out
    assert check_of(output)["EEVEE"][0] == "skipped"
    assert output.splitlines()[-1] == last_line(machine, RENDERS)


def test_another_part_that_is_missing_leaves_the_promise_of_a_render_as_it_is(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    machine.cursor_config.parent.mkdir()
    machine.cursor_config.write_text("{")

    assert berd_setup() == 1

    assert capsys.readouterr().out.endswith(
        f"\n\n{NOT_SET_UP.format(names='Cursor')}\n{last_line(machine, RENDERS)}\n"
    )


def with_cursor(machine: Machine) -> None:
    machine.tool("cursor-agent", "#!/bin/sh\n")


def with_claude_desktop(machine: Machine) -> None:
    settings_of_claude_desktop(machine, machine.desktop_config.parent.parent)


def with_claude_code(machine: Machine) -> None:
    machine.install_claude()


CLIENTS_FOUND = [
    ([with_cursor], "Cursor"),
    ([with_claude_desktop], "Claude Desktop"),
    ([with_claude_code], "Claude Code"),
    ([with_cursor, with_claude_desktop], "Cursor and Claude Desktop"),
    ([with_claude_code, with_cursor], "Cursor and Claude Code"),
    (
        [with_cursor, with_claude_desktop, with_claude_code],
        "Cursor, Claude Desktop and Claude Code",
    ),
]


@pytest.mark.parametrize(("found", "named"), CLIENTS_FOUND)
def test_machine_with_a_display_is_told_to_start_only_the_clients_that_were_found(
    machine: Machine,
    capsys: pytest.CaptureFixture[str],
    found: list[Callable[[Machine], None]],
    named: str,
) -> None:
    for client in found:
        client(machine)

    assert berd_setup() == 0

    assert capsys.readouterr().out.splitlines()[-1] == (
        f"Open Blender ({setup.way_to_open(machine.blender)}) and start {named} "
        "again. The AI client then sees and renders the scene that is open."
    )


@pytest.mark.parametrize(("found", "named"), CLIENTS_FOUND)
@pytest.mark.parametrize(
    ("token", "start", "renders"),
    [
        (IN_THE_CONFIG, "Start", ""),
        (NO_TOKEN, "Once Modal has a token, start", JOB_RENDERS_HERE),
    ],
)
def test_machine_with_no_display_is_told_to_start_only_the_clients_that_were_found(
    machine: Machine,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    found: list[Callable[[Machine], None]],
    named: str,
    token: Token,
    start: str,
    renders: str,
) -> None:
    no_display(monkeypatch)
    machine.modal.token = token
    for client in found:
        client(machine)

    berd_setup()

    assert capsys.readouterr().out.splitlines()[-2:] == [
        NO_DISPLAY.format(start=start, clients=named),
        f"{SCENE_FILE}{renders}",
    ]


def test_machine_with_a_display_and_no_client_is_told_what_a_later_one_and_a_shell_do(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    assert berd_setup() == 0

    output = capsys.readouterr().out
    assert check_of(output)["Cursor"][1].endswith(NOT_FOUND.format(client="Cursor"))
    assert output.splitlines()[-1] == (
        f"Open Blender ({setup.way_to_open(machine.blender)}). No AI client was "
        "found on this machine: one that is installed later then sees and renders "
        "the scene that is open. In a shell, `berd look`, `berd python`, "
        "`berd snapshot` and `berd submit` do the same."
    )
    assert "start" not in output.splitlines()[-1].replace("start_workstation", "")


@pytest.mark.parametrize(
    ("token", "in_a_shell", "renders"),
    [
        (IN_THE_CONFIG, "In a shell,", ""),
        (NO_TOKEN, "Once Modal has a token, in a shell,", JOB_RENDERS_HERE),
    ],
)
def test_machine_with_no_display_and_no_client_is_told_the_way_through_a_shell(
    machine: Machine,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    token: Token,
    in_a_shell: str,
    renders: str,
) -> None:
    no_display(monkeypatch)
    machine.modal.token = token

    berd_setup()

    through_a_shell, from_a_file = capsys.readouterr().out.splitlines()[-2:]
    assert through_a_shell == NO_DISPLAY_AND_NO_CLIENT.format(in_a_shell=in_a_shell)
    assert from_a_file == f"{SCENE_FILE}{renders}"
    assert "Cursor" not in through_a_shell + from_a_file
    assert "Claude" not in through_a_shell + from_a_file


def test_way_through_a_shell_is_the_one_of_step_5_of_the_guide(
    machine: Machine,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    no_display(monkeypatch)
    berd_setup()
    last = capsys.readouterr().out.splitlines()[-2]
    with pytest.raises(SystemExit):
        main(["--help"])
    commands = capsys.readouterr().out.split("positional arguments:")[1].split()
    guide = GUIDE.read_text()
    heading = "## An agent with only a Modal token\n"
    step_5 = guide.split(heading)[1].split("\n5. ")[1].split("\n6. ")[0]
    rows = [line for line in step_5.splitlines() if line.lstrip().startswith("| ")]
    in_the_guide = [
        command
        for row in rows[2:]
        for command in re.findall(r"`berd (\w+)", row.split(" | ")[-1])
    ]

    named = re.findall(r"`berd (\w+)`", last.split(". `berd up` starts")[0])
    assert named == list(dict.fromkeys(in_the_guide))
    assert set(named) <= set(commands)
    assert f"\n  {last}\n" in guide
    assert f"{heading.strip('# \n')}" in last


def test_client_that_was_found_and_is_not_set_up_is_named_all_the_same(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    with_cursor(machine)
    machine.cursor_config.parent.mkdir()
    machine.cursor_config.write_text("{")

    assert berd_setup() == 1

    assert capsys.readouterr().out.endswith(
        f"\n\n{NOT_SET_UP.format(names='Cursor')}\n"
        f"{last_line(machine, RENDERS, 'Cursor')}\n"
    )


def test_what_waits_for_modal_and_ffmpeg_is_said_of_the_clients_that_were_found(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    with_cursor(machine)
    with_claude_desktop(machine)
    machine.modal.token = NO_TOKEN

    assert berd_setup() == 1

    assert capsys.readouterr().out.splitlines()[-1] == (
        last_line(machine, RENDERS_NO_VIDEO, "Cursor and Claude Desktop")
    )


@pytest.mark.parametrize("variable", ["DISPLAY", "WAYLAND_DISPLAY"])
def test_machine_with_a_display_is_told_to_open_blender(
    machine: Machine,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    variable: str,
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("DISPLAY")
    monkeypatch.setenv(variable, "wayland-0")

    assert berd_setup() == 0

    output = capsys.readouterr().out
    assert "\nOpen Blender (" in output
    assert "no display" not in output


@pytest.mark.parametrize("platform", ["darwin", "win32"])
def test_only_a_linux_machine_can_be_without_a_display(
    monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    assert not setup.has_a_display()

    monkeypatch.setattr(sys, "platform", platform)
    assert setup.has_a_display()


def test_blender_app_of_a_mac_is_found_and_opened_as_an_app(
    machine: Machine,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    machine.blender.unlink()
    app = machine.home / "Applications" / "Blender.app"
    in_the_app = program(app / "Contents" / "MacOS" / "Blender", BLENDER)
    monkeypatch.setattr(sys, "platform", "darwin")

    assert berd_setup() == 0

    output = capsys.readouterr().out
    desktop_config = (
        machine.home / "Library/Application Support/Claude/claude_desktop_config.json"
    )
    assert f"Found Blender 5.2.5: {in_the_app}\n" in output
    assert servers_in(desktop_config)["berd"]["env"] == {
        "BERD_BLENDER": str(in_the_app)
    }
    assert f"\nOpen Blender (open {app}). No AI client was found" in output


@pytest.fixture
def pinned_archive(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> PinnedBlender:
    machine.blender.unlink()
    folder = "blender-test"
    program(tmp_path / "tree" / folder / "blender", BLENDER)
    archive = tmp_path / f"{folder}.tar.xz"
    with tarfile.open(archive, "w:xz") as tar:
        tar.add(tmp_path / "tree" / folder, arcname=folder)
    build = PinnedBlender(
        version=VERSION,
        archive=archive.name,
        sha256=blender_executable.sha256_of(archive),
        size=PINNED_ARCHIVE_BYTES,
        urls=(archive.as_uri(),),
    )
    monkeypatch.setattr(blender_executable, "pinned_blenders", lambda platform: [build])
    return build


def test_machine_with_another_blender_gets_the_pinned_one_beside_it(
    machine: Machine, pinned_archive: PinnedBlender, capsys: pytest.CaptureFixture[str]
) -> None:
    newer = machine.tool("blender", BLENDER.replace("VERSION", "5.3.0"))
    broken = machine.home / "broken" / "blender"

    assert berd_setup() == 0

    captured = capsys.readouterr()
    installed = executable_of(pinned_archive, blender_executable.install_root())
    assert captured.out.splitlines()[1:5] == [
        f"Passed over {newer}: it is Blender 5.3.0, and berd renders with 5.2.5",
        "Installing Blender 5.2.5",
        f"Installed Blender 5.2.5: {installed}",
        f"Installed {machine.addon}",
    ]
    assert f"Downloading {pinned_archive.urls[0]}\n" in captured.err
    assert check_of(captured.out)["Blender"] == ("ok", f"5.2.5, {installed}")
    assert servers_in(machine.cursor_config) == {"berd": SERVER}
    assert str(newer) in machine.blenders_started()
    assert not broken.exists()


SKIPPED_BLENDER = (
    "skipped",
    "not installed: this machine has no display and renders on Modal. For a "
    "snapshot of a scene file or a render on this machine: berd blender install, a "
    "download of 123 MB",
)


@pytest.fixture
def only_modal(machine: Machine, monkeypatch: pytest.MonkeyPatch) -> Machine:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("DISPLAY")
    monkeypatch.delenv("BERD_STORAGE", raising=False)
    machine.modal.kept = SAME_IN_THE_CONFIG
    return machine


def a_mac(machine: Machine, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")


def a_linux_with_a_display(machine: Machine, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")


def no_token(machine: Machine, monkeypatch: pytest.MonkeyPatch) -> None:
    machine.modal.token = NO_TOKEN


def a_token_modal_could_not_be_asked_about(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine.modal.token = replace(IN_THE_CONFIG, accepted=None, problem="No network.")


def a_token_no_server_of_a_client_finds(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine.modal.kept = NOT_IN_THE_CONFIG


def a_storage_folder_in_the_shell(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BERD_STORAGE", "~/renders")


def a_storage_folder_for_the_server_of_cursor(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = {**SERVER, "env": {"BERD_STORAGE": "/srv/renders"}}
    machine.cursor_config.parent.mkdir()
    machine.cursor_config.write_text(json.dumps({"mcpServers": {"berd": entry}}))


def a_storage_folder_for_the_server_of_claude_code(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = {**SERVER, "env": {"BERD_STORAGE": "/srv/renders"}}
    machine.claude_code_config.write_text(json.dumps({"mcpServers": {"berd": entry}}))


def a_client_configuration_that_cannot_be_read(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine.desktop_config.parent.mkdir(parents=True)
    machine.desktop_config.write_text("{")


def test_machine_with_no_display_that_renders_on_modal_downloads_no_blender(
    only_modal: Machine,
    pinned_archive: PinnedBlender,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert berd_setup() == 0

    captured = capsys.readouterr()
    check = check_of(captured.out)
    assert "Downloading" not in captured.err
    installed = blender_executable.install_root().rglob("*")
    assert [path for path in installed if path.is_file()] == []
    assert only_modal.blenders_started() == []
    assert captured.out.splitlines()[1] == (
        "Skipped Blender: this machine has no display and renders on Modal"
    )
    assert check["Blender"] == SKIPPED_BLENDER
    assert "Blender add-on" not in check
    assert check["MCP server"][0] == "ok"
    assert servers_in(only_modal.cursor_config) == {"berd": SERVER}
    assert captured.out.endswith(
        f"\n\n{NO_DISPLAY_AND_NO_CLIENT.format(in_a_shell='In a shell,')}\n"
        f"{SCENE_FILE}{BRINGS_BLENDER.format(megabytes=123)}\n"
    )


def test_machine_that_got_no_blender_and_has_a_client_is_told_what_brings_one_too(
    only_modal: Machine,
    pinned_archive: PinnedBlender,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with_cursor(only_modal)

    assert berd_setup() == 0

    assert capsys.readouterr().out.splitlines()[-2:] == [
        NO_DISPLAY.format(start="Start", clients="Cursor"),
        f"{SCENE_FILE}{BRINGS_BLENDER.format(megabytes=123)}",
    ]


def test_machine_that_got_no_blender_and_has_no_pinned_build_is_not_sent_to_the_install(
    only_modal: Machine,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    only_modal.blender.unlink()
    monkeypatch.setattr(blender_executable, "pinned_blenders", lambda platform: [])
    monkeypatch.setattr(blender_executable, "this_platform", lambda: "linux-aarch64")

    assert berd_setup() == 0

    output = capsys.readouterr().out
    assert check_of(output)["Blender"] == (
        "skipped",
        "not installed: this machine has no display and renders on Modal. For a "
        "snapshot of a scene file or a render on this machine: "
        f"{NO_BUILD_FOR_THIS_MACHINE}",
    )
    assert output.splitlines()[-1] == (
        f"{SCENE_FILE} This machine has no Blender yet: {NO_BUILD_FOR_THIS_MACHINE}"
    )
    assert "berd blender install" not in output


def test_machine_with_no_display_whose_blender_did_not_install_is_sent_to_its_line(
    machine: Machine,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    no_display(monkeypatch)
    machine.modal.token = NO_TOKEN
    machine.blender.unlink()
    monkeypatch.setattr(blender_executable, "pinned_blenders", lambda platform: [])
    monkeypatch.setattr(blender_executable, "this_platform", lambda: "linux-aarch64")

    assert berd_setup() == 1

    output = capsys.readouterr().out
    assert check_of(output)["Blender"][0] == "missing"
    assert output.splitlines()[-3:] == [
        "Not set up yet: Modal, Blender. Their lines above say what to do.",
        NO_DISPLAY_AND_NO_CLIENT.format(
            in_a_shell="Once Modal has a token, in a shell,"
        ),
        f"{SCENE_FILE}{JOB_RENDERS_HERE} This machine has no Blender yet: the line "
        "Blender above says what to do.",
    ]


def test_download_setup_names_is_the_size_of_the_archive_the_lock_pins(
    only_modal: Machine,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    only_modal.blender.unlink()
    (pinned,) = pinned_blenders(LINUX)
    monkeypatch.setattr(blender_executable, "this_platform", lambda: LINUX)

    assert berd_setup() == 0

    output = capsys.readouterr().out
    megabytes = pinned.size // (1024 * 1024)
    guide = GUIDE.read_text()
    assert check_of(output)["Blender"][1].endswith(
        f"berd blender install, a download of {megabytes} MB"
    )
    assert output.splitlines()[-1] == (
        f"{SCENE_FILE}{BRINGS_BLENDER.format(megabytes=megabytes)}"
    )
    assert f"\nskipped    Blender         {check_of(output)['Blender'][1]}\n" in guide
    assert f"\n{output.splitlines()[-1]}\n" in guide
    assert f"which for Linux is {megabytes} MB" in guide


def test_line_on_a_scene_file_names_commands_and_a_tool_argument_that_berd_has(
    only_modal: Machine,
    pinned_archive: PinnedBlender,
    capsys: pytest.CaptureFixture[str],
) -> None:
    berd_setup()
    last = capsys.readouterr().out.splitlines()[-1]
    parser = command_line()
    tools = {tool.name: tool for tool in asyncio.run(mcp_server.server.list_tools())}

    named = re.findall(r"`berd ([^`]+)`", last)
    assert named == ["snapshot --scene FILE", "submit", "blender install"]
    snapshot, submit, install = (command.split() for command in named)
    assert parser.parse_args(snapshot).scene == Path("FILE")
    assert parser.parse_args([*submit, "3f9a1c0b77e2"]).snapshot == "3f9a1c0b77e2"
    assert parser.parse_args(install).run is blender_executable.run_install
    assert "The tool save_snapshot takes the file as scene." in last
    assert "scene" in tools["save_snapshot"].inputSchema["properties"]


def test_machine_with_a_display_is_told_nothing_of_a_scene_file(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    with_cursor(machine)

    assert berd_setup() == 0

    output = capsys.readouterr().out
    assert output.splitlines()[-1] == last_line(machine, RENDERS, "Cursor")
    assert output.splitlines()[-2] == ""
    assert "scene file" not in output


@pytest.mark.parametrize("storage", [None, "modal://scenes"])
def test_token_in_modals_config_and_a_modal_volume_leave_the_blender_out_as_well(
    only_modal: Machine,
    pinned_archive: PinnedBlender,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    storage: str | None,
) -> None:
    only_modal.modal.token = IN_THE_CONFIG
    if storage:
        monkeypatch.setenv("BERD_STORAGE", storage)
    berd_setup()
    first = capsys.readouterr()

    assert berd_setup() == 0

    second = capsys.readouterr()
    assert check_of(first.out)["Blender"] == SKIPPED_BLENDER
    assert check_of(second.out) == check_of(first.out)
    assert "Downloading" not in first.err + second.err


@pytest.mark.parametrize(
    "machine_that_uses_a_blender",
    [
        a_mac,
        a_linux_with_a_display,
        no_token,
        a_token_modal_could_not_be_asked_about,
        a_token_no_server_of_a_client_finds,
        a_storage_folder_in_the_shell,
        a_storage_folder_for_the_server_of_cursor,
        a_storage_folder_for_the_server_of_claude_code,
        a_client_configuration_that_cannot_be_read,
    ],
)
def test_every_other_machine_still_downloads_the_pinned_blender(
    only_modal: Machine,
    pinned_archive: PinnedBlender,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    machine_that_uses_a_blender: Callable[[Machine, pytest.MonkeyPatch], None],
) -> None:
    machine_that_uses_a_blender(only_modal, monkeypatch)

    berd_setup()

    captured = capsys.readouterr()
    check = check_of(captured.out)
    installed = executable_of(pinned_archive, blender_executable.install_root())
    assert f"Downloading {pinned_archive.urls[0]}\n" in captured.err
    assert f"Installed Blender 5.2.5: {installed}\n" in captured.out
    assert check["Blender"] == ("ok", f"5.2.5, {installed}")
    assert check["Blender add-on"] == ("ok", f"enabled, in {only_modal.addon}")


def test_pinned_blender_that_is_there_already_is_found_and_gets_its_addon(
    only_modal: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    assert berd_setup() == 0

    output = capsys.readouterr().out
    check = check_of(output)
    assert f"Found Blender 5.2.5: {only_modal.blender}\n" in output
    assert f"Installed {only_modal.addon}\n" in output
    assert check["Blender"] == ("ok", f"5.2.5, {only_modal.blender}")
    assert check["Blender add-on"] == ("ok", f"enabled, in {only_modal.addon}")


def test_blender_named_in_the_environment_is_taken_where_none_would_be_downloaded(
    only_modal: Machine,
    pinned_archive: PinnedBlender,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    theirs = program(tmp_path / "their blender" / "blender", BLENDER)
    monkeypatch.setenv(blender_executable.BLENDER_VARIABLE, str(theirs))

    assert berd_setup() == 0

    captured = capsys.readouterr()
    check = check_of(captured.out)
    assert "Downloading" not in captured.err
    assert check["Blender"] == ("ok", f"5.2.5, {theirs}")
    assert check["Blender add-on"] == ("ok", f"enabled, in {only_modal.addon}")


def test_blender_that_does_not_start_is_passed_over(
    machine: Machine,
    pinned_archive: PinnedBlender,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broken = program(machine.home / "broken" / "blender", "#!/bin/sh\nexit 127\n")
    monkeypatch.setenv(blender_executable.BLENDER_VARIABLE, str(broken))

    assert berd_setup() == 0

    assert capsys.readouterr().out.splitlines()[1] == (
        f"Passed over {broken}: it does not start, and berd renders with 5.2.5"
    )


@pytest.mark.usefixtures("starts_the_server")
def test_machine_berd_pins_no_blender_for_gets_the_rest_and_is_told_what_to_do(
    machine: Machine,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    machine.blender.unlink()
    monkeypatch.setattr(blender_executable, "pinned_blenders", lambda platform: [])
    monkeypatch.setattr(blender_executable, "this_platform", lambda: "linux-aarch64")

    assert berd_setup() == 1

    check = check_of(capsys.readouterr().out)
    assert check["Blender"] == (
        "missing",
        "berd pins no Blender build for linux-aarch64. Install Blender "
        "5.2.5 yourself and set BERD_BLENDER to its executable. "
        "Then: berd setup",
    )
    assert "Blender add-on" not in check
    assert check["Cursor"][0] == "ok"
    assert check["MCP server"][0] == "ok"


def test_blender_that_does_not_take_the_addon_is_named_with_the_command_for_it(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    program(machine.blender, BLENDER_THAT_TAKES_NO_ADDON)

    assert berd_setup() == 1

    check = check_of(capsys.readouterr().out)
    assert check["Blender add-on"] == (
        "missing",
        f"{machine.blender} did not take the add-on. It said:\n"
        "Blender cannot write its preferences. Fix: berd blender addon --blender "
        f"{machine.blender}",
    )
    assert check["Cursor"][0] == "ok"


def test_ffmpeg_of_this_machine_is_named_to_the_server(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    ffmpeg = machine.tool("ffmpeg", "#!/bin/sh\n")

    assert berd_setup() == 0

    assert servers_in(machine.cursor_config)["berd"] == {
        **SERVER,
        "env": {"BERD_FFMPEG": str(ffmpeg)},
    }
    assert check_of(capsys.readouterr().out)["ffmpeg"] == (
        "ok",
        f"{ffmpeg}, for a render on this machine",
    )


def test_blender_with_nothing_to_draw_with_is_named_with_the_libraries_and_fails_nothing(
    machine: Machine,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cannot_draw(machine, monkeypatch)

    assert berd_setup() == 0

    check = check_of(capsys.readouterr().out)
    assert check["Blender"] == ("ok", f"5.2.5, {machine.blender}")
    assert check["EEVEE"] == (
        "skipped",
        f"Blender in the background got nothing to draw with: {NO_EGL}. Only a "
        "render with EEVEE or Workbench on this machine needs it. On Debian and "
        "Ubuntu, as root: apt-get install --yes --no-install-recommends libegl1 "
        "libgl1 libice6 libsm6 libx11-6 libxext6 libxfixes3 libxi6 libxkbcommon0 "
        "libxrender1. Then: berd setup",
    )


def test_drawing_is_tried_as_a_client_that_passes_no_display_on_starts_blender(
    machine: Machine,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    assert os.environ["DISPLAY"] == ":0"

    assert berd_setup() == 0

    passed_on = json.loads(machine.blender.with_name("drew-with").read_text())
    assert check_of(capsys.readouterr().out)["EEVEE"] == ("ok", DRAWS)
    assert "HOME" in passed_on
    assert "DISPLAY" not in passed_on


def test_another_system_than_linux_is_not_asked_whether_blender_draws(
    machine: Machine,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    machine.blender.unlink()
    app = machine.home / "Applications" / "Blender.app"
    in_the_app = program(app / "Contents" / "MacOS" / "Blender", BLENDER)
    monkeypatch.setattr(sys, "platform", "darwin")

    assert berd_setup() == 0

    check = check_of(capsys.readouterr().out)
    assert check["Blender"] == ("ok", f"5.2.5, {in_the_app}")
    assert "EEVEE" not in check
    assert not in_the_app.with_name("drew-with").exists()


def test_machine_without_a_blender_has_no_line_about_drawing(
    machine: Machine,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    machine.blender.unlink()
    monkeypatch.setattr(blender_executable, "pinned_blenders", lambda platform: [])

    assert berd_setup() == 1

    assert "EEVEE" not in check_of(capsys.readouterr().out)


def test_skill_someone_changed_is_kept_and_named_with_the_command_that_replaces_it(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    theirs = machine.home / ".cursor/skills/render-flow/SKILL.md"
    theirs.parent.mkdir(parents=True)
    theirs.write_text("my own render flow")

    assert berd_setup() == 1

    output = capsys.readouterr().out
    assert theirs.read_text() == "my own render flow"
    assert f"Kept {theirs}\n" in output
    assert check_of(output)["Skills"] == (
        "missing",
        "1 kept as found, because berd did not write what is in there now. "
        "Fix: berd skills --force",
    )


def test_server_that_does_not_answer_is_missing_with_what_it_said(
    machine: Machine,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    silent = machine.tool("berd", SERVER_THAT_LEAVES)
    monkeypatch.setattr(setup, "berd_command", lambda: str(silent))

    assert berd_setup() == 1

    assert check_of(capsys.readouterr().out)["MCP server"] == (
        "missing",
        f"{silent} mcp does not answer: berd: no module named mcp\n"
        "The connection closed before the server answered.",
    )


def test_check_starts_the_server_as_a_client_that_passes_no_environment_on(
    machine: Machine,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ffmpeg = machine.tool("ffmpeg", "#!/bin/sh\n")
    seen = machine.tools / "seen"
    wrapper = machine.tool("berd", SERVER_THAT_SAYS_WHAT_IT_GOT.format(seen=seen))
    monkeypatch.setattr(setup, "berd_command", lambda: str(wrapper))
    monkeypatch.setenv("ONLY_IN_THE_SHELL", "1")

    assert berd_setup() == 0

    assert seen.read_text().splitlines() == ["absent", str(ffmpeg), str(machine.home)]
    assert check_of(capsys.readouterr().out)["MCP server"] == (
        "ok",
        f"{wrapper} mcp answers with 10 tools",
    )


def test_berd_setup_as_a_program_registers_the_path_it_was_started_by(
    machine: Machine, tmp_path: Path
) -> None:
    link = tmp_path / "homebrew" / "bin" / "berd"
    link.parent.mkdir(parents=True)
    link.symlink_to(BERD)

    done = subprocess.run(
        ["./berd", "setup"],
        cwd=link.parent,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=SETUP_SECONDS,
    )

    assert done.returncode == 1, done.stderr
    assert done.stderr == ""
    assert check_of(done.stdout)["Modal"][0] == "missing"
    assert servers_in(machine.cursor_config) == {
        "berd": {"command": str(link), "args": ["mcp"]}
    }
    assert check_of(done.stdout)["MCP server"] == (
        "ok",
        f"{link} mcp answers with 10 tools",
    )


class ModalStandIn:
    def __init__(self) -> None:
        self.asked: list[str] = []
        self.fails: set[str] = set()

    def answer(self, name: str, reply: Any) -> Handler:
        async def handle(stream: Stream) -> None:
            await stream.recv_message()
            self.asked.append(name)
            if name in self.fails:
                raise GRPCError(Status.FAILED_PRECONDITION, "The workspace is closed")
            sent = stream.metadata
            token = (sent.get("x-modal-token-id"), sent.get("x-modal-token-secret"))
            if token != (TOKEN_ID, TOKEN_SECRET):
                raise GRPCError(Status.UNAUTHENTICATED, "Token not found")
            await stream.send_message(reply)

        return Handler(handle, Cardinality.UNARY_UNARY, Empty, type(reply))

    def __mapping__(self) -> dict[str, Handler]:
        replies = {
            "ClientHello": api_pb2.ClientHelloResponse(),
            "WorkspaceNameLookup": api_pb2.WorkspaceNameLookupResponse(
                username="studio"
            ),
        }
        return {
            f"{MODAL_SERVICE}{name}": self.answer(name, reply)
            for name, reply in replies.items()
        }


@pytest.fixture
def modal_itself(
    machine: Machine, unused_port: int, monkeypatch: pytest.MonkeyPatch
) -> Iterator[ModalStandIn]:
    """A stand-in for Modal's service on this machine, and the real steps of setup.

    It accepts one token, which is in the environment, and knows the two requests
    that checking and storing a token make.
    """
    stand_in = ModalStandIn()
    serving = threading.Event()
    ends: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = []

    async def serve() -> None:
        server = Server([stand_in])
        await server.start("127.0.0.1", unused_port)
        end = asyncio.Event()
        ends.append((asyncio.get_running_loop(), end))
        serving.set()
        await end.wait()
        server.close()
        await server.wait_closed()

    thread = threading.Thread(target=lambda: asyncio.run(serve()), daemon=True)
    thread.start()
    assert serving.wait(timeout=30)
    monkeypatch.setenv("MODAL_SERVER_URL", f"http://127.0.0.1:{unused_port}")
    monkeypatch.setenv("MODAL_TOKEN_ID", TOKEN_ID)
    monkeypatch.setenv("MODAL_TOKEN_SECRET", TOKEN_SECRET)
    monkeypatch.delenv("MODAL_CONFIG_PATH")
    monkeypatch.delenv("MODAL_PROFILE", raising=False)
    for real in REAL_MODAL_STEPS:
        monkeypatch.setattr(setup, real.__name__, real)
    try:
        yield stand_in
    finally:
        loop, end = ends[0]
        loop.call_soon_threadsafe(end.set)
        thread.join(timeout=30)


def modal_token_program(
    *mode: str, environment: dict[str, str] | None = None
) -> dict[str, Any]:
    done = subprocess.run(
        [sys.executable, "-m", "berd.modal_token", *mode],
        env=environment,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=SETUP_SECONDS,
    )
    assert done.returncode == 0, done.stderr
    assert TOKEN_ID not in done.stdout + done.stderr
    assert TOKEN_SECRET not in done.stdout + done.stderr
    return json.loads(done.stdout.splitlines()[-1])


def as_a_client_that_passes_nothing_on(machine: Machine) -> dict[str, str]:
    return {"HOME": str(machine.home), "PATH": os.environ["PATH"]}


def files_that_name_the_token(machine: Machine) -> list[Path]:
    return [
        path
        for path in sorted(machine.home.rglob("*"))
        if path.is_file()
        and (
            TOKEN_ID.encode() in path.read_bytes()
            or TOKEN_SECRET.encode() in path.read_bytes()
        )
    ]


def test_store_token_has_modal_write_the_token_where_every_client_finds_it(
    machine: Machine,
    modal_itself: ModalStandIn,
    capfd: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    modals_config = machine.home / ".modal.toml"
    started: list[list[str]] = []
    run = subprocess.run

    def run_and_note(command: list[Any], **options: Any) -> Any:
        started.append([str(part) for part in command])
        return run(command, **options)

    monkeypatch.setattr(subprocess, "run", run_and_note)

    assert berd_setup("--store-token") == 0

    shown = capfd.readouterr()
    assert [sys.executable, "-m", "berd.modal_token", "store"] in started
    assert not [
        command
        for command in started
        if TOKEN_ID in " ".join(command) or TOKEN_SECRET in " ".join(command)
    ]
    assert TOKEN_ID not in shown.out + shown.err
    assert TOKEN_SECRET not in shown.out + shown.err
    assert (
        f"Stored the Modal token of the environment in {modals_config}\n" in shown.out
    )
    assert check_of(shown.out)["Modal"] == ("ok", IN_BOTH.format(path=modals_config))
    assert tomllib.loads(modals_config.read_text()) == {
        "studio": {
            "token_id": TOKEN_ID,
            "token_secret": TOKEN_SECRET,
            "server_url": os.environ["MODAL_SERVER_URL"],
            "active": True,
        }
    }
    assert stat.S_IMODE(modals_config.stat().st_mode) == 0o600
    assert files_that_name_the_token(machine) == [modals_config]
    assert backups_of(modals_config) == []
    bare = as_a_client_that_passes_nothing_on(machine)
    assert modal_token_program(environment=bare) == {
        "where": f"Modal's config {modals_config}",
        "from_environment": False,
        "accepted": True,
        "problem": None,
    }


def test_without_store_token_nothing_is_stored_and_the_check_names_the_step(
    machine: Machine, modal_itself: ModalStandIn, capsys: pytest.CaptureFixture[str]
) -> None:
    assert berd_setup() == 0

    assert check_of(capsys.readouterr().out)["Modal"] == ("ok", ONLY_IN_THE_ENVIRONMENT)
    assert not (machine.home / ".modal.toml").exists()
    assert files_that_name_the_token(machine) == []
    assert modal_itself.asked == ["ClientHello"]
    bare = as_a_client_that_passes_nothing_on(machine)
    assert modal_token_program(environment=bare) == {
        "where": None,
        "from_environment": False,
    }


def test_second_store_token_changes_nothing(
    machine: Machine, modal_itself: ModalStandIn, capsys: pytest.CaptureFixture[str]
) -> None:
    modals_config = machine.home / ".modal.toml"
    berd_setup("--store-token")
    before = machine.files()
    capsys.readouterr()
    modal_itself.asked.clear()

    assert berd_setup("--store-token") == 0

    output = capsys.readouterr().out
    assert machine.files() == before
    assert f"Unchanged {modals_config}\n" in output
    assert check_of(output)["Modal"] == ("ok", IN_BOTH.format(path=modals_config))
    assert modal_itself.asked == ["ClientHello"]


def test_modals_config_with_another_token_is_copied_aside_and_keeps_that_token(
    machine: Machine, modal_itself: ModalStandIn, capsys: pytest.CaptureFixture[str]
) -> None:
    modals_config = machine.home / ".modal.toml"
    modals_config.write_text(EARLIER_CONFIG)
    modals_config.chmod(0o640)

    assert berd_setup() == 0
    unasked = check_of(capsys.readouterr().out)["Modal"][1]
    assert modals_config.read_text() == EARLIER_CONFIG
    assert berd_setup("--store-token") == 0

    output = capsys.readouterr().out
    [backup] = backups_of(modals_config)
    profiles = tomllib.loads(modals_config.read_text())
    assert f"Modal's config {modals_config} holds another token" in unasked
    assert output.splitlines()[1:3] == [
        f"Backed up {modals_config} as {backup}",
        f"Stored the Modal token of the environment in {modals_config}",
    ]
    assert backup.read_text() == EARLIER_CONFIG
    assert stat.S_IMODE(backup.stat().st_mode) == 0o640
    assert stat.S_IMODE(modals_config.stat().st_mode) == 0o640
    assert profiles["earlier"] == {
        "token_id": "ak-of-an-earlier-workspace",
        "token_secret": "as-of-an-earlier-workspace",
    }
    assert profiles["studio"]["token_id"] == TOKEN_ID
    assert profiles["studio"]["active"] is True
    assert check_of(output)["Modal"] == ("ok", IN_BOTH.format(path=modals_config))


def test_earlier_token_of_the_same_workspace_is_replaced_and_not_deleted_at_modal(
    machine: Machine, modal_itself: ModalStandIn, capsys: pytest.CaptureFixture[str]
) -> None:
    modals_config = machine.home / ".modal.toml"
    earlier = EARLIER_CONFIG.replace("[earlier]", "[studio]")
    modals_config.write_text(earlier)

    assert berd_setup("--store-token") == 0

    [backup] = backups_of(modals_config)
    assert backup.read_text() == earlier
    assert tomllib.loads(modals_config.read_text()) == {
        "studio": {
            "token_id": TOKEN_ID,
            "token_secret": TOKEN_SECRET,
            "server_url": os.environ["MODAL_SERVER_URL"],
            "active": True,
        }
    }
    assert set(modal_itself.asked) == {"ClientHello", "WorkspaceNameLookup"}
    assert check_of(capsys.readouterr().out)["Modal"][0] == "ok"


def test_token_modal_refuses_is_not_stored(
    machine: Machine,
    modal_itself: ModalStandIn,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MODAL_TOKEN_SECRET", "as-of-nobody")
    modals_config = machine.home / ".modal.toml"
    modals_config.write_text(EARLIER_CONFIG)

    assert berd_setup("--store-token") == 1
    stored = modal_token_program("store")

    assert check_of(capsys.readouterr().out)["Modal"] == (
        "missing",
        "Modal refuses the token from the environment (MODAL_TOKEN_ID and "
        "MODAL_TOKEN_SECRET): Token not found. Set a token Modal accepts in the "
        "variables, or unset them.",
    )
    assert stored == {
        "path": str(machine.home / ".modal.toml"),
        "changed": False,
        "backup": None,
        "problem": "Token not found",
    }
    assert list(machine.home.glob(".modal*")) == [modals_config]
    assert modals_config.read_text() == EARLIER_CONFIG
    assert "WorkspaceNameLookup" not in modal_itself.asked


def test_half_a_token_in_the_environment_is_not_stored(
    machine: Machine, modal_itself: ModalStandIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MODAL_TOKEN_SECRET")

    assert modal_token_program("store") == {
        "path": str(machine.home / ".modal.toml"),
        "changed": False,
        "backup": None,
        "problem": "MODAL_TOKEN_ID and MODAL_TOKEN_SECRET are not both set.",
    }
    assert modal_itself.asked == []
    assert not (machine.home / ".modal.toml").exists()


def test_config_that_cannot_be_written_leaves_nothing_behind(
    machine: Machine, modal_itself: ModalStandIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    no_folder = machine.home / "a-file-and-no-folder"
    no_folder.write_text("what the file held")
    before = sorted(machine.home.iterdir())
    monkeypatch.setenv("MODAL_CONFIG_PATH", str(no_folder / "modal.toml"))

    stored = modal_token_program("store")

    assert stored["changed"] is False
    assert "Not a directory" in stored["problem"]
    assert sorted(machine.home.iterdir()) == before
    assert no_folder.read_text() == "what the file held"


def test_storing_that_modal_ends_half_way_leaves_no_empty_config(
    machine: Machine, modal_itself: ModalStandIn
) -> None:
    modal_itself.fails.add("WorkspaceNameLookup")

    stored = modal_token_program("store")

    assert stored == {
        "path": str(machine.home / ".modal.toml"),
        "changed": False,
        "backup": None,
        "problem": "The workspace is closed",
    }
    assert modal_itself.asked[-1] == "WorkspaceNameLookup"
    assert list(machine.home.glob(".modal*")) == []


def test_config_only_this_shell_knows_of_is_no_place_a_client_finds_the_token_in(
    machine: Machine,
    modal_itself: ModalStandIn,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    elsewhere = machine.home / "elsewhere.toml"
    monkeypatch.setenv("MODAL_CONFIG_PATH", str(elsewhere))

    assert berd_setup("--store-token") == 1

    assert check_of(capsys.readouterr().out)["Modal"] == (
        "missing",
        f"{ACCEPTED} It is stored in {elsewhere}, but a program that does not get "
        "the environment of this shell does not find it there: MODAL_CONFIG_PATH "
        f"is set here. Unset it and run {STORE_STEP} again.",
    )
    assert tomllib.loads(elsewhere.read_text())["studio"]["token_id"] == TOKEN_ID


def test_machine_without_a_token_is_seen_as_such_by_a_new_process() -> None:
    assert setup.token_state() == NO_TOKEN


def test_token_state_that_cannot_be_read_counts_as_no_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(setup, "TOKEN_STATE", [sys.executable, "-c", "print('?')"])

    assert setup.token_state() == Token(
        where=None, problem="berd could not look for a Modal token."
    )


@pytest.mark.parametrize(("exit_status", "signed_in"), [(0, True), (1, False)])
def test_sign_in_is_modals_own_and_shows_in_the_terminal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
    exit_status: int,
    signed_in: bool,
) -> None:
    assert [sys.executable, "-m", "modal", "token", "new"] == setup.SIGN_IN
    stand_in = program(tmp_path / "modal", MODAL_SIGN_IN)
    marker = tmp_path / "config"
    monkeypatch.setattr(setup, "SIGN_IN", [stand_in, marker, str(exit_status)])

    assert setup.sign_in() is signed_in

    assert marker.read_text() == "signed in"
    assert capfd.readouterr().out == (
        "The web browser should have opened for you to authenticate.\n"
    )


class Client:
    answer: BaseException | None = None

    class Method:
        def __init__(self, call: Any) -> None:
            self.aio = call

    def __init__(self) -> None:
        self.hello = Client.Method(self.answers)

    async def answers(self) -> None:
        if Client.answer is not None:
            raise Client.answer

    @staticmethod
    async def made() -> "Client":
        return Client()


Client.from_env = Client.Method(Client.made)


@pytest.fixture
def modal_answers(monkeypatch: pytest.MonkeyPatch) -> type[Client]:
    monkeypatch.setattr(Client, "answer", None)
    monkeypatch.setattr(modal, "Client", Client)
    return Client


def token_in_the_config(monkeypatch: pytest.MonkeyPatch) -> None:
    profile = {"token_id": "ak-in-the-file", "token_secret": "as-in-the-file"}
    monkeypatch.setattr(modal.config, "_user_config", {"studio": profile})
    monkeypatch.setattr(modal.config, "_profile", "studio")


def test_token_of_the_environment_is_named_as_such(
    modal_answers: type[Client], monkeypatch: pytest.MonkeyPatch
) -> None:
    token_in_the_config(monkeypatch)
    monkeypatch.setenv("MODAL_TOKEN_ID", "ak-in-the-environment")
    monkeypatch.setenv("MODAL_TOKEN_SECRET", "as-in-the-environment")

    assert modal_token.state() == {
        "where": "the environment (MODAL_TOKEN_ID and MODAL_TOKEN_SECRET)",
        "from_environment": True,
        "accepted": True,
        "problem": None,
    }


def test_token_of_modals_config_is_named_with_the_file(
    modal_answers: type[Client], monkeypatch: pytest.MonkeyPatch
) -> None:
    token_in_the_config(monkeypatch)

    assert modal_token.state() == {
        "where": f"Modal's config {modal.config.user_config_path}",
        "from_environment": False,
        "accepted": True,
        "problem": None,
    }


def test_token_that_is_half_in_the_environment_is_named_with_both_places(
    modal_answers: type[Client], monkeypatch: pytest.MonkeyPatch
) -> None:
    token_in_the_config(monkeypatch)
    monkeypatch.setenv("MODAL_TOKEN_SECRET", "as-in-the-environment")

    found = modal_token.state()

    assert found["from_environment"] is True
    assert found["where"] == (
        "MODAL_TOKEN_SECRET of the environment and Modal's config "
        f"{modal.config.user_config_path}"
    )


@pytest.mark.parametrize(
    "empty",
    [
        ["MODAL_TOKEN_ID"],
        ["MODAL_TOKEN_SECRET"],
        ["MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET"],
    ],
)
def test_empty_variable_hides_the_token_of_modals_config_and_modal_is_asked_nothing(
    empty: list[str], modal_answers: type[Client], monkeypatch: pytest.MonkeyPatch
) -> None:
    token_in_the_config(monkeypatch)
    for name in empty:
        monkeypatch.setenv(name, "")
    modal_answers.answer = AssertionError("Modal was asked")

    assert modal_token.state() == {"where": None, "from_environment": False}


@pytest.mark.parametrize("terminal", [False, True])
def test_empty_variable_beside_a_whole_token_in_modals_config_is_not_ok_and_hides_it(
    terminal: bool,
    machine: Machine,
    modal_answers: type[Client],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token_in_the_config(monkeypatch)
    monkeypatch.setenv("MODAL_TOKEN_ID", "")
    modal_answers.answer = AssertionError("Modal was asked")
    monkeypatch.setattr(setup, "token_state", lambda: Token(**modal_token.state()))
    machine.modal.terminal = terminal

    assert berd_setup() == 1

    output = capsys.readouterr().out
    assert machine.modal.sign_ins == 0
    assert check_of(output)["Modal"] == (
        "missing",
        ONE_EMPTY.format(name="MODAL_TOKEN_ID", hidden=HIDDEN),
    )
    assert "in-the-file" not in output


def test_machine_without_a_token_asks_modal_nothing(
    modal_answers: type[Client],
) -> None:
    modal_answers.answer = AssertionError("Modal was asked")

    assert modal_token.state() == {"where": None, "from_environment": False}


@pytest.mark.parametrize(
    ("answer", "accepted", "problem"),
    [
        (AuthError("Token not found"), False, "Token not found"),
        (
            AuthError("Token ak-in-the-file with secret as-in-the-file is expired"),
            False,
            "Token <left out> with secret <left out> is expired",
        ),
        (
            modal.exception.ConnectionError("Could not connect to the Modal server."),
            None,
            "Could not connect to the Modal server.",
        ),
        (TimeoutError(), None, "No answer within 20 seconds."),
    ],
)
def test_what_modal_says_about_the_token_is_passed_on_without_the_token(
    modal_answers: type[Client],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    answer: BaseException,
    accepted: bool | None,
    problem: str,
) -> None:
    token_in_the_config(monkeypatch)
    modal_answers.answer = answer

    modal_token.main([])

    printed = capsys.readouterr().out
    assert json.loads(printed)["accepted"] is accepted
    assert json.loads(printed)["problem"] == problem
    assert "in-the-file" not in printed


@pytest.fixture
def real_blender_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    settings = tmp_path / "blender-user"
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("BLENDER_USER_RESOURCES", str(settings))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setattr(setup, "token_state", lambda: IN_THE_ENVIRONMENT)
    return home


@contextlib.contextmanager
def open_blender(command: list[str | Path], port: int, log: Path) -> Iterator[None]:
    with log.open("w") as output:
        process = subprocess.Popen(
            command,
            env={**os.environ, PORT_VARIABLE: str(port)},
            stdout=output,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    try:
        blender = LiveBlender(port=port)
        deadline = time.monotonic() + START_SECONDS
        while True:
            try:
                blender.run("")
                break
            except BlenderUnreachableError:
                if time.monotonic() > deadline:
                    pytest.fail(f"Blender did not answer:\n{log.read_text()}")
                time.sleep(0.1)
        yield
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGTERM)
        process.wait()


def test_after_setup_the_server_cursor_starts_sees_and_changes_the_open_blender(
    real_blender_settings: Path,
    blender: Path,
    blender_with_a_window: list[str | Path],
    unused_port: int,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(blender_executable.BLENDER_VARIABLE, str(blender))
    assert berd_setup() == 0
    server = servers_in(real_blender_settings / ".cursor" / "mcp.json")["berd"]

    async def use_the_tools() -> tuple[Any, Any]:
        parameters = StdioServerParameters(
            command=server["command"],
            args=server["args"],
            env={**server["env"], PORT_VARIABLE: str(unused_port)},
        )
        async with (
            stdio_client(parameters) as (read, write),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            moved = await session.call_tool(
                "run_python",
                {
                    "code": "import bpy\n"
                    "bpy.data.objects['Cube'].location.z = 2.5\n"
                    "result = {'z': bpy.data.objects['Cube'].location.z}"
                },
            )
            seen = await session.call_tool("look", {"mode": "viewport"})
            return moved, seen

    with open_blender(blender_with_a_window, unused_port, tmp_path / "blender.log"):
        moved, seen = asyncio.run(use_the_tools())

    assert server["env"]["BERD_BLENDER"] == str(blender)
    assert json.loads(moved.content[0].text) == {"result": {"z": 2.5}}
    assert isinstance(seen.content[0], ImageContent)
