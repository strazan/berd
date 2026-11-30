import hashlib
import shutil
import sqlite3
import tarfile
import tempfile
import time
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Protocol

from berd.core.job import job_prefix
from berd.core.storage import ObjectNotFoundError, Storage

LOCKS = frozenset({".gclock"})
MB = 1000 * 1000
TIME_OF_LAST_USE = "timestamp"

HELD_ALREADY = "this container holds kernel caches already, none is fetched"
NONE_KEPT = (
    "no worker of the job has kept kernel caches for this card, "
    "the driver compiles its kernels"
)
NOT_CHANGED = "the kernel caches did not change, none is kept"
NOT_FETCHED = "the kernel caches were not fetched, the driver compiles its kernels:"
NOT_KEPT = "the kernel caches were not kept:"

Folders = Mapping[str, Path]


class TakenFromBerd(Protocol):
    """The kernels `berd` compiled for this machine's card, unpacked when there are some."""

    def unpack_into(self, folders: Folders) -> bool: ...


def name_of(part: str) -> str:
    """A part of a path or a key: no folder of its own, nothing above it."""
    kept = "".join(
        letter if letter.isalnum() or letter in "._-" else "_" for letter in part
    )
    return kept.strip(".") or "_"


def kept_prefix(job_id: str, backend: str) -> str:
    """Where the workers of a job keep their kernel caches, one archive a card."""
    return f"{job_prefix(job_id)}kernels-kept-{backend}-"


def kept_key(job_id: str, backend: str, card: str) -> str:
    """What the workers of a job with one card kept, for the workers with that card.

    The driver compiles for its card. A container that started with what a
    worker with another card kept would not take the set of its own card.
    """
    return f"{kept_prefix(job_id, backend)}{name_of(card)}.tar"


def files_of(folders: Folders) -> list[tuple[str, Path]]:
    return [
        (f"{name}/{path.relative_to(folder).as_posix()}", path)
        for name, folder in sorted(folders.items())
        for path in sorted(folder.rglob("*"))
        if path.is_file() and path.name not in LOCKS
    ]


def fingerprint(folders: Folders) -> str | None:
    files = files_of(folders)
    if not files:
        return None
    same_for_the_same_files = hashlib.sha256()
    for name, path in files:
        content = what_it_holds(path)
        same_for_the_same_files.update(f"{name}\0{len(content)}\0".encode() + content)
    return same_for_the_same_files.hexdigest()


def what_it_holds(path: Path) -> bytes:
    try:
        return rows_without_the_time_of_last_use(path)
    except sqlite3.Error:
        return path.read_bytes()


def quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def rows_without_the_time_of_last_use(database: Path) -> bytes:
    """The rows of every table of an SQLite database, without the column `timestamp`.

    The NVIDIA driver writes the time into that column of its OptiX cache at
    every render, so the bytes of the file change while its kernels do not.
    """
    same_for_the_same_rows = hashlib.sha256()
    as_it_is = f"{database.resolve().as_uri()}?mode=ro&immutable=1"
    with closing(sqlite3.connect(as_it_is, uri=True)) as held:
        tables = held.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
        ).fetchall()
        for (table,) in tables:
            columns = [
                quoted(column)
                for _, column, *_ in held.execute(f"PRAGMA table_info({quoted(table)})")
                if column != TIME_OF_LAST_USE
            ]
            chosen = ", ".join(columns)
            rows = held.execute(
                f"SELECT {chosen} FROM {quoted(table)} ORDER BY {chosen}"
            )
            for row in rows:
                same_for_the_same_rows.update(repr(row).encode())
    return same_for_the_same_rows.digest()


def pack(folders: Folders, archive: Path) -> None:
    with tarfile.open(archive, "w") as packed:
        for name, path in files_of(folders):
            packed.add(path, arcname=name, recursive=False)


def stays_below(path: str) -> bool:
    below = PurePosixPath(path)
    return bool(below.parts) and not below.is_absolute() and ".." not in below.parts


def unpack(archive: Path, folders: Folders) -> None:
    with tarfile.open(archive) as packed:
        for member in packed:
            name, _, below = member.name.partition("/")
            if not member.isfile() or name not in folders or not stays_below(below):
                continue
            target = folders[name] / below
            target.parent.mkdir(parents=True, exist_ok=True)
            with packed.extractfile(member) as content, target.open("wb") as file:
                shutil.copyfileobj(content, file)


def megabytes(archive: Path) -> str:
    return f"{archive.stat().st_size / MB:.1f} MB"


@dataclass
class KernelCaches:
    storage: Storage
    job_id: str
    backend: str
    card: str
    folders: Folders
    tell: Callable[[str], object]
    clock: Callable[[], float] = time.monotonic
    held: str | None = None
    compiled_by_berd: TakenFromBerd | None = None

    def fetch(self) -> None:
        try:
            self._fetch()
        except Exception as error:
            self.tell(f"{NOT_FETCHED} {error!r}")
        self.held = fingerprint(self.folders)

    def keep(self) -> None:
        try:
            self._keep()
        except Exception as error:
            self.tell(f"{NOT_KEPT} {error!r}")

    def _fetch(self) -> None:
        if fingerprint(self.folders) is not None:
            self.tell(HELD_ALREADY)
            return
        if self._fetch_what_the_job_kept():
            return
        if self.compiled_by_berd is None:
            self.tell(NONE_KEPT)
            return
        self.compiled_by_berd.unpack_into(self.folders)

    def _fetch_what_the_job_kept(self) -> bool:
        key = kept_key(self.job_id, self.backend, self.card)
        began = self.clock()
        with tempfile.TemporaryDirectory() as scratch:
            archive = Path(scratch) / "kernels.tar"
            try:
                self.storage.get_file(key, archive)
            except ObjectNotFoundError:
                return False
            unpack(archive, self.folders)
            self.tell(
                f"the kernel caches are fetched from storage: {megabytes(archive)} "
                f"in {self.clock() - began:.2f} seconds"
            )
        return True

    def _keep(self) -> None:
        now = fingerprint(self.folders)
        if now is None or now == self.held:
            self.tell(NOT_CHANGED)
            return
        began = self.clock()
        with tempfile.TemporaryDirectory() as scratch:
            archive = Path(scratch) / "kernels.tar"
            pack(self.folders, archive)
            kept = kept_key(self.job_id, self.backend, self.card)
            self.storage.put_file(kept, archive)
            self.tell(
                f"the kernel caches are kept in storage: {megabytes(archive)} "
                f"in {self.clock() - began:.2f} seconds"
            )
        self.held = now
