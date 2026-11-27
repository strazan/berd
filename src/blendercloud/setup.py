import argparse
import asyncio
import json
import os
import shlex
import shutil
import subprocess
import sys
import tarfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from blendercloud import blender_addon, skills
from blendercloud.ai_clients import (
    ClientError,
    Server,
    backed_up,
    claude_code_config,
    claude_code_servers,
    claude_desktop_config,
    register_with_claude_code,
    replace_text,
    servers_in,
    text_of,
    tools_of,
    with_servers,
)
from blendercloud.backends.local import FFMPEG_VARIABLE
from blendercloud.blender_addon import AddonError
from blendercloud.blender_executable import (
    BLENDER_ON_PATH,
    BLENDER_VARIABLE,
    FORMATS,
    REPORTED_VERSION,
    START_SECONDS,
    InstallError,
    check_it_starts,
    install,
    install_root,
    installed_blender,
    pinned_build,
)
from blendercloud.core.blender_lock import pinned_version

COMMAND = "bcloud setup"
PROGRAM = "bcloud"
SERVER = "blendercloud"
SIGN_IN = [sys.executable, "-m", "modal", "token", "new"]
TOKEN_STATE = [sys.executable, "-m", "blendercloud.modal_token"]
TOKEN_SECONDS = 60
MAC_APP = FORMATS[".dmg"].executable
MAC_APP_FOLDERS = (Path("/Applications"), Path("~/Applications"))
FFMPEG_ON_PATH = "ffmpeg"
OK = "ok"
MISSING = "missing"
UNCHECKED = "unchecked"
SKIPPED = "skipped"
IN_A_TERMINAL = f"`{COMMAND}` in a terminal signs in to Modal with the browser"
NOT_EVERY_CLIENT = (
    "An AI client that does not pass its environment on to its MCP servers has "
    f"no token then. Without the variables, {IN_A_TERMINAL} and keeps the token "
    "in Modal's config, where every client finds it."
)


@dataclass(frozen=True)
class Token:
    where: str | None
    from_environment: bool = False
    accepted: bool | None = None
    problem: str | None = None


@dataclass(frozen=True)
class Part:
    name: str
    state: str
    detail: str


def say(line: str) -> None:
    print(line, flush=True)


def ended(text: object) -> str:
    sentence = str(text).rstrip()
    return sentence if sentence.endswith((".", "!", "?")) else f"{sentence}."


def at_a_terminal() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def token_state() -> Token:
    try:
        done = subprocess.run(
            TOKEN_STATE,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=TOKEN_SECONDS,
        )
        return Token(**json.loads(done.stdout.splitlines()[-1]))
    except (OSError, subprocess.TimeoutExpired, ValueError, IndexError, TypeError):
        return Token(where=None, problem="bcloud could not look for a Modal token.")


def sign_in() -> bool:
    try:
        return subprocess.run(SIGN_IN).returncode == 0
    except (OSError, KeyboardInterrupt):
        return False


def modal_part() -> Part:
    token = token_state()
    refused = token.accepted is False and not token.from_environment
    if (token.where is None or refused) and at_a_terminal():
        say("Signing in to Modal in the browser")
        if sign_in():
            token = token_state()
    if token.where is None:
        reason = token.problem or "No Modal token on this machine."
        return Part(
            "Modal",
            MISSING,
            f"{reason} {IN_A_TERMINAL}. An agent sets MODAL_TOKEN_ID and "
            "MODAL_TOKEN_SECRET.",
        )
    say(f"Using the Modal token from {token.where}")
    if token.accepted is False:
        fix = (
            "Set a token Modal accepts in the variables, or unset them."
            if token.from_environment
            else f"{IN_A_TERMINAL}."
        )
        return Part(
            "Modal",
            MISSING,
            f"Modal refuses the token from {token.where}: {ended(token.problem)} {fix}",
        )
    if token.accepted is None:
        return Part(
            "Modal",
            UNCHECKED,
            f"token from {token.where}. Modal did not say whether it accepts it: "
            f"{ended(token.problem)}",
        )
    detail = f"token from {token.where}, accepted by Modal."
    if token.from_environment:
        detail += f" {NOT_EVERY_CLIENT}"
    return Part("Modal", OK, detail)


