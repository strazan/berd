import argparse
import asyncio
import json
import os
import shlex
import shutil
import subprocess
import sys
import tarfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from mcp.client.stdio import get_default_environment

from berd import blender_addon, skills
from berd.ai_clients import (
    ClientError,
    Server,
    app_folders,
    backed_up,
    claude_code_config,
    claude_code_servers,
    claude_desktop_config,
    has_claude_desktop,
    has_cursor,
    register_with_claude_code,
    replace_text,
    servers_in,
    text_of,
    tools_of,
    with_servers,
)
from berd.backends.local import FFMPEG_VARIABLE
from berd.blender_addon import AddonError
from berd.blender_executable import (
    BLENDER_ON_PATH,
    BLENDER_VARIABLE,
    FORMATS,
    LIBRARIES_STEP,
    MEGABYTE,
    REPORTED_VERSION,
    START_SECONDS,
    InstallError,
    check_it_starts,
    install,
    install_root,
    installed_blender,
    is_asked_whether_it_draws,
    pinned_build,
    why_it_cannot_draw,
)
from berd.core.blender_lock import pinned_version
from berd.core.modal_sign_in import variables_in_the_way
from berd.core.storage_setting import MODAL_VOLUME, STORAGE_VARIABLE
from berd.modal_token import KEPT, NOT_KEPT, SAME, STORE, VARIABLES

COMMAND = "berd setup"
PROGRAM = "berd"
SERVER = "berd"
SIGN_IN = [sys.executable, "-m", "modal", "token", "new"]
TOKEN_STATE = [sys.executable, "-m", "berd.modal_token"]
TOKEN_SECONDS = 60
STORE_OPTION = "--store-token"
STORE_STEP = f"`{COMMAND} {STORE_OPTION}`"
ONLY_IN_THE_SHELL = ("MODAL_CONFIG_PATH", "MODAL_PROFILE")
NO_ANSWER = (OSError, subprocess.TimeoutExpired, ValueError, IndexError, TypeError)
MAC_APP = FORMATS[".dmg"].executable
FFMPEG_ON_PATH = "ffmpeg"
DRAWING = "EEVEE"
OK = "ok"
MISSING = "missing"
UNCHECKED = "unchecked"
SKIPPED = "skipped"
IN_A_TERMINAL = f"`{COMMAND}` in a terminal signs in to Modal with the browser"
NOT_PASSED_ON = "an AI client that does not pass its environment on to its MCP servers"
ONLY_IN_THE_ENVIRONMENT = (
    f"It is only in the environment: {NOT_PASSED_ON} has no token then. "
    f"{STORE_STEP} stores it in Modal's config, where every client finds it."
)
DISPLAY_VARIABLES = ("DISPLAY", "WAYLAND_DISPLAY")
NO_DISPLAY = (
    "This machine has no display, so nobody can open Blender on it. {start} "
    "{clients} again. The AI client then gets a Blender on Modal with the tool "
    "start_workstation, which costs money while it runs; the render-flow skill says "
    "when and how. In a shell, `berd up` starts the same Blender, and `berd "
    "look` and `berd python` see and change its scene: they find the "
    "workstation of this machine by themselves."
)
SHELL_STEPS = (
    "up",
    "look",
    "python",
    "snapshot",
    "down",
    "submit",
    "status",
    "preview",
    "video",
)
NO_DISPLAY_AND_NO_CLIENT = (
    "This machine has no display, so nobody can open Blender on it, and no AI "
    "client was found on it. {in_a_shell} the commands of berd take a scene to "
    "a video on Modal, in this order: {steps}. `berd up` starts a Blender on "
    "Modal, which costs money while it runs; `berd down` stops it. The guide of "
    "berd, GUIDE.md in its source archive, has each step with what it takes, as "
    'step 5 of "An agent with only a Modal token". An AI client that is installed '
    "later does the same with the tool start_workstation; the render-flow skill "
    "says when and how."
)
SCENE_FILE = (
    "A scene file that is rendered as it is needs no Blender on Modal: `berd "
    "snapshot --scene FILE` saves its snapshot with a Blender of this machine, and "
    "`berd submit` with the snapshot id starts its job. The tool save_snapshot "
    "takes the file as scene."
)
JOB_RENDERS_HERE = "Without a Modal token the job renders on this machine."
NO_BLENDER_YET = "This machine has no Blender yet:"
INSTALL_STEP = "berd blender install, a download of {megabytes} MB"
BRINGS_BLENDER = (
    "`berd blender install` brings Blender {version}, a download of {megabytes} "
    "MB, and asks nothing."
)
ITS_LINE_SAYS = "the line Blender above says what to do."
IN_A_SHELL = "In a shell,"
IN_A_SHELL_WITH_A_TOKEN = "Once Modal has a token, in a shell,"
OPEN_BLENDER = (
    "Open Blender ({way}) and start {clients} again. The AI client then {does}"
)
OPEN_BLENDER_AND_NO_CLIENT = (
    "Open Blender ({way}). No AI client was found on this machine: one that is "
    "installed later then {does} In a shell, `berd look`, `berd python`, "
    "`berd snapshot` and `berd submit` do the same."
)
RENDERS = "sees and renders the scene that is open."
WAITS_FOR_MODAL = "for Modal to be set up"
RENDERS_HERE = (
    "sees the scene that is open and renders it on this machine. A render on "
    f"Modal waits {WAITS_FOR_MODAL}."
)
RENDERS_CYCLES_HERE = (
    "sees the scene that is open and renders it on this machine when its render "
    "engine is Cycles. A scene that renders with EEVEE or Workbench waits for "
    f"what the line {DRAWING} names, and a render on Modal {WAITS_FOR_MODAL}."
)
RENDERS_NO_VIDEO = (
    "sees the scene that is open, as its viewport and as a quick preview render. "
    f"It renders no video yet: on Modal that waits {WAITS_FOR_MODAL}, and on "
    "this machine for ffmpeg."
)
START = "Start"
START_WITH_A_TOKEN = "Once Modal has a token, start"
ONLY_MODAL = "this machine has no display and renders on Modal"
NOT_FOUND = (
    "No {client} was found on this machine: the entry is for one that is "
    "installed later."
)


