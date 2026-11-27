import hashlib
import hmac
import io
import re
import secrets
import time
import uuid
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import cache
from operator import attrgetter
from pathlib import Path
from typing import IO, Protocol

import modal
from modal.exception import AuthError, ConflictError, InvalidError, NotFoundError
from modal.volume import FileEntryType

from blendercloud.core.local_storage import LocalFolderStorage
from blendercloud.core.storage import (
    ObjectExistsError,
    ObjectNotFoundError,
    StoredObject,
    is_valid_key,
    validate_key,
    validate_link_lifetime,
    validate_prefix,
)

VOLUME_NAME = re.compile(r"[A-Za-z0-9._-]{1,64}")
VOLUME_VERSION = 2
# The Modal app that `bcloud deploy` puts into the workspace, and its function that
# serves links. Modal has no address for one file of a Volume.
LINKS_APP = "blendercloud"
LINKS_FUNCTION = "links"
MAX_LINK_HOURS = 24
# Where the Dict of a Volume keeps the key that signs its links. Not a storage key,
# so no object can take its place.
SIGNING_KEY = ".key-that-signs-links"
SIGNING_KEY_BYTES = 32
NOTHING_THERE = (FileNotFoundError, NotFoundError)
BESIDE_THE_OTHER_KEYS = "{key!r} cannot be an object beside the other keys: {reason}"


class ModalStorageError(OSError):
    pass


class NoLinkError(ModalStorageError):
    pass


class LinkLifetimeError(ModalStorageError, ValueError):
    pass


@cache
def volume_named(name: str, create: bool) -> modal.Volume:
    return modal.Volume.from_name(
        name, create_if_missing=create, version=VOLUME_VERSION if create else None
    )


# A Volume cannot write a file only where there is none: of several writers at once,
# several succeed. A Dict can, so the Dict with the name of the Volume decides who
# creates an object, and keeps what was created until the file is in the Volume.
@cache
def created_in(name: str, create: bool) -> modal.Dict:
    return modal.Dict.from_name(name, create_if_missing=create)


def signature(signing_key: bytes, volume: str, key: str, expires: int) -> str:
    signed = f"{volume}\n{key}\n{expires}".encode()
    return hmac.new(signing_key, signed, hashlib.sha256).hexdigest()


@contextmanager
def asking_modal() -> Iterator[None]:
    try:
        yield
    except AuthError as error:
        reason = str(error).rstrip(".")
        raise ModalStorageError(
            f"Modal did not accept the request: {reason}. A storage in a Modal Volume "
            "needs a token of Modal: set MODAL_TOKEN_ID and MODAL_TOKEN_SECRET, "
            "or run `modal token new`."
        ) from error


@contextmanager
def reading(key: str) -> Iterator[None]:
    try:
        with asking_modal():
            yield
    except (*NOTHING_THERE, ConflictError) as error:
        raise ObjectNotFoundError(f"No object at {key!r}") from error


@contextmanager
def writing(key: str) -> Iterator[None]:
    try:
        with asking_modal():
            yield
    except ConflictError as error:
        raise ModalStorageError(
            BESIDE_THE_OTHER_KEYS.format(key=key, reason=error)
        ) from error


@cache
def links_address(app: str) -> str:
    try:
        with asking_modal():
            address = modal.Function.from_name(app, LINKS_FUNCTION).get_web_url()
    except NotFoundError:
        address = None
    if not address:
        raise NoLinkError(
            f"The Modal app {app} serves the links of a storage in a Modal Volume, "
            "and this workspace has no such app, or one from before it served links. "
            "Deploy it: bcloud deploy"
        )
    return address.rstrip("/")


