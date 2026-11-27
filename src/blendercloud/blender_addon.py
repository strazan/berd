import argparse
import io
import json
import subprocess
import sys
import tempfile
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass
from importlib.metadata import version
from importlib.resources import files
from pathlib import Path
from typing import Any

from packaging.version import Version

from blendercloud.blender_executable import chosen_blender
from blendercloud.core.live_blender import DEFAULT_PORT, PORT_VARIABLE

PACKAGE = "blendercloud"
ADDON = "blendercloud"
REPOSITORY = "user_default"
BLENDER_SECONDS = 120
STATE_SCRIPT = "addon_state.py"
MANIFEST_FILE = "blender_manifest.toml"
MANIFEST = """schema_version = "1.0.0"
id = "{addon}"
version = "{version}"
name = "blendercloud"
tagline = "Lets bcloud on this machine see and change the open scene"
maintainer = "blendercloud"
type = "add-on"
license = ["SPDX:GPL-3.0-or-later"]
blender_version_min = "4.2.0"

[permissions]
network = "Listens on this machine only, for bcloud"
"""
SCRIPTS = {"__init__.py": "socket_addon.py", "python_socket.py": "python_socket.py"}
NEXT_START = "A Blender that is open now has the add-on from its next start."


class AddonError(Exception):
    pass


@dataclass(frozen=True)
class State:
    enabled: bool
    folder: Path | None


@dataclass(frozen=True)
class Installed:
    folder: Path
    changed: bool


def addon_version() -> str:
    release = Version(version(PACKAGE)).release
    return ".".join(map(str, (*release, 0, 0)[:3]))


def shipped() -> dict[str, bytes]:
    scripts = files(PACKAGE) / "blender_scripts"
    manifest = MANIFEST.format(addon=ADDON, version=addon_version())
    return {
        MANIFEST_FILE: manifest.encode(),
        **{name: (scripts / source).read_bytes() for name, source in SCRIPTS.items()},
    }


def archive(contents: Mapping[str, bytes]) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as package:
        for name, content in contents.items():
            package.writestr(name, content)
    return data.getvalue()


def run_blender(blender: Path | str, *arguments: str | Path) -> str:
    try:
        done = subprocess.run(
            [str(blender), *map(str, arguments)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            errors="replace",
            timeout=BLENDER_SECONDS,
        )
    except FileNotFoundError as error:
        raise AddonError(
            f"Blender was not found as {str(blender)!r}. `bcloud blender install` "
            "installs one, and --blender names another."
        ) from error
    except (OSError, subprocess.TimeoutExpired) as error:
        raise AddonError(f"{blender} did not run: {error}") from error
    if done.returncode != 0:
        raise AddonError(
            f"{blender} exited with status {done.returncode}:\n{done.stdout.strip()}"
        )
    return done.stdout.strip()


def state_of(blender: Path | str) -> State:
    script = Path(str(files(PACKAGE) / "blender_scripts" / STATE_SCRIPT))
    with tempfile.TemporaryDirectory() as folder:
        report = Path(folder) / "state.json"
        said = run_blender(
            blender,
            "--background",
            "--python-exit-code",
            "1",
            "--python",
            script,
            "--",
            ADDON,
            REPOSITORY,
            report,
        )
        try:
            state = json.loads(report.read_text())
        except (OSError, ValueError) as error:
            raise AddonError(
                f"{blender} did not say which add-ons it has. It said:\n{said}"
            ) from error
    return State(state["enabled"], Path(state["folder"]) if state["folder"] else None)


def in_place(state: State, contents: Mapping[str, bytes]) -> bool:
    if not state.enabled or state.folder is None:
        return False
    try:
        return all(
            (state.folder / name).read_bytes() == content
            for name, content in contents.items()
        )
    except OSError:
        return False


def install(blender: Path | str) -> Installed:
    contents = shipped()
    state = state_of(blender)
    if in_place(state, contents):
        return Installed(state.folder, changed=False)
    with tempfile.TemporaryDirectory() as folder:
        package = Path(folder) / f"{ADDON}.zip"
        package.write_bytes(archive(contents))
        said = run_blender(
            blender,
            "--command",
            "extension",
            "install-file",
            "--repo",
            REPOSITORY,
            "--enable",
            package,
        )
    state = state_of(blender)
    if not in_place(state, contents):
        raise AddonError(f"{blender} did not take the add-on. It said:\n{said}")
    return Installed(state.folder, changed=True)


def run(options: argparse.Namespace) -> int:
    blender = chosen_blender(options.blender)
    try:
        installed = install(blender)
    except (AddonError, OSError) as error:
        print(f"bcloud blender addon: {error}", file=sys.stderr)
        return 1
    if installed.changed:
        print(NEXT_START, file=sys.stderr)
    result = {
        "blender": str(blender),
        "addon": str(installed.folder),
        "changed": installed.changed,
    }
    print(json.dumps(result, indent=2))
    return 0


def add_command(blender_commands: Any) -> None:
    command = blender_commands.add_parser(
        "addon",
        help="put the add-on of bcloud into a Blender, so that bcloud reaches it",
        description=(
            "Install and enable the add-on of bcloud in a Blender, through "
            "Blender's own command for extensions. With it, a Blender that is "
            f"open with a window listens on 127.0.0.1, port ${PORT_VARIABLE} or "
            f"{DEFAULT_PORT}, and look, run_python and bcloud snapshot reach it. "
            "Asks nothing. Does nothing when that add-on is already there."
        ),
    )
    command.add_argument(
        "--blender",
        metavar="PATH",
        help=(
            "Blender executable (default: the one bcloud renders with, see "
            "bcloud submit --help)"
        ),
    )
    command.set_defaults(run=run)