@dataclass(frozen=True)
class Token:
    where: str | None
    from_environment: bool = False
    accepted: bool | None = None
    problem: str | None = None


@dataclass(frozen=True)
class Kept:
    in_config: str = NOT_KEPT
    path: str | None = None


@dataclass(frozen=True)
class Stored:
    path: str | None = None
    changed: bool = False
    backup: str | None = None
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


def answer_of(
    command: Sequence[str], environment: Mapping[str, str] | None = None
) -> dict[str, Any]:
    done = subprocess.run(
        command,
        env=environment,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=TOKEN_SECONDS,
    )
    return json.loads(done.stdout.splitlines()[-1])


def token_state() -> Token:
    try:
        return Token(**answer_of(TOKEN_STATE))
    except NO_ANSWER:
        return Token(where=None, problem="berd could not look for a Modal token.")


def kept_for_clients() -> Kept:
    token = {name: os.environ[name] for name in VARIABLES if name in os.environ}
    as_a_client_starts_it = get_default_environment() | token
    try:
        return Kept(**answer_of([*TOKEN_STATE, KEPT], as_a_client_starts_it))
    except NO_ANSWER:
        return Kept()


def store_token() -> Stored:
    try:
        return Stored(**answer_of([*TOKEN_STATE, STORE]))
    except NO_ANSWER:
        return Stored(problem="berd could not store the Modal token.")


def sign_in(shown_on: TextIO | None = None) -> bool:
    try:
        return subprocess.run(SIGN_IN, stdout=shown_on).returncode == 0
    except (OSError, KeyboardInterrupt):
        return False


def not_found_by_clients(stored: Stored) -> str:
    names = [name for name in ONLY_IN_THE_SHELL if name in os.environ]
    found = (
        f"It is stored in {stored.path}, but a program that does not get the "
        "environment of this shell does not find it there"
    )
    if not names:
        return f"{found}."
    here = " and ".join(names)
    return (
        f"{found}: {here} {'is' if len(names) == 1 else 'are'} set here. "
        f"Unset {'it' if len(names) == 1 else 'them'} and run {STORE_STEP} again."
    )