def version_of(blender: Path) -> str | None:
    try:
        answer = subprocess.run(
            [str(blender), "--version"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=START_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    found = REPORTED_VERSION.search(answer.stdout)
    return found[1] if found else None


def blenders_of_this_machine() -> list[Path]:
    named = os.environ.get(BLENDER_VARIABLE)
    on_path = shutil.which(BLENDER_ON_PATH)
    apps = (
        [folder.expanduser() / MAC_APP for folder in MAC_APP_FOLDERS]
        if sys.platform == "darwin"
        else []
    )
    found = [named, installed_blender(), *apps, on_path]
    return list(dict.fromkeys(Path(blender) for blender in found if blender))


def blender_with_the_pinned_version() -> Path | None:
    wanted = pinned_version()
    for blender in blenders_of_this_machine():
        if not blender.is_file():
            continue
        found = version_of(blender)
        if found == wanted:
            say(f"Found Blender {wanted}: {blender}")
            return blender
        what = f"is Blender {found}" if found else "does not start"
        say(f"Passed over {blender}: it {what}, and bcloud renders with {wanted}")
    return None


def blender_part() -> tuple[Part, Path | None]:
    try:
        blender = blender_with_the_pinned_version()
        if blender is None:
            build = pinned_build()
            say(f"Installing Blender {build.version}")
            blender = install(build, install_root()).blender
            check_it_starts(blender, build.version)
            say(f"Installed Blender {build.version}: {blender}")
    except (InstallError, OSError, tarfile.TarError) as error:
        return Part("Blender", MISSING, f"{ended(error)} Then: {COMMAND}"), None
    return Part("Blender", OK, f"{pinned_version()}, {blender}"), blender


def addon_part(blender: Path) -> Part:
    try:
        installed = blender_addon.install(blender)
    except (AddonError, OSError) as error:
        fix = f"bcloud blender addon --blender {shlex.quote(str(blender))}"
        return Part("Blender add-on", MISSING, f"{ended(error)} Fix: {fix}")
    say(f"{'Installed' if installed.changed else 'Unchanged'} {installed.folder}")
    return Part("Blender add-on", OK, f"enabled, in {installed.folder}")


def bcloud_command() -> str:
    started = Path(sys.argv[0])
    if started.name == PROGRAM and started.is_file():
        return str(started.absolute())
    return str(Path(sys.executable).with_name(PROGRAM))


def variables_for(blender: Path | None) -> dict[str, str | None]:
    own = blender is None or blender == installed_blender()
    ffmpeg = os.environ.get(FFMPEG_VARIABLE) or shutil.which(FFMPEG_ON_PATH)
    return {BLENDER_VARIABLE: None if own else str(blender), FFMPEG_VARIABLE: ffmpeg}


def entry_with(existing: Any, variables: Mapping[str, str | None]) -> Server:
    kept = existing.get("env") if isinstance(existing, dict) else None
    environment = dict(kept) if isinstance(kept, dict) else {}
    for name, value in variables.items():
        if value is None:
            environment.pop(name, None)
        else:
            environment[name] = value
    entry: Server = {"command": bcloud_command(), "args": ["mcp"]}
    return {**entry, "env": environment} if environment else entry


def file_part(client: str, path: Path, variables: Mapping[str, str | None]) -> Part:
    try:
        current = text_of(path)
        existing = servers_in(path, current, COMMAND).get(SERVER)
        servers = {SERVER: entry_with(existing, variables)}
        wanted = with_servers(path, current, servers, COMMAND)
        if wanted == current:
            say(f"Unchanged {path}")
        else:
            if path.exists():
                say(f"Backed up {path} as {backed_up(path)}")
            replace_text(path, wanted)
            say(f"Wrote {path}")
    except (ClientError, OSError) as error:
        return Part(client, MISSING, str(error))
    return Part(client, OK, f"{SERVER} in {path}")


def claude_code_part(home: Path, variables: Mapping[str, str | None]) -> Part:
    if shutil.which("claude") is None:
        say("Skipped Claude Code: no claude on PATH")
        return Part(
            "Claude Code", SKIPPED, f"no claude on PATH. Once it is there: {COMMAND}"
        )
    config = claude_code_config(home)
    existing = claude_code_servers(config).get(SERVER)
    entry = entry_with(existing, variables)
    try:
        if entry == existing:
            say(f"Unchanged {config}")
        else:
            if config.exists():
                say(f"Backed up {config} as {backed_up(config)}")
            register_with_claude_code({SERVER: entry})
            say(f"Registered {SERVER} with Claude Code")
    except (ClientError, OSError) as error:
        return Part("Claude Code", MISSING, f"{ended(error)} Then: {COMMAND}")
    return Part("Claude Code", OK, f"{SERVER} in {config}")


def server_part(variables: Mapping[str, str | None]) -> Part:
    entry = entry_with(None, variables)
    started = shlex.join([entry["command"], *entry["args"]])
    try:
        tools = asyncio.run(tools_of(entry))
    except ClientError as error:
        return Part("MCP server", MISSING, f"{started} does not answer: {ended(error)}")
    return Part("MCP server", OK, f"{started} answers with {len(tools)} tools")


def skills_part(home: Path) -> Part:
    claude_code = skills.has_claude_code(home)
    kept = 0
    try:
        wanted = skills.wanted_files(home, [], claude_code)
        for path, outcome in skills.install(wanted, home / skills.RECORD, False):
            say(f"{outcome} {path}")
            kept += outcome == skills.KEPT
    except OSError as error:
        return Part("Skills", MISSING, f"{ended(error)} Then: bcloud skills")
    if kept:
        return Part(
            "Skills",
            MISSING,
            f"{kept} kept as found, because bcloud did not write what is in there "
            "now. Fix: bcloud skills --force",
        )
    clients = "Cursor and Claude Code" if claude_code else "Cursor"
    return Part(
        "Skills",
        OK,
        f"for {clients}. Claude Desktop takes them as an upload: the zip files "
        f"in {home / skills.ZIP_FOLDER}, under Customize, Skills",
    )


def ffmpeg_part(variables: Mapping[str, str | None]) -> Part:
    ffmpeg = variables[FFMPEG_VARIABLE]
    if ffmpeg is None:
        return Part(
            "ffmpeg",
            SKIPPED,
            "not found. Only a render on this machine needs it. Once it is "
            f"installed: {COMMAND}",
        )
    return Part("ffmpeg", OK, f"{ffmpeg}, for a render on this machine")


def way_to_open(blender: Path) -> str:
    if blender.as_posix().endswith(MAC_APP):
        return shlex.join(["open", str(blender.parents[2])])
    return shlex.quote(str(blender))


def run(options: argparse.Namespace) -> int:
    home = Path.home()
    parts = [modal_part()]
    blender_state, blender = blender_part()
    parts.append(blender_state)
    if blender is not None:
        parts.append(addon_part(blender))
    variables = variables_for(blender)
    parts += [
        server_part(variables),
        file_part("Cursor", home / ".cursor" / "mcp.json", variables),
        file_part(
            "Claude Desktop", claude_desktop_config(home, sys.platform), variables
        ),
        claude_code_part(home, variables),
        skills_part(home),
        ffmpeg_part(variables),
    ]
    width = max(len(part.name) for part in parts)
    say("")
    for part in parts:
        say(f"{part.state:<{len(UNCHECKED)}}  {part.name:<{width}}  {part.detail}")
    if any(part.state == MISSING for part in parts):
        return 1
    say("")
    say(
        f"Open Blender ({way_to_open(blender)}) and start Cursor or Claude again. "
        "The AI client then sees and renders the scene that is open."
    )
    return 0


def add_command(commands: Any) -> None:
    commands.add_parser(
        "setup",
        help="set this machine up: Modal sign-in, AI clients, skills and Blender",
        description=(
            "Set this machine up for bcloud, once. Signs in to Modal with the "
            "browser when the machine has no Modal token, registers bcloud mcp "
            "with Cursor, Claude Desktop and Claude Code, installs the rule and "
            "the skills, finds the pinned Blender or installs it, and puts the "
            "add-on of bcloud into it. Ends with a line per part that says "
            "whether it works. With a Modal token it asks nothing, and a second "
            "run changes nothing."
        ),
    ).set_defaults(run=run)
