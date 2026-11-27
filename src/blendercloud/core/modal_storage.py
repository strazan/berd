import io
import re
import uuid
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import cache
from operator import attrgetter
from pathlib import Path
from typing import IO

import modal
from modal.exception import AuthError, ConflictError, InvalidError, NotFoundError
from modal.volume import FileEntryType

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
NOTHING_THERE = (FileNotFoundError, NotFoundError)


class ModalStorageError(OSError):
    pass


class NoLinkError(ModalStorageError):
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


@contextmanager
def asking_modal() -> Iterator[None]:
    try:
        yield
    except AuthError as error:
        raise ModalStorageError(
            f"Modal did not accept the request: {error} A storage in a Modal Volume "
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
        found = self._found(key)
        if found is FileEntryType.DIRECTORY:
            raise ModalStorageError(
                f"{key!r} cannot be an object beside the other keys: "
                "it is the start of some of them"
            )
        if found is FileEntryType.FILE or not self._decide(key, data):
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
            if self._found(source) is not FileEntryType.FILE:
                self._created(source)
            return
        try:
            with reading(source):
                self._volume.copy_files([source], destination)
        except ObjectNotFoundError:
            self.put(destination, self._created(source))
        else:
            with asking_modal(), suppress(*NOTHING_THERE):
                self._volume.remove_file(source)
        with asking_modal(), suppress(NotFoundError):
            created_in(self.volume, create=False).pop(source, None)

    def link(self, key: str, expires_in: timedelta) -> str:
        validate_key(key)
        validate_link_lifetime(expires_in)
        if self._found(key) is not FileEntryType.FILE:
            self._created(key)
        raise NoLinkError(
            "A storage in a Modal Volume gives no links yet. To fetch the object: "
            f"modal volume get {self.volume} {key}"
        )

    def list(self, prefix: str = "") -> Sequence[StoredObject]:
        validate_prefix(prefix)
        folder = prefix.rpartition("/")[0]
        try:
            with asking_modal():
                entries = self._volume.listdir(f"/{folder}", recursive=True)
        except NOTHING_THERE:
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
        try:
            with (
                asking_modal(),
                self._volume_to_write().batch_upload(force=True) as batch,
            ):
                batch.put_file(source, f"/{key}")
        except ConflictError as error:
            raise ModalStorageError(
                f"{key!r} cannot be an object beside the other keys: {error}"
            ) from error

    def _found(self, key: str) -> FileEntryType | None:
        try:
            with asking_modal():
                entries = self._volume.listdir(f"/{key}")
        except NOTHING_THERE:
            return None
        if any(entry.path == key for entry in entries):
            return FileEntryType.FILE
        return FileEntryType.DIRECTORY

    def _decide(self, key: str, data: bytes) -> bool:
        with asking_modal():
            return created_in(self.volume, create=True).put(
                key, data, skip_if_exists=True
            )

    def _created(self, key: str) -> bytes:
        with reading(key):
            data = created_in(self.volume, create=False).get(key)
        if data is None:
            raise ObjectNotFoundError(f"No object at {key!r}")
        return data
