import asyncio
import contextlib
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import time
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import modal
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import ImageContent
from modal.exception import AuthError

from blendercloud import blender_addon, blender_executable, modal_token, setup
from blendercloud.ai_clients import backed_up, claude_desktop_config
from blendercloud.blender_executable import executable_of, pinned_build
from blendercloud.cli import main
from blendercloud.core.blender_lock import PinnedBlender
from blendercloud.core.live_blender import (
    PORT_VARIABLE,
    BlenderUnreachableError,
    LiveBlender,
)
from blendercloud.setup import Token

BCLOUD = Path(sys.executable).with_name("bcloud")
SETUP_SECONDS = 120
START_SECONDS = 120
STATES = ("ok", "missing", "unchecked", "skipped")
VERSION = "5.2.5"
SERVER = {"command": str(BCLOUD), "args": ["mcp"]}
IN_THE_ENVIRONMENT = Token(
    where="the environment (MODAL_TOKEN_ID and MODAL_TOKEN_SECRET)",
    from_environment=True,
    accepted=True,
)
IN_THE_CONFIG = Token(where="Modal's config /home/alice/.modal.toml", accepted=True)
NO_TOKEN = Token(where=None)
SIGN_IN_FIX = "`bcloud setup` in a terminal signs in to Modal with the browser"
THEIR_CONFIG = {
    "theme": "dark",
    "mcpServers": {
        "notes": {"command": "/usr/local/bin/notes-mcp", "args": []},
        "blendercloud": {
            "command": "/usr/bin/ssh",
            "args": ["-T", "blender-ws", "/opt/blendercloud/bin/bcloud", "mcp"],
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
settings = Path(os.environ["BLENDER_USER_RESOURCES"])
addon = settings / "extensions" / "user_default" / "blendercloud"
enabled = settings / "enabled"
with (settings.parent / "blenders-started").open("a") as started:
    print(sys.argv[0], file=started)
if arguments == ["--version"]:
    print("Blender VERSION LTS")
elif "--command" in arguments:
    zipfile.ZipFile(arguments[-1]).extractall(addon)
    enabled.touch()
    print('STATUS Installed "blendercloud"')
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
printf '%s\\n' "${{{{ONLY_IN_THE_SHELL:-absent}}}}" "$BLENDERCLOUD_FFMPEG" "$HOME" > '{{seen}}'
exec '{BCLOUD}' "$@"
"""
SERVER_THAT_LEAVES = f"""#!{sys.executable}
import sys

sys.exit("bcloud: no module named mcp")
"""


@dataclass
class Modal:
    token: Token = IN_THE_ENVIRONMENT
    after_sign_in: Token | None = None
    terminal: bool = False
    sign_ins: int = 0

    def token_state(self) -> Token:
        return self.token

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
        self.addon = self.settings / "extensions" / "user_default" / "blendercloud"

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


@pytest.fixture
def machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Machine:
    home = tmp_path / "home"
    tools = tmp_path / "tools"
    settings = tmp_path / "blender-user"
    for folder in (home, tools, settings):
        folder.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", str(tools))
    monkeypatch.setenv("BLENDER_USER_RESOURCES", str(settings))
    for name in (
        "XDG_DATA_HOME",
        "CLAUDE_CONFIG_DIR",
        blender_executable.BLENDER_VARIABLE,
        setup.FFMPEG_VARIABLE,
    ):
        monkeypatch.delenv(name, raising=False)
    faked = Modal()
    monkeypatch.setattr(setup, "token_state", faked.token_state)
    monkeypatch.setattr(setup, "sign_in", faked.sign_in)
    monkeypatch.setattr(setup, "at_a_terminal", faked.at_a_terminal)
    monkeypatch.setattr(setup, "MAC_APP_FOLDERS", (Path("~/Applications"),))
    installed = executable_of(pinned_build(), blender_executable.install_root())
    return Machine(home, tools, settings, faked, program(installed, BLENDER))


def bcloud_setup() -> int:
    return main(["setup"])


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


def backups_of(path: Path) -> list[Path]:
    return sorted(path.parent.glob(f"{path.name}.before-bcloud-*"))


def test_setup_with_a_token_in_the_environment_sets_everything_up_and_asks_nothing(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    assert bcloud_setup() == 0

    output = capsys.readouterr().out
    assert machine.modal.sign_ins == 0
    assert servers_in(machine.cursor_config) == {"blendercloud": SERVER}
    assert servers_in(machine.desktop_config) == {"blendercloud": SERVER}
    assert (machine.home / ".cursor/skills/render-flow/SKILL.md").is_file()
    assert (machine.home / "blendercloud-skills/render-flow.zip").is_file()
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
        "Modal": (
            "ok",
            "token from the environment (MODAL_TOKEN_ID and MODAL_TOKEN_SECRET), "
            "accepted by Modal. An AI client that does not pass its environment on "
            "to its MCP servers has no token then. Without the variables, "
            f"{SIGN_IN_FIX} and keeps the token in Modal's config, where every "
            "client finds it.",
        ),
        "Blender": ("ok", f"5.2.5, {machine.blender}"),
        "Blender add-on": ("ok", f"enabled, in {machine.addon}"),
        "MCP server": ("ok", f"{BCLOUD} mcp answers with 8 tools"),
        "Cursor": ("ok", f"blendercloud in {machine.cursor_config}"),
        "Claude Desktop": ("ok", f"blendercloud in {machine.desktop_config}"),
        "Claude Code": ("skipped", "no claude on PATH. Once it is there: bcloud setup"),
        "Skills": (
            "ok",
            "for Cursor. Claude Desktop takes them as an upload: the zip files in "
            f"{machine.home / 'blendercloud-skills'}, under Customize, Skills",
        ),
        "ffmpeg": (
            "skipped",
            "not found. Only a render on this machine needs it. Once it is "
            "installed: bcloud setup",
        ),
    }
    assert output.endswith(
        f"\n\nOpen Blender ({setup.way_to_open(machine.blender)}) and start Cursor "
        "or Claude again. "
        "The AI client then sees and renders the scene that is open.\n"
    )


def test_second_run_changes_no_file_and_makes_no_backup(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    machine.install_claude()
    machine.tool("ffmpeg", "#!/bin/sh\n")
    bcloud_setup()
    before = machine.files()
    calls = (machine.tools / "claude-calls").read_text()
    capsys.readouterr()

    assert bcloud_setup() == 0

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

    assert bcloud_setup() == 0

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


def test_without_a_terminal_nobody_is_asked_to_sign_in_and_the_rest_is_set_up(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    machine.modal.token = NO_TOKEN

    assert bcloud_setup() == 1

    output = capsys.readouterr().out
    assert machine.modal.sign_ins == 0
    assert check_of(output)["Modal"] == (
        "missing",
        f"No Modal token on this machine. {SIGN_IN_FIX}. An agent sets "
        "MODAL_TOKEN_ID and MODAL_TOKEN_SECRET.",
    )
    assert servers_in(machine.cursor_config) == {"blendercloud": SERVER}
    assert {state for state, _ in check_of(output).values()} == {
        "missing",
        "ok",
        "skipped",
    }
    assert "Open Blender" not in output


def test_sign_in_that_does_not_finish_leaves_modal_missing(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    machine.modal.token = NO_TOKEN
    machine.modal.terminal = True

    assert bcloud_setup() == 1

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

    assert bcloud_setup() == 0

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

    assert bcloud_setup() == 1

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

    assert bcloud_setup() == 0

    assert machine.modal.sign_ins == 0
    assert check_of(capsys.readouterr().out)["Modal"] == (
        "unchecked",
        "token from Modal's config /home/alice/.modal.toml. Modal did not say "
        "whether it accepts it: No answer within 20 seconds.",
    )


def test_other_servers_and_settings_of_a_client_stay_and_the_file_is_backed_up(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    before = json.dumps(THEIR_CONFIG, indent=4)
    machine.cursor_config.parent.mkdir()
    machine.cursor_config.write_text(before)
    machine.cursor_config.chmod(0o640)

    assert bcloud_setup() == 0

    after = json.loads(machine.cursor_config.read_text())
    assert after == {
        "theme": "dark",
        "mcpServers": {**THEIR_CONFIG["mcpServers"], "blendercloud": SERVER},
    }
    [backup] = backups_of(machine.cursor_config)
    assert backup.read_text() == before
    assert stat.S_IMODE(backup.stat().st_mode) == 0o640
    assert stat.S_IMODE(machine.cursor_config.stat().st_mode) == 0o640
    assert f"Backed up {machine.cursor_config} as {backup}\n" in capsys.readouterr().out
    assert backups_of(machine.desktop_config) == []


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
        "BLENDERCLOUD_STORAGE": "/Volumes/renders",
        "BLENDERCLOUD_BLENDER": "/Applications/Blender 4.5.app/Contents/MacOS/Blender",
        "BLENDERCLOUD_FFMPEG": "/old/ffmpeg",
    }
    machine.cursor_config.parent.mkdir()
    machine.cursor_config.write_text(
        json.dumps({"mcpServers": {"blendercloud": {**SERVER, "env": theirs}}})
    )

    assert bcloud_setup() == 0

    assert servers_in(machine.cursor_config)["blendercloud"] == {
        **SERVER,
        "env": {
            "BLENDERCLOUD_STORAGE": "/Volumes/renders",
            "BLENDERCLOUD_FFMPEG": str(ffmpeg),
        },
    }
    assert servers_in(machine.desktop_config)["blendercloud"] == {
        **SERVER,
        "env": {"BLENDERCLOUD_FFMPEG": str(ffmpeg)},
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

    assert bcloud_setup() == 1

    state, detail = check_of(capsys.readouterr().out)["Cursor"]
    assert state == "missing"
    assert detail.startswith(f"{machine.cursor_config} {reason}")
    assert detail.endswith("Repair or remove it, then run bcloud setup again.")
    assert machine.cursor_config.read_text() == broken
    assert backups_of(machine.cursor_config) == []
    assert servers_in(machine.desktop_config) == {"blendercloud": SERVER}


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

    assert bcloud_setup() == 0
    first = capsys.readouterr().out
    assert bcloud_setup() == 0
    second = capsys.readouterr().out

    assert [json.loads(line) for line in calls.read_text().splitlines()] == [
        ["mcp", "remove", "--scope", "user", "blendercloud"],
        ["mcp", "add-json", "--scope", "user", "blendercloud", json.dumps(SERVER)],
    ]
    [backup] = backups_of(config)
    assert backup.read_text() == '{"userID": "alice"}'
    assert f"Backed up {config} as {backup}\n" in first
    assert "Registered blendercloud with Claude Code\n" in first
    assert f"Unchanged {config}\n" in second
    assert check_of(second)["Claude Code"] == ("ok", f"blendercloud in {config}")
    assert check_of(second)["Skills"][1].startswith("for Cursor and Claude Code.")
    assert (machine.home / ".claude/skills/render-flow/SKILL.md").is_file()


def test_claude_code_that_refuses_the_server_is_missing_and_the_rest_goes_on(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    machine.install_claude(refuses=True)

    assert bcloud_setup() == 1

    assert check_of(capsys.readouterr().out)["Claude Code"] == (
        "missing",
        f"{machine.tools / 'claude'} could not add blendercloud: "
        "Invalid configuration. Then: bcloud setup",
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

    assert bcloud_setup() == 0

    output = capsys.readouterr().out
    assert f"Found Blender 5.2.5: {theirs}\n" in output
    assert set(machine.blenders_started()) == {str(theirs)}
    assert servers_in(machine.cursor_config)["blendercloud"] == {
        **SERVER,
        "env": {"BLENDERCLOUD_BLENDER": str(theirs)},
    }
    assert output.endswith(
        f"Open Blender ('{theirs}') and start Cursor or Claude again. "
        "The AI client then sees and renders the scene that is open.\n"
    )


def test_blender_app_of_a_mac_is_found_and_opened_as_an_app(
    machine: Machine,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    machine.blender.unlink()
    app = machine.home / "Applications" / "Blender.app"
    in_the_app = program(app / "Contents" / "MacOS" / "Blender", BLENDER)
    monkeypatch.setattr(sys, "platform", "darwin")

    assert bcloud_setup() == 0

    output = capsys.readouterr().out
    desktop_config = (
        machine.home / "Library/Application Support/Claude/claude_desktop_config.json"
    )
    assert f"Found Blender 5.2.5: {in_the_app}\n" in output
    assert servers_in(desktop_config)["blendercloud"]["env"] == {
        "BLENDERCLOUD_BLENDER": str(in_the_app)
    }
    assert f"\nOpen Blender (open {app}) and start Cursor or Claude again." in output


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
        urls=(archive.as_uri(),),
    )
    monkeypatch.setattr(blender_executable, "pinned_blenders", lambda platform: [build])
    return build


def test_machine_with_another_blender_gets_the_pinned_one_beside_it(
    machine: Machine, pinned_archive: PinnedBlender, capsys: pytest.CaptureFixture[str]
) -> None:
    newer = machine.tool("blender", BLENDER.replace("VERSION", "5.3.0"))
    broken = machine.home / "broken" / "blender"

    assert bcloud_setup() == 0

    captured = capsys.readouterr()
    installed = executable_of(pinned_archive, blender_executable.install_root())
    assert captured.out.splitlines()[1:5] == [
        f"Passed over {newer}: it is Blender 5.3.0, and bcloud renders with 5.2.5",
        "Installing Blender 5.2.5",
        f"Installed Blender 5.2.5: {installed}",
        f"Installed {machine.addon}",
    ]
    assert f"Downloading {pinned_archive.urls[0]}\n" in captured.err
    assert check_of(captured.out)["Blender"] == ("ok", f"5.2.5, {installed}")
    assert servers_in(machine.cursor_config) == {"blendercloud": SERVER}
    assert str(newer) in machine.blenders_started()
    assert not broken.exists()


def test_blender_that_does_not_start_is_passed_over(
    machine: Machine,
    pinned_archive: PinnedBlender,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broken = program(machine.home / "broken" / "blender", "#!/bin/sh\nexit 127\n")
    monkeypatch.setenv(blender_executable.BLENDER_VARIABLE, str(broken))

    assert bcloud_setup() == 0

    assert capsys.readouterr().out.splitlines()[1] == (
        f"Passed over {broken}: it does not start, and bcloud renders with 5.2.5"
    )


def test_machine_bcloud_pins_no_blender_for_gets_the_rest_and_is_told_what_to_do(
    machine: Machine,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    machine.blender.unlink()
    monkeypatch.setattr(blender_executable, "pinned_blenders", lambda platform: [])
    monkeypatch.setattr(blender_executable, "this_platform", lambda: "linux-aarch64")

    assert bcloud_setup() == 1

    check = check_of(capsys.readouterr().out)
    assert check["Blender"] == (
        "missing",
        "blendercloud pins no Blender build for linux-aarch64. Install Blender "
        "5.2.5 yourself and set BLENDERCLOUD_BLENDER to its executable. "
        "Then: bcloud setup",
    )
    assert "Blender add-on" not in check
    assert check["Cursor"][0] == "ok"
    assert check["MCP server"][0] == "ok"


def test_blender_that_does_not_take_the_addon_is_named_with_the_command_for_it(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    program(machine.blender, BLENDER_THAT_TAKES_NO_ADDON)

    assert bcloud_setup() == 1

    check = check_of(capsys.readouterr().out)
    assert check["Blender add-on"] == (
        "missing",
        f"{machine.blender} did not take the add-on. It said:\n"
        "Blender cannot write its preferences. Fix: bcloud blender addon --blender "
        f"{machine.blender}",
    )
    assert check["Cursor"][0] == "ok"


def test_ffmpeg_of_this_machine_is_named_to_the_server(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    ffmpeg = machine.tool("ffmpeg", "#!/bin/sh\n")

    assert bcloud_setup() == 0

    assert servers_in(machine.cursor_config)["blendercloud"] == {
        **SERVER,
        "env": {"BLENDERCLOUD_FFMPEG": str(ffmpeg)},
    }
    assert check_of(capsys.readouterr().out)["ffmpeg"] == (
        "ok",
        f"{ffmpeg}, for a render on this machine",
    )


def test_skill_someone_changed_is_kept_and_named_with_the_command_that_replaces_it(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    theirs = machine.home / ".cursor/skills/render-flow/SKILL.md"
    theirs.parent.mkdir(parents=True)
    theirs.write_text("my own render flow")

    assert bcloud_setup() == 1

    output = capsys.readouterr().out
    assert theirs.read_text() == "my own render flow"
    assert f"Kept {theirs}\n" in output
    assert check_of(output)["Skills"] == (
        "missing",
        "1 kept as found, because bcloud did not write what is in there now. "
        "Fix: bcloud skills --force",
    )


def test_server_that_does_not_answer_is_missing_with_what_it_said(
    machine: Machine,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    silent = machine.tool("bcloud", SERVER_THAT_LEAVES)
    monkeypatch.setattr(setup, "bcloud_command", lambda: str(silent))

    assert bcloud_setup() == 1

    assert check_of(capsys.readouterr().out)["MCP server"] == (
        "missing",
        f"{silent} mcp does not answer: bcloud: no module named mcp\n"
        "The connection closed before the server answered.",
    )


def test_check_starts_the_server_as_a_client_that_passes_no_environment_on(
    machine: Machine,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ffmpeg = machine.tool("ffmpeg", "#!/bin/sh\n")
    seen = machine.tools / "seen"
    wrapper = machine.tool("bcloud", SERVER_THAT_SAYS_WHAT_IT_GOT.format(seen=seen))
    monkeypatch.setattr(setup, "bcloud_command", lambda: str(wrapper))
    monkeypatch.setenv("ONLY_IN_THE_SHELL", "1")

    assert bcloud_setup() == 0

    assert seen.read_text().splitlines() == ["absent", str(ffmpeg), str(machine.home)]
    assert check_of(capsys.readouterr().out)["MCP server"] == (
        "ok",
        f"{wrapper} mcp answers with 8 tools",
    )


def test_bcloud_setup_as_a_program_registers_the_path_it_was_started_by(
    machine: Machine, tmp_path: Path
) -> None:
    link = tmp_path / "homebrew" / "bin" / "bcloud"
    link.parent.mkdir(parents=True)
    link.symlink_to(BCLOUD)

    done = subprocess.run(
        ["./bcloud", "setup"],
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
        "blendercloud": {"command": str(link), "args": ["mcp"]}
    }
    assert check_of(done.stdout)["MCP server"] == (
        "ok",
        f"{link} mcp answers with 8 tools",
    )


def test_machine_without_a_token_is_seen_as_such_by_a_new_process() -> None:
    assert setup.token_state() == NO_TOKEN


def test_token_state_that_cannot_be_read_counts_as_no_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(setup, "TOKEN_STATE", [sys.executable, "-c", "print('?')"])

    assert setup.token_state() == Token(
        where=None, problem="bcloud could not look for a Modal token."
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

    modal_token.main()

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
    assert bcloud_setup() == 0
    server = servers_in(real_blender_settings / ".cursor" / "mcp.json")["blendercloud"]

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

    assert server["env"]["BLENDERCLOUD_BLENDER"] == str(blender)
    assert json.loads(moved.content[0].text) == {"result": {"z": 2.5}}
    assert isinstance(seen.content[0], ImageContent)
