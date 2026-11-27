import os
import posixpath
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path, PurePosixPath

from blendercloud.core.snapshot import listed

MAX_BYTES = 2**30
MAX_FILES = 1000
MAX_ROUNDS = 10
WAY_TO_NAME_A_PROJECT = (
    "--project of `bcloud up`, project of the tool start_workstation"
)


class Where(Enum):
    WITHIN = "in the folder files are sent from"
    OUTSIDE = "outside that folder"
    NOT_HERE = "not on this machine"


@dataclass(frozen=True)
class Folder:
    here: Path
    there: str
    of_a_project: bool = False


@dataclass
class Sent:
    files: int = 0
    bytes: int = 0

    def fits(self, size: int) -> bool:
        return self.files < MAX_FILES and self.bytes + size <= MAX_BYTES

    def add(self, size: int) -> None:
        self.files += 1
        self.bytes += size


def path_in(folder: Path, file: Path) -> PurePosixPath | None:
    root, inside = (Path(os.path.normpath(path.absolute())) for path in (folder, file))
    if not inside.is_relative_to(root):
        return None
    return PurePosixPath(inside.relative_to(root).as_posix())


def no_project_for(scene: Path, project: Path) -> str | None:
    if not project.is_dir():
        return f"{project} is not a folder on this machine, so it names no project."
    if path_in(project, scene) is None:
        return (
            f"{scene} is not in the project folder {project}. The project folder "
            "is the folder the scene file is in, or a folder above that one."
        )
    return None


def on_this_machine(folder: Folder, there: str) -> tuple[Where, Path]:
    named = PurePosixPath(posixpath.normpath(there))
    here = folder.here
    if not named.is_relative_to(folder.there) or named == PurePosixPath(folder.there):
        return Where.OUTSIDE, here
    here = here.joinpath(*named.relative_to(folder.there).parts)
    if not here.is_file():
        return Where.NOT_HERE, here
    if not here.resolve().is_relative_to(folder.here.resolve()):
        return Where.OUTSIDE, here
    return Where.WITHIN, here


def within(folder: Folder, missing: Sequence[str]) -> dict[str, Path]:
    found = {}
    for there in sorted(missing):
        where, here = on_this_machine(folder, there)
        if where is Where.WITHIN:
            found[there] = here
    return found


def to_send(
    folder: Folder, missing: Sequence[str], sent: Sent
) -> list[tuple[Path, str]]:
    sending: dict[str, Path] = {}
    for named, here in within(folder, missing).items():
        there = posixpath.normpath(named)
        size = here.stat().st_size
        if there not in sending and sent.fits(size):
            sent.add(size)
            sending[there] = here
    return [(here, there) for there, here in sending.items()]


def limit() -> str:
    return f"{MAX_FILES:,} files and {MAX_BYTES / 2**30:g} GiB"


def left_outside(folder: Folder, outside: Sequence[str]) -> str:
    if folder.of_a_project:
        return (
            f"Outside the project folder {folder.here}, and so not sent: "
            f"{listed(outside)}. Only files in that folder, and in folders below "
            "it, are sent."
        )
    return (
        f"Outside the folder of the scene, and so not sent: {listed(outside)}. "
        "Only files in the folder the scene is in, and in folders below it, are "
        "sent, unless the folder of the project is named: "
        f"{WAY_TO_NAME_A_PROJECT}."
    )


def not_sent(folder: Folder, missing: Sequence[str], sent: Sent) -> list[str]:
    outside = [
        there
        for there in sorted(missing)
        if on_this_machine(folder, there)[0] is Where.OUTSIDE
    ]
    held = within(folder, missing)
    too_much = [
        there for there, here in held.items() if not sent.fits(here.stat().st_size)
    ]
    too_deep = [there for there in held if there not in too_much]
    where = "In the project folder" if folder.of_a_project else "Beside the scene"
    lines = []
    if outside:
        lines.append(left_outside(folder, outside))
    if too_much:
        lines.append(
            f"{where}, and not sent: {listed(too_much)}. The files sent "
            f"with a scene may be {limit()} together."
        )
    if too_deep:
        lines.append(
            f"{where}, and not sent: {listed(too_deep)}. The scene was "
            f"opened {MAX_ROUNDS} times, each time with the files it had named, and "
            "still named more."
        )
    return lines
