import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import partial
from pathlib import Path

from berd import setup
from berd.blender_executable import (
    BLENDER_ON_PATH,
    BLENDER_VARIABLE,
    MEGABYTE,
    InstallError,
    installed_blender,
    pinned_build,
)
from berd.core.blender_lock import PinnedBlender
from berd.operations import OperationError

FETCH = [sys.executable, "-m", "berd.blender_executable"]
LISTEN_SECONDS = 0.2
STOP_SECONDS = 10
FETCHING = (
    "This machine has no Blender {version}, which saves the snapshot of a scene "
    "file. Fetching it in the background: a download of {megabytes} MB."
)
IN_PLACE = "Blender {version} is in place."
NOT_IN_PLACE = (
    "Blender {version} did not get in place, so nothing saves the snapshot of the "
    "scene file. The lines above say why. The same command tries again, and "
    f"{BLENDER_VARIABLE} names a Blender {{version}} that is on this machine already."
)

Say = Callable[[str], object]


def blender_to_fetch() -> PinnedBlender | None:
    if os.environ.get(BLENDER_VARIABLE) or installed_blender() is not None:
        return None
    try:
        build = pinned_build()
    except InstallError:
        return None
    on_path = shutil.which(BLENDER_ON_PATH)
    if on_path and setup.version_of(Path(on_path)) == build.version:
        return None
    return build


def nothing_to_wait_for() -> None:
    return None


@contextmanager
def blender_coming(say: Say) -> Iterator[Callable[[], None]]:
    build = blender_to_fetch()
    if build is None:
        yield nothing_to_wait_for
        return
    say(FETCHING.format(version=build.version, megabytes=build.size // MEGABYTE))
    with tempfile.TemporaryDirectory() as folder:
        said = Path(folder) / "said"
        with said.open("ab") as written:
            fetch = subprocess.Popen(
                FETCH,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=written,
            )
        try:
            yield partial(wait_until_in_place, fetch, said, build.version, say)
        finally:
            stop(fetch)


def wait_until_in_place(
    fetch: subprocess.Popen[bytes], said: Path, version: str, say: Say
) -> None:
    with said.open(errors="replace") as heard:
        rest = ""
        while True:
            ended = fetch.poll() is not None
            *lines, rest = (rest + heard.read()).split("\n")
            for line in lines:
                say(line)
            if ended:
                break
            time.sleep(LISTEN_SECONDS)
    if rest:
        say(rest)
    if fetch.returncode != 0:
        raise OperationError(NOT_IN_PLACE.format(version=version))
    say(IN_PLACE.format(version=version))


def stop(fetch: subprocess.Popen[bytes]) -> None:
    if fetch.poll() is not None:
        return
    fetch.send_signal(signal.SIGINT)
    try:
        fetch.wait(STOP_SECONDS)
    except subprocess.TimeoutExpired:
        fetch.kill()
        fetch.wait()