@dataclass(frozen=True)
class ModalVolumeStorage:
    volume: str

    def __post_init__(self) -> None:
        if VOLUME_NAME.fullmatch(self.volume) is None:
            raise ModalStorageError(
                f"{self.volume!r} is not the name of a Modal Volume: 1 to 64 letters, "
                "digits, dots, dashes and underscores."
            )

    def put(self, key: str, data: bytes) -> None:
        validate_key(key)
        self._upload(key, io.BytesIO(data))

    def create(self, key: str, data: bytes) -> None:
        validate_key(key)
        self._volume_to_write()
        if self._has_file_where_one_can_be(key) or not self._decide(key, data):
            raise ObjectExistsError(f"There is already an object at {key!r}")
        self._upload(key, io.BytesIO(data))

    def put_file(self, key: str, source: Path) -> None:
        validate_key(key)
        # By its path: an upload of an open file of 100 MiB never ended (modal 1.6.4).
        self._upload(key, source)

    def get(self, key: str) -> bytes:
        validate_key(key)
        try:
            with reading(key):
                return b"".join(self._volume.read_file(key))
        except ObjectNotFoundError:
            return self._created(key)

    def get_file(self, key: str, destination: Path) -> None:
        validate_key(key)
        staged = destination.with_name(f"{destination.name}.{uuid.uuid4().hex}.part")
        try:
            with staged.open("wb") as file:
                try:
                    with reading(key):
                        self._volume.read_file_into_fileobj(key, file)
                except ObjectNotFoundError:
                    file.write(self._created(key))
            staged.replace(destination)
        finally:
            staged.unlink(missing_ok=True)

    def rename(self, source: str, destination: str) -> None:
        validate_key(source)
        validate_key(destination)
        if source == destination:
            self._require(source)
            return
        # Modal copies into a folder, as cp does, so the destination must not be one.
        self._has_file_where_one_can_be(destination)
        try:
            with reading(source):
                self._volume.copy_files([source], destination)
        except ObjectNotFoundError:
            self.put(destination, self._created(source))
        else:
            with asking_modal(), suppress(*NOTHING_THERE):
                self._volume.remove_file(source)
        self._forget(source)

    def delete(self, key: str) -> None:
        validate_key(key)
        self._require(key)
        with asking_modal(), suppress(*NOTHING_THERE):
            self._volume.remove_file(key)
        self._forget(key)

    def link(self, key: str, expires_in: timedelta) -> str:
        validate_key(key)
        validate_link_lifetime(expires_in)
        if expires_in > timedelta(hours=MAX_LINK_HOURS):
            raise LinkLifetimeError(
                f"A link has a lifetime of at most {MAX_LINK_HOURS} hours, "
                f"not {expires_in}"
            )
        self._require(key)
        address = links_address(LINKS_APP)
        expires = int(time.time() + expires_in.total_seconds()) + 1
        signed = signature(self._signing_key(), self.volume, key, expires)
        return f"{address}/{self.volume}/{key}?expires={expires}&signature={signed}"

    def opens(self, key: str, expires: int, given: str) -> bool:
        """Whether `link` of this storage gave this signature for this key and expiry."""
        validate_key(key)
        try:
            with asking_modal():
                signing_key = created_in(self.volume, create=False).get(SIGNING_KEY)
        except NotFoundError:
            return False
        if signing_key is None:
            return False
        expected = signature(signing_key, self.volume, key, expires)
        return hmac.compare_digest(expected.encode(), given.encode())

    def size(self, key: str) -> int:
        validate_key(key)
        try:
            with reading(key):
                entries = self._volume.listdir(f"/{key}")
        except ObjectNotFoundError:
            entries = []
        for entry in entries:
            if entry.path == key:
                return entry.size
        return len(self._created(key))

    def pieces(self, key: str) -> Iterator[bytes]:
        """The object from its start, piece by piece, without holding all of it."""
        validate_key(key)
        try:
            with reading(key):
                yield from self._volume.read_file(key)
        except ObjectNotFoundError:
            yield self._created(key)

    def list(self, prefix: str = "") -> Sequence[StoredObject]:
        validate_prefix(prefix)
        folder = prefix.rpartition("/")[0]
        try:
            with reading(folder):
                entries = self._volume.listdir(f"/{folder}", recursive=True)
        except ObjectNotFoundError:
            return []
        objects = [
            StoredObject(
                key=entry.path,
                size=entry.size,
                modified=datetime.fromtimestamp(entry.mtime, UTC),
            )
            for entry in entries
            if entry.type is FileEntryType.FILE
            and is_valid_key(entry.path)
            and entry.path.startswith(prefix)
        ]
        return sorted(objects, key=attrgetter("key"))

    @property
    def _volume(self) -> modal.Volume:
        return volume_named(self.volume, create=False)

    def _volume_to_write(self) -> modal.Volume:
        volume = volume_named(self.volume, create=True)
        try:
            with asking_modal():
                return volume.hydrate()
        except InvalidError as error:
            raise ModalStorageError(
                f"Modal has no Volume {self.volume!r} that this storage can write to: "
                f"{error}"
            ) from error

    def _upload(self, key: str, source: IO[bytes] | Path) -> None:
        volume = self._volume_to_write()
        with writing(key), volume.batch_upload(force=True) as batch:
            batch.put_file(source, f"/{key}")

    def _found(self, key: str) -> FileEntryType | None:
        try:
            entries = self._volume.listdir(f"/{key}")
        except NOTHING_THERE:
            return None
        if any(entry.path == key for entry in entries):
            return FileEntryType.FILE
        return FileEntryType.DIRECTORY

    def _has_file_where_one_can_be(self, key: str) -> bool:
        with writing(key):
            found = self._found(key)
        if found is FileEntryType.DIRECTORY:
            raise ModalStorageError(
                BESIDE_THE_OTHER_KEYS.format(
                    key=key, reason="it is the start of some of them"
                )
            )
        return found is FileEntryType.FILE

    def _require(self, key: str) -> None:
        with reading(key):
            found = self._found(key)
        if found is not FileEntryType.FILE:
            self._created(key)

    def _decide(self, key: str, data: bytes) -> bool:
        with asking_modal():
            return created_in(self.volume, create=True).put(
                key, data, skip_if_exists=True
            )

    def _signing_key(self) -> bytes:
        with asking_modal():
            kept = created_in(self.volume, create=True)
            fresh = secrets.token_bytes(SIGNING_KEY_BYTES)
            kept.put(SIGNING_KEY, fresh, skip_if_exists=True)
            return kept.get(SIGNING_KEY)

    def _created(self, key: str) -> bytes:
        with reading(key):
            data = created_in(self.volume, create=False).get(key)
        if data is None:
            raise ObjectNotFoundError(f"No object at {key!r}")
        return data

    def _forget(self, key: str) -> None:
        with asking_modal(), suppress(NotFoundError):
            created_in(self.volume, create=False).pop(key, None)


