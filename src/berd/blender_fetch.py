import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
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
    "This machine has no Blender {version}, which {does}. Fetching it in the "
    "background: a download of {megabytes} MB."
)
IN_PLACE = "Blender {version} is in place."
NOT_IN_PLACE = (
    "Blender {version} did not get in place, so nothing {left_undone}. The lines "
    "above say why. The same command tries again, and "
    f"{BLENDER_VARIABLE} names a Blender {{version}} that is on this machine already."
)

Say = Callable[[str], object]


@dataclass(frozen=True)
class Work:
    """What a command needs Blender for, as its lines say it: in general, and when it is left undone."""

    does: str
    left_undone: str


SAVES_THE_SNAPSHOT = Work(
    "saves the snapshot of a scene file", "saves the snapshot of the scene file"
)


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
def blender_coming(
    say: Say, work: Work = SAVES_THE_SNAPSHOT
) -> Iterator[Callable[[], None]]:
    build = blender_to_fetch()
    if build is None:
        yield nothing_to_wait_for
        return
    megabytes = build.size // MEGABYTE
    say(FETCHING.format(version=build.version, does=work.does, megabytes=megabytes))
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
            yield partial(wait_until_in_place, fetch, said, build.version, say, work)
        finally:
            stop(fetch)


def wait_until_in_place(
    fetch: subprocess.Popen[bytes],
    said: Path,
    version: str,
    say: Say,
    work: Work = SAVES_THE_SNAPSHOT,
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
        raise OperationError(
            NOT_IN_PLACE.format(version=version, left_undone=work.left_undone)
        )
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