def token_of_the_environment(detail: str, store: bool) -> Part:
    stored = None
    if store:
        stored = store_token()
        if stored.problem:
            return Part(
                "Modal",
                MISSING,
                f"{detail} It was not stored in Modal's config: "
                f"{ended(stored.problem)} Then: {COMMAND} {STORE_OPTION}",
            )
        if stored.backup:
            say(f"Backed up {stored.path} as {stored.backup}")
        if stored.changed:
            say(f"Stored the Modal token of the environment in {stored.path}")
        else:
            say(f"Unchanged {stored.path}")
    kept = kept_for_clients()
    if kept.in_config == SAME:
        return Part(
            "Modal",
            OK,
            f"{detail} Modal's config {kept.path} holds it too, so the MCP "
            "servers of every AI client find it.",
        )
    if stored is not None:
        return Part("Modal", MISSING, f"{detail} {not_found_by_clients(stored)}")
    if kept.in_config == NOT_KEPT:
        return Part("Modal", OK, f"{detail} {ONLY_IN_THE_ENVIRONMENT}")
    return Part(
        "Modal",
        OK,
        f"{detail} Modal's config {kept.path} holds another token, and "
        f"{NOT_PASSED_ON} gives them that one. {STORE_STEP} stores the token of "
        "the environment there.",
    )


def modal_part(store: bool) -> Part:
    token = token_state()
    in_the_way = variables_in_the_way()
    if token.where is None and in_the_way:
        return Part("Modal", MISSING, in_the_way)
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
            f"MODAL_TOKEN_SECRET and runs {STORE_STEP}.",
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
        unknown = (
            f"token from {token.where}. Modal did not say whether it accepts it: "
            f"{ended(token.problem)}"
        )
        if store and token.from_environment:
            return Part(
                "Modal",
                MISSING,
                f"{unknown} So it was not stored in Modal's config. Then: "
                f"{COMMAND} {STORE_OPTION}",
            )
        return Part("Modal", UNCHECKED, unknown)
    detail = f"token from {token.where}, accepted by Modal."
    if token.from_environment:
        return token_of_the_environment(detail, store)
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
    apps = [folder / MAC_APP for folder in app_folders(sys.platform)]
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
        say(f"Passed over {blender}: it {what}, and berd renders with {wanted}")
    return None


def client_files(home: Path) -> dict[str, Path]:
    return {
        "Cursor": home / ".cursor" / "mcp.json",
        "Claude Desktop": claude_desktop_config(home, sys.platform),
    }


def storage_of(entry: Any) -> str | None:
    environment = entry.get("env") if isinstance(entry, dict) else None
    return environment.get(STORAGE_VARIABLE) if isinstance(environment, dict) else None


def keeps_files_in_a_folder(home: Path) -> bool:
    try:
        entries = [
            servers_in(path, text_of(path), COMMAND).get(SERVER)
            for path in client_files(home).values()
        ]
    except (ClientError, OSError):
        return True
    entries.append(claude_code_servers(claude_code_config(home)).get(SERVER))
    settings = [os.environ.get(STORAGE_VARIABLE), *map(storage_of, entries)]
    return any(
        setting and not str(setting).startswith(MODAL_VOLUME) for setting in settings
    )


def uses_no_blender(modal: Part, home: Path) -> bool:
    return (
        not has_a_display()
        and modal.state == OK
        and not keeps_files_in_a_folder(home)
        and kept_for_clients().in_config != NOT_KEPT
    )


