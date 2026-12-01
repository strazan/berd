import hashlib
import hmac
import io
import re
import secrets
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import cache, partial
from operator import attrgetter
from pathlib import Path
from typing import IO, Protocol

import modal
from modal.config import config
from modal.exception import AuthError, ConflictError, InvalidError, NotFoundError
from modal.volume import FileEntry, FileEntryType, VolumeUploadContextManager2

from berd.core.local_storage import (
    STAGING_DIRECTORY,
    LocalFolderStorage,
    nothing,
)
from berd.core.modal_sign_in import not_signed_in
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
from berd.core.time_limit import Moving, TookTooLongError, within

VOLUME_NAME = re.compile(r"[A-Za-z0-9._-]{1,64}")
VOLUME_VERSION = 2
# The Modal app that `berd deploy` puts into the workspace, and its function that
# serves links. Modal has no address for one file of a Volume.
LINKS_APP = "berd"
LINKS_FUNCTION = "links"
MAX_LINK_HOURS = 24
# Where the Dict of a Volume keeps the key that signs its links. Not a storage key,
# so no object can take its place.
SIGNING_KEY = ".key-that-signs-links"
SIGNING_KEY_BYTES = 32
NOTHING_THERE = (FileNotFoundError, NotFoundError)
ANSWER_SECONDS = 60.0
SECOND_TRY_SECONDS = 10.0
BYTES_FOR_A_SECOND_MORE = 1024 * 1024
BESIDE_THE_OTHER_KEYS = "{key!r} cannot be an object beside the other keys: {reason}"


class ModalStorageError(OSError):
    pass


class NoLinkError(ModalStorageError):
    pass


class NoFileCanBeThereError(ModalStorageError):
    """The key can be no file of the Volume: something that is no file stands at it or on the way to it."""


class NoAnswerError(ModalStorageError):
    pass


class LinkLifetimeError(ModalStorageError, ValueError):
    pass


class LeftBehindError(Exception):
    pass


class EndedByItsCaller(BaseException):
    """Carries the error that ended a read out of the Modal client.

    The client tries a block of a file five times before it passes on an
    `Exception`, and reads the block again each time. It passes on at once
    what is not one.
    """

    def __init__(self, error: Exception) -> None:
        super().__init__(error)
        self.error = error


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
        raise ModalStorageError(not_signed_in(error)) from error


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
        raise NoFileCanBeThereError(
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
            "Deploy it: berd deploy"
        )
    return address.rstrip("/")


class StillReadByAnUpload(io.BytesIO):
    def close(self) -> None:
        with suppress(BufferError):
            super().close()


def upload(
    volume: modal.Volume,
    source: IO[bytes] | Path,
    path: str,
    moved: Callable[..., object],
) -> None:
    with VolumeUploadContextManager2(
        volume.object_id, volume.client, progress_cb=moved, force=True
    ) as batch:
        batch.put_file(source, path)


def through_a_new_connection(volume: modal.Volume) -> modal.Volume:
    token_id, token_secret = config.get("token_id"), config.get("token_secret")
    if not (token_id and token_secret):
        return volume
    client = modal.Client.from_credentials(token_id, token_secret)
    return modal.Volume.from_id(volume.object_id, client=client).hydrate()