def mount_folder(volume: str) -> str:
    return f"/mnt/modal-volume-{volume}"


def volumes_to_mount(storage: object) -> dict[str, modal.Volume]:
    if isinstance(storage, ModalVolumeStorage):
        return {
            mount_folder(storage.volume): volume_named(storage.volume, create=False)
        }
    return {}


def volume_to_hand_on(storage: object) -> modal.Volume | None:
    """The Volume of a storage, looked up, so that it can be an argument of a call.

    A container that may ask Modal nothing else can still commit and reload the
    Volume it mounts, through the Volume it was handed.
    """
    if isinstance(storage, ModalVolumeStorage):
        with asking_modal():
            return volume_named(storage.volume, create=False).hydrate()
    return None


def file_where_one_can_be(root: Path, key: str) -> bool:
    validate_key(key)
    path = root / key
    if path.is_dir():
        reason = "it is the start of some of them"
    elif any(parent.is_file() for parent in path.parents):
        reason = "it lies below one of them"
    else:
        return path.is_file()
    raise ModalStorageError(BESIDE_THE_OTHER_KEYS.format(key=key, reason=reason))


def commit(volume: str) -> None:
    volume_named(volume, create=False).commit()


def reload(volume: str) -> None:
    volume_named(volume, create=False).reload()