def blender_to_install(told: str) -> str:
    try:
        build = pinned_build()
    except InstallError as error:
        return str(error)
    return told.format(version=build.version, megabytes=build.size // MEGABYTE)


def blender_part(modal: Part, home: Path) -> tuple[Part, Path | None]:
    try:
        blender = blender_with_the_pinned_version()
        if blender is None and uses_no_blender(modal, home):
            say(f"Skipped Blender: {ONLY_MODAL}")
            return (
                Part(
                    "Blender",
                    SKIPPED,
                    f"not installed: {ONLY_MODAL}. For a snapshot of a scene file "
                    f"or a render on this machine: {blender_to_install(INSTALL_STEP)}",
                ),
                None,
            )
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
        fix = f"berd blender addon --blender {shlex.quote(str(blender))}"
        return Part("Blender add-on", MISSING, f"{ended(error)} Fix: {fix}")
    say(f"{'Installed' if installed.changed else 'Unchanged'} {installed.folder}")
    return Part("Blender add-on", OK, f"enabled, in {installed.folder}")


def berd_command() -> str:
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
    entry: Server = {"command": berd_command(), "args": ["mcp"]}
    return {**entry, "env": environment} if environment else entry


def file_part(
    client: str, path: Path, variables: Mapping[str, str | None], found: bool
) -> Part:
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
    entry = f"{SERVER} in {path}"
    if found:
        return Part(client, OK, entry)
    return Part(client, OK, f"{entry}. {NOT_FOUND.format(client=client)}")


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


def skills_part(home: Path, claude_desktop: bool) -> Part:
    claude_code = skills.has_claude_code(home)
    kept = 0
    try:
        wanted = skills.wanted_files(home, [], claude_code)
        for path, outcome in skills.install(wanted, home / skills.RECORD, False):
            say(f"{outcome} {path}")
            kept += outcome == skills.KEPT
    except OSError as error:
        return Part("Skills", MISSING, f"{ended(error)} Then: berd skills")
    if kept:
        return Part(
            "Skills",
            MISSING,
            f"{kept} kept as found, because berd did not write what is in there "
            "now. Fix: berd skills --force",
        )
    clients = "Cursor and Claude Code" if claude_code else "Cursor"
    folder = home / skills.ZIP_FOLDER
    if claude_desktop:
        return Part(
            "Skills",
            OK,
            f"for {clients}. Claude Desktop takes them as an upload: the zip files "
            f"in {folder}, under Customize, Skills",
        )
    return Part(
        "Skills",
        OK,
        f"for {clients}. {skills.NO_CLAUDE_DESKTOP.format(folder=folder)}",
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


def drawing_part(blender: Path) -> Part:
    said = why_it_cannot_draw(blender, get_default_environment())
    if said is None:
        return Part(
            DRAWING,
            OK,
            "Blender draws in the background, for a render with EEVEE or Workbench "
            "on this machine",
        )
    return Part(
        DRAWING,
        SKIPPED,
        f"Blender in the background got nothing to draw with: {ended(said)} Only a "
        "render with EEVEE or Workbench on this machine needs it. "
        f"{LIBRARIES_STEP}. Then: {COMMAND}",
    )


def way_to_open(blender: Path) -> str:
    if blender.as_posix().endswith(MAC_APP):
        return shlex.join(["open", str(blender.parents[2])])
    return shlex.quote(str(blender))


def has_a_display() -> bool:
    return sys.platform != "linux" or any(
        os.environ.get(name) for name in DISPLAY_VARIABLES
    )


def not_set_up(names: Sequence[str]) -> str:
    lines = "Its line above says" if len(names) == 1 else "Their lines above say"
    return f"Not set up yet: {', '.join(names)}. {lines} what to do."


def what_the_client_does(states: Mapping[str, str]) -> str:
    if states["Modal"] != MISSING:
        return RENDERS
    if states["ffmpeg"] != OK:
        return RENDERS_NO_VIDEO
    return RENDERS_CYCLES_HERE if states.get(DRAWING) == SKIPPED else RENDERS_HERE


def clients_found(
    cursor: bool, claude_desktop: bool, parts: Sequence[Part]
) -> list[str]:
    states = {part.name: part.state for part in parts}
    found = {
        "Cursor": cursor,
        "Claude Desktop": claude_desktop,
        "Claude Code": states["Claude Code"] != SKIPPED,
    }
    return [name for name, there in found.items() if there]


def listed(names: Sequence[str]) -> str:
    return " and ".join(filter(None, [", ".join(names[:-1]), names[-1]]))


def without_a_display(modal_is_missing: bool, clients: Sequence[str]) -> str:
    if clients:
        return NO_DISPLAY.format(
            start=START_WITH_A_TOKEN if modal_is_missing else START,
            clients=listed(clients),
        )
    return NO_DISPLAY_AND_NO_CLIENT.format(
        in_a_shell=IN_A_SHELL_WITH_A_TOKEN if modal_is_missing else IN_A_SHELL,
        steps=listed([f"`{PROGRAM} {step}`" for step in SHELL_STEPS]),
    )


def what_brings_a_blender(state: str) -> str:
    brings = blender_to_install(BRINGS_BLENDER) if state == SKIPPED else ITS_LINE_SAYS
    return f"{NO_BLENDER_YET} {brings}"


def from_a_scene_file(blender: Path | None, states: Mapping[str, str]) -> str:
    told = [
        SCENE_FILE,
        JOB_RENDERS_HERE if states["Modal"] == MISSING else None,
        what_brings_a_blender(states["Blender"]) if blender is None else None,
    ]
    return " ".join(filter(None, told))


def next_steps(
    blender: Path | None, parts: Sequence[Part], clients: Sequence[str]
) -> list[str]:
    states = {part.name: part.state for part in parts}
    if not has_a_display():
        return [
            without_a_display(states["Modal"] == MISSING, clients),
            from_a_scene_file(blender, states),
        ]
    if blender is None:
        return []
    way, does = way_to_open(blender), what_the_client_does(states)
    if clients:
        return [OPEN_BLENDER.format(way=way, clients=listed(clients), does=does)]
    return [OPEN_BLENDER_AND_NO_CLIENT.format(way=way, does=does)]


def run(options: argparse.Namespace) -> int:
    home = Path.home()
    cursor = has_cursor(home, sys.platform)
    claude_desktop = has_claude_desktop(home, sys.platform)
    files = client_files(home)
    parts = [modal_part(options.store_token)]
    blender_state, blender = blender_part(parts[0], home)
    parts.append(blender_state)
    if blender is not None:
        parts.append(addon_part(blender))
    variables = variables_for(blender)
    parts += [
        server_part(variables),
        file_part("Cursor", files["Cursor"], variables, cursor),
        file_part("Claude Desktop", files["Claude Desktop"], variables, claude_desktop),
        claude_code_part(home, variables),
        skills_part(home, claude_desktop),
        ffmpeg_part(variables),
    ]
    if blender is not None and is_asked_whether_it_draws():
        parts.append(drawing_part(blender))
    width = max(len(part.name) for part in parts)
    say("")
    for part in parts:
        say(f"{part.state:<{len(UNCHECKED)}}  {part.name:<{width}}  {part.detail}")
    missing = [part.name for part in parts if part.state == MISSING]
    closing = [
        *([not_set_up(missing)] if missing else []),
        *next_steps(blender, parts, clients_found(cursor, claude_desktop, parts)),
    ]
    say("")
    for line in closing:
        say(line)
    return 1 if missing else 0


def add_command(commands: Any) -> None:
    command = commands.add_parser(
        "setup",
        help="set this machine up: Modal sign-in, AI clients, skills and Blender",
        description=(
            "Set this machine up for berd, once. Signs in to Modal with the "
            "browser when the machine has no Modal token, registers berd mcp "
            "with Cursor, Claude Desktop and Claude Code, installs the rule and "
            "the skills, finds the pinned Blender or installs it, and puts the "
            "add-on of berd into it. A machine with no display that renders on "
            "Modal gets no Blender, and is told what brings one for a snapshot "
            "of a scene file. Ends with a line per part that says "
            "whether it works. With a Modal token it asks nothing, and a second "
            "run changes nothing."
        ),
    )
    command.add_argument(
        STORE_OPTION,
        action="store_true",
        help=(
            "store the Modal token that is in MODAL_TOKEN_ID and "
            "MODAL_TOKEN_SECRET in Modal's own config, where the MCP servers of "
            "every AI client find it. Without this option berd stores no token"
        ),
    )
    command.set_defaults(run=run)
