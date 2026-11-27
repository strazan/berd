import hashlib
import shutil
import tarfile
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from blendercloud.core.job import job_prefix
from blendercloud.core.storage import ObjectNotFoundError, Storage

KERNELS_FOLDER = "kernels"
KEPT_FOLDER = "kernels-kept"
LOCKS = frozenset({".gclock"})
MIB = 1024 * 1024

HELD_ALREADY = "this container holds kernel caches already, none is fetched"
NONE_IN_STORAGE = "storage has no kernel caches, the driver compiles its kernels"
NOT_CHANGED = "the kernel caches did not change, none is kept"
NOT_FETCHED = "the kernel caches were not fetched, the driver compiles its kernels:"
NOT_KEPT = "the kernel caches were not kept:"

Folders = Mapping[str, Path]


def kernels_key(backend: str) -> str:
    return f"{KERNELS_FOLDER}/{backend}.tar"


def kept_key(job_id: str, backend: str) -> str:
    return f"{job_prefix(job_id)}{KEPT_FOLDER}/{backend}.tar"


def files_of(folders: Folders) -> list[tuple[str, Path]]:
    return [
        (f"{name}/{path.relative_to(folder).as_posix()}", path)
        for name, folder in sorted(folders.items())
        if folder.is_dir()
        for path in sorted(folder.rglob("*"))
        if path.is_file() and path.name not in LOCKS
    ]


def fingerprint(folders: Folders) -> str | None:
    files = files_of(folders)
    if not files:
        return None
    same_for_the_same_files = hashlib.sha256()
    for name, path in files:
        content = path.read_bytes()
        same_for_the_same_files.update(f"{name}\0{len(content)}\0".encode() + content)
    return same_for_the_same_files.hexdigest()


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
    return f"{archive.stat().st_size / MIB:.1f} MB"


@dataclass
class KernelCaches:
    storage: Storage
    job_id: str
    backend: str
    folders: Folders
    tell: Callable[[str], object]
    clock: Callable[[], float] = time.monotonic
    held: str | None = None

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
        began = self.clock()
        with tempfile.TemporaryDirectory() as scratch:
            archive = Path(scratch) / "kernels.tar"
            for key in (kept_key(self.job_id, self.backend), kernels_key(self.backend)):
                try:
                    self.storage.get_file(key, archive)
                except ObjectNotFoundError:
                    continue
                unpack(archive, self.folders)
                self.tell(
                    f"the kernel caches are fetched from storage: {megabytes(archive)} "
                    f"in {self.clock() - began:.2f} seconds"
                )
                return
        self.tell(NONE_IN_STORAGE)

    def _keep(self) -> None:
        now = fingerprint(self.folders)
        if now is None or now == self.held:
            self.tell(NOT_CHANGED)
            return
        began = self.clock()
        with tempfile.TemporaryDirectory() as scratch:
            archive = Path(scratch) / "kernels.tar"
            pack(self.folders, archive)
            self.storage.put_file(kept_key(self.job_id, self.backend), archive)
            self.tell(
                f"the kernel caches are kept in storage: {megabytes(archive)} "
                f"in {self.clock() - began:.2f} seconds"
            )
        self.held = now
