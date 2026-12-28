import argparse
import hashlib
import http.client
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

import certifi

from berd.core.blender_lock import (
    PinnedBlender,
    pinned_blenders,
    pinned_version,
    this_platform,
)

BLENDER_VARIABLE = "BERD_BLENDER"
BLENDER_ON_PATH = "blender"
DATA_HOME_VARIABLE = "XDG_DATA_HOME"
INSTALL_FOLDER = Path("berd", "blender")
SOCKET_TIMEOUT_SECONDS = 60
CHUNK_BYTES = 1024 * 1024
MEGABYTE = 1024 * 1024
PROGRESS_SECONDS = 10
UNPACK_TOOL_SECONDS = 600
START_SECONDS = 120
MAC_APP = "Blender.app"
REPORTED_VERSION = re.compile(r"^Blender (\d+\.\d+\.\d+)", re.MULTILINE)
LINUX_LIBRARIES = (
    "libegl1 libgl1 libice6 libsm6 libx11-6 libxext6 libxfixes3 libxi6 "
    "libxkbcommon0 libxrender1"
)
LIBRARIES_STEP = (
    "On Debian and Ubuntu, as root: "
    f"apt-get install --yes --no-install-recommends {LINUX_LIBRARIES}"
)
ENGINES_THAT_DRAW = {"BLENDER_EEVEE": "EEVEE", "BLENDER_WORKBENCH": "Workbench"}
MAKES_A_DRAWING_CONTEXT = (
    "import gpu; init = getattr(gpu, 'init', None); init and init()"
)


class InstallError(Exception):
    pass


def say(line: str) -> None:
    print(line, file=sys.stderr, flush=True)


