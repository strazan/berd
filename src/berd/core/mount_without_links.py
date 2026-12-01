"""The storage of a container that mounts a whole Modal Volume and follows no link in it."""

import errno
import os
import shutil
import stat
import uuid
from collections.abc import Callable, Iterator, Mapping, MutableSequence, Sequence
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from operator import attrgetter
from pathlib import Path
from typing import BinaryIO

from berd.core import local_storage
from berd.core.local_storage import LocalFolderStorage, nothing
from berd.core.modal_storage import (
    BESIDE_THE_OTHER_KEYS,
    ModalStorageError,
    MountedVolumeStorage,
)
from berd.core.storage import (
    LinkInTheWayError,
    ObjectExistsError,
    ObjectNotFoundError,
    StoredObject,
    counted_by_nobody,
    is_valid_key,
    validate_key,
    validate_link_lifetime,
    validate_prefix,
)

FOLDER = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC
NO_LINK = os.O_NOFOLLOW
TO_READ = os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC
NO_FOLDER_THERE = (errno.ENOTDIR, errno.ELOOP)
NO_FILE_THERE = (errno.ENOENT, errno.ENOTDIR, errno.ELOOP, errno.ENXIO)


def kind_of(name: str, folder: int) -> int | None:
    """What a name in a folder that is held open is: the name itself, never what it points at.

    The type bits of its mode, as `stat.S_IFREG`, or None where nothing has the name.
    """
    try:
        status = os.stat(name, dir_fd=folder, follow_symlinks=False)
    except FileNotFoundError:
        return None
    return stat.S_IFMT(status.st_mode)


def moved_to(staged: Path, name: str, folder: int) -> None:
    os.replace(staged, name, dst_dir_fd=folder)