def first_to_come_back(
    tries: Sequence[Callable[[Callable[..., object]], object]],
    moving: Moving,
    silent_seconds: float,
) -> None:
    """Runs the first try, and the next one beside it once nothing moved for a while.

    Comes back when one try has. A try that fails does not end the others. A try
    is stopped the next time it reports that bytes moved when another has come
    back, or when an earlier try has moved again.
    """
    came_back = threading.Event()
    something_ended = threading.Event()
    failed: dict[int, BaseException] = {}
    not_needed: set[int] = set()
    started = 0

    def run(index: int) -> None:
        def moved(*arguments: object, **named: object) -> None:
            if came_back.is_set() or index in not_needed:
                raise LeftBehindError
            not_needed.update(range(index + 1, started))
            moving(*arguments, **named)

        try:
            tries[index](moved)
        except BaseException as error:
            failed[index] = error
        else:
            came_back.set()
        something_ended.set()

    while not came_back.is_set():
        something_ended.clear()
        if came_back.is_set():
            break
        if len(failed) == started > 0:
            raise failed[0]
        silent_for = time.monotonic() - moving.moved_at
        if started == 0 or (started < len(tries) and silent_for >= silent_seconds):
            threading.Thread(target=run, args=(started,), daemon=True).start()
            started += 1
        elif started < len(tries):
            something_ended.wait(silent_seconds - silent_for)
        else:
            something_ended.wait()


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
        self._upload(key, StillReadByAnUpload(data))

    def put_all(self, objects: Mapping[str, bytes]) -> None:
        for key in objects:
            validate_key(key)
        for key, data in objects.items():
            self.put(key, data)

    def create(self, key: str, data: bytes) -> None:
        """Creates the object, or raises `ObjectExistsError` where one is.

        The Dict of the Volume decides, and what it decided stands whatever
        is in the Volume. Where the key can be no file, because a folder or
        something else that is no file stands at it, the object is held by
        the Dict alone, as every created object is until its file is written.
        It is read from there, and no listing shows it.
        """
        validate_key(key)
        self._volume_to_write()
        exists = ObjectExistsError(f"There is already an object at {key!r}")
        with suppress(NoFileCanBeThereError):
            if self._has_file_where_one_can_be(key):
                raise exists
        if not self._decide(key, data):
            raise exists
        with suppress(NoFileCanBeThereError):
            self._upload(key, StillReadByAnUpload(data))

    def put_file(self, key: str, source: Path) -> None:
        validate_key(key)
        # By its path: an upload of an open file of 100 MiB never ended (modal 1.6.4).
        self._upload(key, source)

    def get(self, key: str) -> bytes:
        validate_key(key)
        try:
            with reading(key):
                return self._read(key, io.BytesIO()).getvalue()
        except ObjectNotFoundError:
            return self._created(key)

    def get_file(
        self,
        key: str,
        destination: Path,
        arrived: Callable[[int], object] = counted_by_nobody,
    ) -> None:
        validate_key(key)
        staged = destination.with_name(f"{destination.name}.{uuid.uuid4().hex}.part")
        try:
            with staged.open("wb") as file:
                try:
                    with reading(key):
                        self._read(key, file, arrived)
                except ObjectNotFoundError:
                    arrived(file.write(self._created(key)))
            staged.replace(destination)
        finally:
            staged.unlink(missing_ok=True)

    def rename(self, source: str, destination: str) -> None:
        validate_key(source)
        validate_key(destination)
        if source == destination:
            self._require(source)
            return
        try:
            self.copy(source, destination)
        except ObjectNotFoundError:
            self.put(destination, self._created(source))
        else:
            self._remove(source)
        self._forget(source)

    def copy(self, source: str, destination: str) -> None:
        """Copies a file inside the Volume. Modal makes the copy, and no byte of
        it passes through the caller."""
        validate_key(source)
        validate_key(destination)
        # Modal copies into a folder, as cp does, so the destination must not be one.
        self._has_file_where_one_can_be(destination)
        with reading(source):
            self._ask(
                f"{source!r} was copied to {destination!r} in",
                partial(self._volume.copy_files, [source], destination),
            )

    def delete(self, key: str) -> None:
        validate_key(key)
        self._require(key)
        self._remove(key)
        self._forget(key)

    def remove_staged(self, folder: str) -> None:
        """Removes what was written aside in a folder and never moved to a key.

        A container that mounts a folder stages its writes in the `.staging` of
        that folder. One that is stopped between the two commits of a write
        leaves its file there, where no listing shows it.
        """
        validate_key(folder)
        staged = f"{folder}/{STAGING_DIRECTORY}"
        with asking_modal(), suppress(*NOTHING_THERE):
            self._ask(
                f"{staged!r} was removed from",
                partial(self._volume.remove_file, staged, recursive=True),
            )

    def remove_folder(self, folder: str) -> None:
        """Removes a folder whole: its objects, and what no listing shows.

        No listing shows what was written aside there, an empty folder, or an
        entry that is neither a file nor a folder. Modal removes such an entry
        only with the folder it lies in, and leaves what a link names.
        """
        validate_key(folder)
        with asking_modal(), suppress(*NOTHING_THERE):
            self._ask(
                f"{folder!r} was removed from",
                partial(self._volume.remove_file, folder, recursive=True),
            )

    def link(self, key: str, expires_in: timedelta) -> str:
        validate_key(key)
        validate_link_lifetime(expires_in)
        if expires_in > timedelta(hours=MAX_LINK_HOURS):
            raise LinkLifetimeError(
                f"A link has a lifetime of at most {MAX_LINK_HOURS} hours, "
                f"not {expires_in}"
            )
        self._require(key)
        address = self._ask(
            "the address of a link was looked up for", partial(links_address, LINKS_APP)
        )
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
                entries = self._listed(
                    f"the objects under {prefix!r} were listed in", folder, True
                )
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
                return self._ask("a write looked up", volume.hydrate)
        except InvalidError as error:
            raise ModalStorageError(
                f"Modal has no Volume {self.volume!r} that this storage can write to: "
                f"{error}"
            ) from error

    def _ask[Answer](
        self,
        what: str,
        work: Callable[[], Answer],
        moving: Moving | None = None,
        more_seconds: float = 0,
    ) -> Answer:
        seconds = ANSWER_SECONDS + more_seconds
        try:
            return within(seconds, work, moving=moving)
        except TookTooLongError as error:
            raise NoAnswerError(
                f"Modal did not answer within {seconds:g} seconds when {what} the "
                f"Volume {self.volume}. Try again."
            ) from error

    def _upload(self, key: str, source: StillReadByAnUpload | Path) -> None:
        volume = self._volume_to_write()
        if isinstance(source, Path):
            size = source.stat().st_size
        else:
            size = source.getbuffer().nbytes
        more_seconds = size // BYTES_FOR_A_SECOND_MORE
        moving = Moving()

        def again(moved: Callable[..., object]) -> None:
            same = source
            if isinstance(source, StillReadByAnUpload):
                same = StillReadByAnUpload(source.getvalue())
            upload(through_a_new_connection(volume), same, f"/{key}", moved)

        tries = [partial(upload, volume, source, f"/{key}"), again]
        with writing(key):
            self._ask(
                f"{key!r} was written to",
                partial(
                    first_to_come_back,
                    tries,
                    moving,
                    SECOND_TRY_SECONDS + more_seconds,
                ),
                moving,
                more_seconds,
            )

    def _read[File: IO[bytes]](
        self,
        key: str,
        file: File,
        arrived: Callable[[int], object] = counted_by_nobody,
    ) -> File:
        moving = Moving()

        def moved(advance: int = 0, **_: object) -> None:
            moving()
            try:
                arrived(advance)
            except Exception as error:
                raise EndedByItsCaller(error) from error

        try:
            self._ask(
                f"{key!r} was read from",
                partial(self._volume.read_file_into_fileobj, key, file, moved),
                moving,
            )
        except EndedByItsCaller as ended:
            error = ended.error
        else:
            return file
        raise error

    def _listed(
        self, what: str, folder: str, recursive: bool = False
    ) -> Sequence[FileEntry]:
        return self._ask(
            what, partial(self._volume.listdir, f"/{folder}", recursive=recursive)
        )

    def _remove(self, key: str) -> None:
        with asking_modal(), suppress(*NOTHING_THERE):
            self._ask(
                f"{key!r} was removed from", partial(self._volume.remove_file, key)
            )

    def _found(self, key: str) -> FileEntryType | None:
        try:
            entries = self._listed(f"{key!r} was looked for in", key)
        except NOTHING_THERE:
            return None
        if any(entry.path == key for entry in entries):
            return FileEntryType.FILE
        return FileEntryType.DIRECTORY

    def _has_file_where_one_can_be(self, key: str) -> bool:
        with writing(key):
            found = self._found(key)
        if found is FileEntryType.DIRECTORY:
            raise NoFileCanBeThereError(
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
        decides = created_in(self.volume, create=True)
        with asking_modal():
            return self._ask(
                f"{key!r} was created in",
                partial(decides.put, key, data, skip_if_exists=True),
            )

    def _signing_key(self) -> bytes:
        def kept_key() -> bytes:
            kept = created_in(self.volume, create=True)
            fresh = secrets.token_bytes(SIGNING_KEY_BYTES)
            kept.put(SIGNING_KEY, fresh, skip_if_exists=True)
            return kept.get(SIGNING_KEY)

        with asking_modal():
            return self._ask("a link was signed for", kept_key)

    def _created(self, key: str) -> bytes:
        created = created_in(self.volume, create=False)
        with reading(key):
            data = self._ask(f"{key!r} was read from", partial(created.get, key))
        if data is None:
            raise ObjectNotFoundError(f"No object at {key!r}")
        return data

    def _forget(self, key: str) -> None:
        created = created_in(self.volume, create=False)
        with asking_modal(), suppress(NotFoundError):
            self._ask(f"{key!r} was removed from", partial(created.pop, key, None))


def mount_folder(volume: str) -> str:
    return f"/mnt/modal-volume-{volume}"


def volumes_to_mount(storage: object) -> dict[str, modal.Volume]:
    if isinstance(storage, ModalVolumeStorage):
        return {
            mount_folder(storage.volume): volume_named(storage.volume, create=False)
        }
    return {}


def folder_to_mount(storage: object, folder: str) -> dict[str, modal.Volume]:
    """One folder of the Volume of a storage, mounted where its keys lie.

    The folder is mounted at its place under the folder the whole Volume would
    be mounted at, so a key below it is the same path either way. The rest of
    the Volume is not there. Modal mounts a Volume once in a container, so it
    is one folder and not several.
    """
    if not isinstance(storage, ModalVolumeStorage):
        return {}
    volume = volume_named(storage.volume, create=False)
    place = f"{mount_folder(storage.volume)}/{folder}"
    return {place: volume.with_mount_options(sub_path=f"/{folder}")}


def remove_staged(storage: object, folder: str) -> None:
    """Removes what was written aside in a folder of a Modal Volume and never
    moved to a key. Another storage stages nothing in a folder of its own."""
    if isinstance(storage, MountedVolumeStorage):
        storage = storage.through_modal
    if isinstance(storage, ModalVolumeStorage):
        storage.remove_staged(folder)


def remove_folder(storage: object, folder: str) -> None:
    """Removes a folder of a Modal Volume whole, with what no listing of it
    shows. Another storage holds nothing but the objects it lists."""
    if isinstance(storage, ModalVolumeStorage):
        storage.remove_folder(folder)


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
        self._put_whole(key, data)

    def put_all(self, objects: Mapping[str, bytes]) -> None:
        """Stores several objects with two commits for all of them."""
        for key in objects:
            self._has_file_where_one_can_be(key)
        before_they_appear = self._commit if any(objects.values()) else nothing
        self.files.put_all(objects, before_they_appear=before_they_appear)
        self._commit()

    def create(self, key: str, data: bytes) -> None:
        validate_key(key)
        self._reload()
        if self._has_file_where_one_can_be(key) or not self.through_modal._decide(
            key, data
        ):
            raise ObjectExistsError(f"There is already an object at {key!r}")
        self._put_whole(key, data)

    def put_file(self, key: str, source: Path) -> None:
        self._has_file_where_one_can_be(key)
        self.files.put_file(key, source, before_it_appears=self._commit)
        self._commit()

    def get(self, key: str) -> bytes:
        if self._is_on_the_mount(key):
            return self.files.get(key)
        return self.through_modal._created(key)

    def get_file(
        self,
        key: str,
        destination: Path,
        arrived: Callable[[int], object] = counted_by_nobody,
    ) -> None:
        if self._is_on_the_mount(key):
            self.files.get_file(key, destination, arrived)
        else:
            arrived(destination.write_bytes(self.through_modal._created(key)))

    def rename(self, source: str, destination: str) -> None:
        validate_key(source)
        self._has_file_where_one_can_be(destination)
        if self._is_on_the_mount(source):
            self.files.rename(source, destination)
        else:
            created = self.through_modal._created(source)
            self.files.put(destination, created, before_it_appears=self._commit)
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

    def _put_whole(self, key: str, data: bytes) -> None:
        self.files.put(key, data, before_it_appears=self._commit if data else nothing)
        self._commit()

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
    writes_below: str = ""

    def put(self, key: str, data: bytes) -> None:
        self._may_write(key)
        file_where_one_can_be(self.files.root, key)
        before_it_appears = self.volume.commit if data else nothing
        self.files.put(key, data, before_it_appears=before_it_appears)
        self.volume.commit()

    def put_all(self, objects: Mapping[str, bytes]) -> None:
        """Stores several objects with two commits for all of them."""
        for key in objects:
            self._may_write(key)
            file_where_one_can_be(self.files.root, key)
        before_they_appear = self.volume.commit if any(objects.values()) else nothing
        self.files.put_all(objects, before_they_appear=before_they_appear)
        self.volume.commit()

    def create(self, key: str, data: bytes) -> None:
        validate_key(key)
        raise ModalStorageError(
            f"{key!r} cannot be created from here: which of several creates wins is "
            "decided by the Dict of the Volume, and this container reaches only the "
            "folder the Volume is mounted at."
        )

    def put_file(self, key: str, source: Path) -> None:
        self._may_write(key)
        file_where_one_can_be(self.files.root, key)
        self.files.put_file(key, source, before_it_appears=self.volume.commit)
        self.volume.commit()

    def get(self, key: str) -> bytes:
        self._reload_unless_there(key)
        return self.files.get(key)

    def get_file(
        self,
        key: str,
        destination: Path,
        arrived: Callable[[int], object] = counted_by_nobody,
    ) -> None:
        self._reload_unless_there(key)
        self.files.get_file(key, destination, arrived)

    def rename(self, source: str, destination: str) -> None:
        self._may_write(source)
        self._may_write(destination)
        file_where_one_can_be(self.files.root, destination)
        self._reload_unless_there(source)
        self.files.rename(source, destination)
        if source != destination:
            self.volume.commit()

    def delete(self, key: str) -> None:
        self._may_write(key)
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

    def _may_write(self, key: str) -> None:
        validate_key(key)
        if self.writes_below and not key.startswith(f"{self.writes_below}/"):
            raise ModalStorageError(
                f"{key!r} cannot be written from here: this container may write "
                f"below {self.writes_below!r} only."
            )
