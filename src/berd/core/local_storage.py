import os
import shutil
import stat
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from operator import attrgetter
from pathlib import Path
from typing import BinaryIO

from berd.core.storage import (
    ObjectExistsError,
    ObjectNotFoundError,
    StoredObject,
    counted_by_nobody,
    is_valid_key,
    validate_key,
    validate_link_lifetime,
    validate_prefix,
)

STAGING_DIRECTORY = ".staging"
PIECE_BYTES = 1024 * 1024


def nothing() -> None:
    pass


class LocalFolderStorage:
    def __init__(self, root: Path, staging: Path | None = None) -> None:
        self._root = root.resolve()
        self._staging = (staging or self._root / STAGING_DIRECTORY).resolve()

    @property
    def root(self) -> Path:
        return self._root

    def put(
        self, key: str, data: bytes, before_it_appears: Callable[[], object] = nothing
    ) -> None:
        with self._staged_write(key, before_it_appears=before_it_appears) as staged:
            staged.write(data)

    def put_all(
        self,
        objects: Mapping[str, bytes],
        before_they_appear: Callable[[], object] = nothing,
    ) -> None:
        """Stores several objects, each of them whole or not at all.

        All of them are written aside first, then `before_they_appear` is
        called once, then each is moved to its key.
        """
        self._staging.mkdir(parents=True, exist_ok=True)
        staged: dict[Path, Path] = {}
        try:
            for key, data in objects.items():
                path = self._path(key)
                staged[path] = self._staging / uuid.uuid4().hex
                with staged[path].open("xb") as file:
                    file.write(data)
                    file.flush()
                    os.fsync(file.fileno())
            before_they_appear()
            for path, staged_path in staged.items():
                path.parent.mkdir(parents=True, exist_ok=True)
                staged_path.replace(path)
        finally:
            for staged_path in staged.values():
                staged_path.unlink(missing_ok=True)

    def create(self, key: str, data: bytes) -> None:
        def link(staged_path: Path, path: Path) -> None:
            try:
                path.hardlink_to(staged_path)
            except FileExistsError as error:
                if path.is_dir():
                    raise
                raise ObjectExistsError(
                    f"There is already an object at {key!r}"
                ) from error

        with self._staged_write(key, link) as staged:
            staged.write(data)

    def put_file(
        self, key: str, source: Path, before_it_appears: Callable[[], object] = nothing
    ) -> None:
        with (
            self._staged_write(key, before_it_appears=before_it_appears) as staged,
            source.open("rb") as file,
        ):
            shutil.copyfileobj(file, staged)

    def get(self, key: str) -> bytes:
        return self._existing_path(key).read_bytes()

    def get_file(
        self,
        key: str,
        destination: Path,
        arrived: Callable[[int], object] = counted_by_nobody,
    ) -> None:
        path = self._existing_path(key)
        if destination.exists() and path.samefile(destination):
            raise shutil.SameFileError(f"{destination} is the file of {key!r} itself")
        with path.open("rb") as source, destination.open("wb") as file:
            while piece := source.read(PIECE_BYTES):
                file.write(piece)
                arrived(len(piece))

    def rename(self, source: str, destination: str) -> None:
        source_path = self._existing_path(source)
        destination_path = self._path(destination)
        destination_path.parent.mkdir(parents=True, exist_ok=True)
        source_path.replace(destination_path)

    def delete(self, key: str) -> None:
        try:
            self._existing_path(key).unlink()
        except FileNotFoundError as error:
            raise ObjectNotFoundError(f"No object at {key!r}") from error

    def link(self, key: str, expires_in: timedelta) -> str:
        validate_link_lifetime(expires_in)
        return self._existing_path(key).as_uri()

    def list(self, prefix: str = "") -> Sequence[StoredObject]:
        validate_prefix(prefix)
        objects = []
        for directory, _, names in (self._root / prefix.rpartition("/")[0]).walk():
            folder = directory.relative_to(self._root).as_posix()
            keys_begin = "" if directory == self._root else f"{folder}/"
            for name in names:
                key = keys_begin + name
                if not (is_valid_key(key) and key.startswith(prefix)):
                    continue
                try:
                    status = (directory / name).stat()
                except FileNotFoundError:
                    continue
                if stat.S_ISREG(status.st_mode):
                    modified = datetime.fromtimestamp(status.st_mtime, UTC)
                    objects.append(StoredObject(key, status.st_size, modified))
        return sorted(objects, key=attrgetter("key"))

    def _path(self, key: str) -> Path:
        validate_key(key)
        return self._root / key

    def _existing_path(self, key: str) -> Path:
        path = self._path(key)
        if not path.is_file():
            raise ObjectNotFoundError(f"No object at {key!r}")
        return path

    @contextmanager
    def _staged_write(
        self,
        key: str,
        publish: Callable[[Path, Path], object] = Path.replace,
        before_it_appears: Callable[[], object] = nothing,
    ) -> Iterator[BinaryIO]:
        path = self._path(key)
        self._staging.mkdir(parents=True, exist_ok=True)
        staged_path = self._staging / uuid.uuid4().hex
        try:
            with staged_path.open("xb") as staged:
                yield staged
                staged.flush()
                os.fsync(staged.fileno())
            before_it_appears()
            path.parent.mkdir(parents=True, exist_ok=True)
            publish(staged_path, path)
        finally:
            staged_path.unlink(missing_ok=True)