class FolderWithoutLinks(LocalFolderStorage):
    """A folder storage that goes through no link below its folder.

    The folders on the way to a key are opened one by one, each inside the
    one before it, and a name that is a link is not opened. What is done to
    the key is then done inside the folder that is held open, so a name that
    changes meanwhile leads nowhere else.

    - A key below a name that is a link is not there for `get`, `get_file`,
      `link` and `list`. `put`, `put_all`, `put_file`, `create`, `rename` and
      `delete` refuse it with `LinkInTheWayError` and change nothing.
    - A key whose own name is a link is not there for a read. A write
      replaces the link and a `delete` removes it: the link, never what it
      names. `create` takes it for something that is there.
    - Where no link is, every method does what `LocalFolderStorage` does.

    Writes are staged in the staging folder of the storage, which is reached
    as the system reaches it: it lies where only the owner of the storage
    writes.
    """

    def put_all(
        self,
        objects: Mapping[str, bytes],
        before_they_appear: Callable[[], object] = nothing,
    ) -> None:
        for key in objects:
            validate_key(key)
        self._staging.mkdir(parents=True, exist_ok=True)
        staged: dict[str, Path] = {}
        try:
            for key, data in objects.items():
                staged[key] = self._staging / uuid.uuid4().hex
                with staged[key].open("xb") as file:
                    file.write(data)
                    file.flush()
                    os.fsync(file.fileno())
            before_they_appear()
            for key, staged_path in staged.items():
                with self._folder_of(key, make=True) as (folder, name):
                    moved_to(staged_path, name, folder)
        finally:
            for staged_path in staged.values():
                staged_path.unlink(missing_ok=True)

    def create(self, key: str, data: bytes) -> None:
        def linked_to(staged: Path, name: str, folder: int) -> None:
            try:
                os.link(staged, name, dst_dir_fd=folder, follow_symlinks=False)
            except FileExistsError as error:
                if kind_of(name, folder) == stat.S_IFDIR:
                    raise
                raise ObjectExistsError(
                    f"There is already an object at {key!r}"
                ) from error

        with self._staged_write(key, linked_to) as staged:
            staged.write(data)

    def get(self, key: str) -> bytes:
        with self._opened(key) as file, open(file, "rb", closefd=False) as source:
            return source.read()

    def get_file(
        self,
        key: str,
        destination: Path,
        arrived: Callable[[int], object] = counted_by_nobody,
    ) -> None:
        with self._opened(key) as file:
            if destination.exists() and os.path.samestat(
                os.fstat(file), destination.stat()
            ):
                raise shutil.SameFileError(
                    f"{destination} is the file of {key!r} itself"
                )
            with (
                open(file, "rb", closefd=False) as source,
                destination.open("wb") as target,
            ):
                while piece := source.read(local_storage.PIECE_BYTES):
                    target.write(piece)
                    arrived(len(piece))

    def rename(self, source: str, destination: str) -> None:
        validate_key(destination)
        with self._folder_of_an_object(source) as (from_folder, old):
            if kind_of(old, from_folder) != stat.S_IFREG:
                raise ObjectNotFoundError(f"No object at {source!r}")
            with self._folder_of(destination, make=True) as (to_folder, new):
                os.replace(old, new, src_dir_fd=from_folder, dst_dir_fd=to_folder)

    def delete(self, key: str) -> None:
        with self._folder_of_an_object(key) as (folder, name):
            if kind_of(name, folder) not in (stat.S_IFREG, stat.S_IFLNK):
                raise ObjectNotFoundError(f"No object at {key!r}")
            try:
                os.unlink(name, dir_fd=folder)
            except FileNotFoundError as error:
                raise ObjectNotFoundError(f"No object at {key!r}") from error

    def link(self, key: str, expires_in: timedelta) -> str:
        validate_link_lifetime(expires_in)
        with self._opened(key):
            return (self._root / key).as_uri()

    def list(self, prefix: str = "") -> Sequence[StoredObject]:
        validate_prefix(prefix)
        start = prefix.rpartition("/")[0]
        objects: MutableSequence[StoredObject] = []
        with ExitStack() as held:
            try:
                folder = held.enter_context(
                    self._held(start.split("/") if start else [])
                )
            except (FileNotFoundError, NotADirectoryError, LinkInTheWayError):
                return []
            self._list_below(folder, f"{start}/" if start else "", prefix, objects)
        return sorted(objects, key=attrgetter("key"))

    def holds(self, key: str) -> bool:
        """Whether an object is at the key: a file, reached through no link."""
        try:
            with self._opened(key):
                return True
        except ObjectNotFoundError:
            return False

    def kind_at(self, key: str) -> int | None:
        """What is at the key itself, as `kind_of` tells it, or None where nothing is.

        A name on the way that is a file raises `NotADirectoryError`, and one
        that is a link `LinkInTheWayError`.
        """
        try:
            with self._folder_of(key) as (folder, name):
                return kind_of(name, folder)
        except FileNotFoundError:
            return None

    def _list_below(
        self,
        folder: int,
        keys_begin: str,
        prefix: str,
        objects: MutableSequence[StoredObject],
    ) -> None:
        folders = []
        with os.scandir(folder) as entries:
            for entry in entries:
                if entry.is_dir(follow_symlinks=False):
                    folders.append(entry.name)
                    continue
                key = keys_begin + entry.name
                if not (is_valid_key(key) and key.startswith(prefix)):
                    continue
                try:
                    status = os.stat(entry.name, dir_fd=folder, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if stat.S_ISREG(status.st_mode):
                    modified = datetime.fromtimestamp(status.st_mtime, UTC)
                    objects.append(StoredObject(key, status.st_size, modified))
        for name in folders:
            try:
                below = os.open(name, FOLDER | NO_LINK, dir_fd=folder)
            except OSError as error:
                if error.errno in NO_FILE_THERE:
                    continue
                raise
            try:
                self._list_below(below, f"{keys_begin}{name}/", prefix, objects)
            finally:
                os.close(below)

    @contextmanager
    def _opened(self, key: str) -> Iterator[int]:
        """The object at a key, open to be read: a file, reached through no link."""
        nothing_there = ObjectNotFoundError(f"No object at {key!r}")
        try:
            with self._folder_of(key) as (folder, name):
                file = os.open(name, TO_READ | NO_LINK, dir_fd=folder)
        except LinkInTheWayError as error:
            raise nothing_there from error
        except OSError as error:
            if error.errno in NO_FILE_THERE:
                raise nothing_there from error
            raise
        try:
            if not stat.S_ISREG(os.fstat(file).st_mode):
                raise nothing_there
            yield file
        finally:
            os.close(file)

    @contextmanager
    def _folder_of_an_object(self, key: str) -> Iterator[tuple[int, str]]:
        """The folder of a key that is to be there already, held open, and the name of the key in it."""
        try:
            with self._folder_of(key) as held:
                yield held
        except (FileNotFoundError, NotADirectoryError) as error:
            raise ObjectNotFoundError(f"No object at {key!r}") from error

    @contextmanager
    def _folder_of(self, key: str, make: bool = False) -> Iterator[tuple[int, str]]:
        """The folder a key lies in, held open, and the name of the key in it.

        With `make`, the folders on the way that are not there are made.
        """
        validate_key(key)
        *folders, name = key.split("/")
        with self._held(folders, make) as folder:
            yield folder, name

    @contextmanager
    def _held(self, folders: Sequence[str], make: bool = False) -> Iterator[int]:
        if make:
            self._root.mkdir(parents=True, exist_ok=True)
        held = os.open(self._root, FOLDER)
        try:
            for depth, name in enumerate(folders):
                below = self._below(held, name, "/".join(folders[: depth + 1]), make)
                os.close(held)
                held = below
            yield held
        finally:
            os.close(held)

    def _below(self, held: int, name: str, path: str, make: bool) -> int:
        try:
            return os.open(name, FOLDER | NO_LINK, dir_fd=held)
        except FileNotFoundError:
            if not make:
                raise
        except OSError as error:
            if error.errno in NO_FOLDER_THERE and kind_of(name, held) == stat.S_IFLNK:
                raise LinkInTheWayError(
                    f"{path!r} is a link, and this storage follows none"
                ) from error
            raise
        with suppress(FileExistsError):
            os.mkdir(name, dir_fd=held)
        return self._below(held, name, path, make=False)

    @contextmanager
    def _staged_write(
        self,
        key: str,
        publish: Callable[[Path, str, int], object] = moved_to,
        before_it_appears: Callable[[], object] = nothing,
    ) -> Iterator[BinaryIO]:
        validate_key(key)
        self._staging.mkdir(parents=True, exist_ok=True)
        staged_path = self._staging / uuid.uuid4().hex
        try:
            with staged_path.open("xb") as staged:
                yield staged
                staged.flush()
                os.fsync(staged.fileno())
            before_it_appears()
            with self._folder_of(key, make=True) as (folder, name):
                publish(staged_path, name, folder)
        finally:
            staged_path.unlink(missing_ok=True)


@dataclass(frozen=True)
class MountWithoutLinks(MountedVolumeStorage):
    """A mounted Modal Volume whose files are reached through no link.

    It is `MountedVolumeStorage` with a `FolderWithoutLinks` for its files, and
    asks that folder what is at a key where the other looks at the path.
    """

    files: FolderWithoutLinks

    def delete(self, key: str) -> None:
        validate_key(key)
        with suppress(NotADirectoryError):
            if self.files.kind_at(key) == stat.S_IFLNK:
                self.files.delete(key)
                self._commit()
        super().delete(key)

    def _is_on_the_mount(self, key: str) -> bool:
        validate_key(key)
        if not self.files.holds(key):
            self._reload()
        return self.files.holds(key)

    def _has_file_where_one_can_be(self, key: str) -> bool:
        try:
            kind = self.files.kind_at(key)
        except NotADirectoryError:
            reason = "it lies below one of them"
        else:
            if kind != stat.S_IFDIR:
                return kind == stat.S_IFREG
            reason = "it is the start of some of them"
        raise ModalStorageError(BESIDE_THE_OTHER_KEYS.format(key=key, reason=reason))