@dataclass(frozen=True)
class MountedVolumeStorage:
    through_modal: ModalVolumeStorage
    files: LocalFolderStorage

    def put(self, key: str, data: bytes) -> None:
        self._has_file_where_one_can_be(key)
        self.files.put(key, data)
        self._commit()

    def create(self, key: str, data: bytes) -> None:
        validate_key(key)
        self._reload()
        if self._has_file_where_one_can_be(key) or not self.through_modal._decide(
            key, data
        ):
            raise ObjectExistsError(f"There is already an object at {key!r}")
        self.files.put(key, data)
        self._commit()

    def put_file(self, key: str, source: Path) -> None:
        self._has_file_where_one_can_be(key)
        self.files.put_file(key, source)
        self._commit()

    def get(self, key: str) -> bytes:
        if self._is_on_the_mount(key):
            return self.files.get(key)
        return self.through_modal._created(key)

    def get_file(self, key: str, destination: Path) -> None:
        if self._is_on_the_mount(key):
            self.files.get_file(key, destination)
        else:
            destination.write_bytes(self.through_modal._created(key))

    def rename(self, source: str, destination: str) -> None:
        validate_key(source)
        self._has_file_where_one_can_be(destination)
        if self._is_on_the_mount(source):
            self.files.rename(source, destination)
        else:
            self.files.put(destination, self.through_modal._created(source))
        if source != destination:
            self._commit()
            self.through_modal._forget(source)

    def delete(self, key: str) -> None:
        if self._is_on_the_mount(key):
            self.files.delete(key)
            self._commit()
        else:
            self.through_modal._created(key)
        self.through_modal._forget(key)

    def link(self, key: str, expires_in: timedelta) -> str:
        return self.through_modal.link(key, expires_in)

    def list(self, prefix: str = "") -> Sequence[StoredObject]:
        validate_prefix(prefix)
        self._reload()
        return self.files.list(prefix)

    def _is_on_the_mount(self, key: str) -> bool:
        validate_key(key)
        path = self.files.root / key
        if not path.is_file():
            self._reload()
        return path.is_file()

    def _has_file_where_one_can_be(self, key: str) -> bool:
        return file_where_one_can_be(self.files.root, key)

    def _commit(self) -> None:
        commit(self.through_modal.volume)

    def _reload(self) -> None:
        reload(self.through_modal.volume)


class MountedVolume(Protocol):
    def commit(self) -> object: ...

    def reload(self) -> object: ...


@dataclass(frozen=True)
class MountOnlyStorage:
    """The files of a mounted Volume, for a container that reaches nothing else of Modal.

    It asks Modal to commit and to reload the Volume, through the Volume it was
    handed, and never for the Dict. So it has no `create` and gives no links.
    """

    volume: MountedVolume
    files: LocalFolderStorage

    def put(self, key: str, data: bytes) -> None:
        file_where_one_can_be(self.files.root, key)
        self.files.put(key, data)
        self.volume.commit()

    def create(self, key: str, data: bytes) -> None:
        validate_key(key)
        raise ModalStorageError(
            f"{key!r} cannot be created from here: which of several creates wins is "
            "decided by the Dict of the Volume, and this container reaches only the "
            "folder the Volume is mounted at."
        )

    def put_file(self, key: str, source: Path) -> None:
        file_where_one_can_be(self.files.root, key)
        self.files.put_file(key, source)
        self.volume.commit()

    def get(self, key: str) -> bytes:
        self._reload_unless_there(key)
        return self.files.get(key)

    def get_file(self, key: str, destination: Path) -> None:
        self._reload_unless_there(key)
        self.files.get_file(key, destination)

    def rename(self, source: str, destination: str) -> None:
        file_where_one_can_be(self.files.root, destination)
        self._reload_unless_there(source)
        self.files.rename(source, destination)
        if source != destination:
            self.volume.commit()

    def delete(self, key: str) -> None:
        self._reload_unless_there(key)
        self.files.delete(key)
        self.volume.commit()

    def link(self, key: str, expires_in: timedelta) -> str:
        validate_key(key)
        validate_link_lifetime(expires_in)
        raise NoLinkError(
            "This container reaches only the folder its Volume is mounted at, "
            "and links are made with the Dict of the Volume."
        )

    def list(self, prefix: str = "") -> Sequence[StoredObject]:
        validate_prefix(prefix)
        self.volume.reload()
        return self.files.list(prefix)

    def _reload_unless_there(self, key: str) -> None:
        validate_key(key)
        if not (self.files.root / key).is_file():
            self.volume.reload()