def run_tool(*command: str | Path) -> None:
    arguments = [str(argument) for argument in command]
    try:
        done = subprocess.run(
            arguments,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=UNPACK_TOOL_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise InstallError(f"{arguments[0]} did not run: {error}") from error
    if done.returncode != 0:
        raise InstallError(
            f"{' '.join(arguments)} exited with status {done.returncode}:\n"
            f"{done.stderr.strip()}"
        )


def unpack_tar(archive: Path, folder: Path) -> None:
    with tarfile.open(archive) as tar:
        tar.extractall(folder.parent, filter="data")


def unpack_dmg(archive: Path, folder: Path) -> None:
    volume = folder.with_name("volume")
    volume.mkdir()
    run_tool(
        "hdiutil", "attach", "-nobrowse", "-readonly", "-mountpoint", volume, archive
    )
    try:
        run_tool("ditto", volume / MAC_APP, folder / MAC_APP)
    finally:
        run_tool("hdiutil", "detach", "-force", volume)


@dataclass(frozen=True)
class Format:
    executable: str
    unpack: Callable[[Path, Path], None]


FORMATS = {
    ".tar.xz": Format("blender", unpack_tar),
    ".dmg": Format(f"{MAC_APP}/Contents/MacOS/Blender", unpack_dmg),
}


@dataclass(frozen=True)
class Installed:
    blender: Path
    source: str | None


def suffix_of(build: PinnedBlender) -> str:
    return next(suffix for suffix in FORMATS if build.archive.endswith(suffix))


def folder_of(build: PinnedBlender) -> str:
    return build.archive.removesuffix(suffix_of(build))


def executable_of(build: PinnedBlender, root: Path) -> Path:
    return root / folder_of(build) / FORMATS[suffix_of(build)].executable


def pinned_build() -> PinnedBlender:
    pinned = pinned_blenders(this_platform())
    if not pinned:
        raise InstallError(
            f"berd pins no Blender build for {this_platform()}. Install "
            f"Blender {pinned_version()} yourself and set {BLENDER_VARIABLE} to its "
            "executable."
        )
    return pinned[0]


def data_folder() -> Path:
    data_home = os.environ.get(DATA_HOME_VARIABLE) or Path.home() / ".local" / "share"
    return Path(data_home) / INSTALL_FOLDER.parent


def install_root() -> Path:
    return data_folder() / INSTALL_FOLDER.name


def installed_blender() -> Path | None:
    try:
        executable = executable_of(pinned_build(), install_root())
    except InstallError:
        return None
    return executable if executable.is_file() else None


def chosen_blender(named: Path | str | None = None) -> Path | str:
    return (
        named
        or os.environ.get(BLENDER_VARIABLE)
        or installed_blender()
        or BLENDER_ON_PATH
    )


def sha256_of(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def copy(response: Any, file: BinaryIO) -> None:
    length = response.headers.get("Content-Length")
    total = f" of {int(length) // MEGABYTE}" if length else ""
    done = 0
    reported = time.monotonic()
    while chunk := response.read(CHUNK_BYTES):
        file.write(chunk)
        done += len(chunk)
        if time.monotonic() - reported >= PROGRESS_SECONDS:
            reported = time.monotonic()
            say(f"{done // MEGABYTE}{total} MB")


def certificate_authorities() -> ssl.SSLContext:
    # A machine can lack the certificates of the system, and a Python can fail to
    # find them. The ones of certifi, which the Modal client brings, are added.
    context = ssl.create_default_context()
    context.load_verify_locations(certifi.where())
    return context


def download(urls: Sequence[str], sha256: str, destination: Path) -> str:
    trusted = certificate_authorities()
    for url in urls:
        say(f"Downloading {url}")
        try:
            with (
                urllib.request.urlopen(
                    url, timeout=SOCKET_TIMEOUT_SECONDS, context=trusted
                ) as response,
                destination.open("wb") as file,
            ):
                copy(response, file)
        except (OSError, http.client.HTTPException) as error:
            say(f"Skipping {url}: {error}")
            continue
        found = sha256_of(destination)
        if found == sha256:
            return url
        say(f"Skipping {url}: SHA256 is {found}, expected {sha256}")
    destination.unlink(missing_ok=True)
    raise InstallError(
        f"No source delivered {destination.name} with SHA256 {sha256}. "
        "The lines above say what each one did."
    )


def install(build: PinnedBlender, root: Path) -> Installed:
    executable = executable_of(build, root)
    if executable.is_file():
        return Installed(executable, source=None)
    folder = root / folder_of(build)
    if folder.exists():
        shutil.rmtree(folder)
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        dir=root, prefix=".installing-", ignore_cleanup_errors=True
    ) as staging:
        archive = Path(staging) / build.archive
        source = download(build.urls, build.sha256, archive)
        say(f"Unpacking {build.archive}")
        unpacked = Path(staging) / folder_of(build)
        FORMATS[suffix_of(build)].unpack(archive, unpacked)
        try:
            unpacked.rename(folder)
        except OSError:
            # Another install of the same build finished first.
            if not executable.is_file():
                raise
    return Installed(executable, source)


def check_it_starts(blender: Path, version: str) -> None:
    try:
        answer = subprocess.run(
            [str(blender), "--version"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=START_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        said = str(error)
    else:
        found = REPORTED_VERSION.search(answer.stdout)
        if found is not None and found[1] == version:
            return
        said = (answer.stderr or answer.stdout).strip()
    reason = (
        f"Blender {version} is in place as {blender}, but it does not start:\n{said}"
    )
    if sys.platform == "linux":
        reason += (
            f"\nBlender loads libraries of the system. {LIBRARIES_STEP}\n"
            "Then run this command again."
        )
    raise InstallError(reason)


def why_it_cannot_draw(
    blender: Path | str, environment: Mapping[str, str] | None = None
) -> str | None:
    try:
        answer = subprocess.run(
            [
                str(blender),
                "--background",
                "--python-exit-code",
                "1",
                "--python-expr",
                MAKES_A_DRAWING_CONTEXT,
            ],
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            errors="replace",
            timeout=START_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return str(error)
    if answer.returncode == 0:
        return None
    said = answer.stdout.strip().splitlines()
    return said[-1] if said else f"Blender exited with status {answer.returncode}"


def is_asked_whether_it_draws() -> bool:
    return sys.platform == "linux"


def run_install(options: argparse.Namespace) -> int:
    try:
        build = pinned_build()
        installed = install(build, install_root())
        check_it_starts(installed.blender, build.version)
        if Path(chosen := chosen_blender()) != installed.blender:
            say(
                f"{BLENDER_VARIABLE} is set to {chosen}, so berd renders with "
                "that one and not with the one installed here."
            )
    except (InstallError, OSError, tarfile.TarError) as error:
        print(f"berd blender install: {error}", file=sys.stderr)
        return 1
    result = {
        "version": build.version,
        "blender": str(installed.blender),
        "source": installed.source,
    }
    print(json.dumps(result, indent=2))
    return 0


def add_command(commands: Any) -> Any:
    blender = commands.add_parser(
        "blender", help="install the Blender that berd is pinned to, and its add-on"
    )
    blender_commands = blender.add_subparsers(metavar="command", required=True)
    blender_commands.add_parser(
        "install",
        help="download the pinned Blender for this machine and unpack it",
        description=(
            "Download the Blender build that berd is pinned to for this machine, "
            "check it against its pinned SHA256 and unpack it under the data folder "
            f"of the user (${DATA_HOME_VARIABLE}, then ~/.local/share). Asks nothing. "
            "Does nothing when that Blender is already there."
        ),
    ).set_defaults(run=run_install)
    return blender_commands


if __name__ == "__main__":
    raise SystemExit(run_install(argparse.Namespace()))
