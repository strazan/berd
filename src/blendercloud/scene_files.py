import posixpath
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path, PurePosixPath

from blendercloud.core.snapshot import listed

MAX_BYTES = 2**30
MAX_FILES = 1000
MAX_ROUNDS = 10


class Where(Enum):
    BESIDE = "beside the scene"
    OUTSIDE = "outside the folder of the scene"
    NOT_HERE = "not on this machine"


@dataclass
class Sent:
    files: int = 0
    bytes: int = 0

    def fits(self, size: int) -> bool:
        return self.files < MAX_FILES and self.bytes + size <= MAX_BYTES

    def add(self, size: int) -> None:
        self.files += 1
        self.bytes += size


def on_this_machine(scene: Path, folder_there: str, there: str) -> tuple[Where, Path]:
    named = PurePosixPath(posixpath.normpath(there))
    here = scene.parent
    if not named.is_relative_to(folder_there) or named == PurePosixPath(folder_there):
        return Where.OUTSIDE, here
    here = here.joinpath(*named.relative_to(folder_there).parts)
    if not here.is_file():
        return Where.NOT_HERE, here
    if not here.resolve().is_relative_to(scene.parent.resolve()):
        return Where.OUTSIDE, here
    return Where.BESIDE, here


def beside(scene: Path, folder_there: str, missing: Sequence[str]) -> dict[str, Path]:
    found = {}
    for there in sorted(missing):
        where, here = on_this_machine(scene, folder_there, there)
        if where is Where.BESIDE:
            found[there] = here
    return found


def to_send(
    scene: Path, folder_there: str, missing: Sequence[str], sent: Sent
) -> list[tuple[Path, str]]:
    sending = []
    for there, here in beside(scene, folder_there, missing).items():
        size = here.stat().st_size
        if sent.fits(size):
            sent.add(size)
            sending.append((here, there))
    return sending


def limit() -> str:
    return f"{MAX_FILES:,} files and {MAX_BYTES / 2**30:g} GiB"


def not_sent(
    scene: Path, folder_there: str, missing: Sequence[str], sent: Sent
) -> list[str]:
    outside = [
        there
        for there in sorted(missing)
        if on_this_machine(scene, folder_there, there)[0] is Where.OUTSIDE
    ]
    held = beside(scene, folder_there, missing)
    too_much = [
        there for there, here in held.items() if not sent.fits(here.stat().st_size)
    ]
    too_deep = [there for there in held if there not in too_much]
    lines = []
    if outside:
        lines.append(
            f"Outside the folder of the scene, and so not sent: {listed(outside)}. "
            "Only files in the folder the scene is in, and in folders below it, "
            "are sent."
        )
    if too_much:
        lines.append(
            f"Beside the scene, and not sent: {listed(too_much)}. The files sent "
            f"with a scene may be {limit()} together."
        )
    if too_deep:
        lines.append(
            f"Beside the scene, and not sent: {listed(too_deep)}. The scene was "
            f"opened {MAX_ROUNDS} times, each time with the files it had named, and "
            "still named more."
        )
    return lines
