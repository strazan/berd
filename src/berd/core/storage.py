import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Protocol

SEGMENT = r"[A-Za-z0-9_-](?:[A-Za-z0-9._-]*[A-Za-z0-9_-])?"
PARTIAL_SEGMENT = r"[A-Za-z0-9_-][A-Za-z0-9._-]*"
KEY_PATTERN = re.compile(rf"{SEGMENT}(?:/{SEGMENT})*")
PREFIX_PATTERN = re.compile(rf"(?:{SEGMENT}/)*(?:{PARTIAL_SEGMENT})?")


class InvalidKeyError(ValueError):
    pass


class ObjectNotFoundError(LookupError):
    pass


class ObjectExistsError(Exception):
    pass


class LinkInTheWayError(OSError):
    """A key lies below a name that is a link, in a storage that follows no link.

    Nothing was written, moved or removed.
    """


@dataclass(frozen=True)
class StoredObject:
    key: str
    size: int
    modified: datetime | None = field(default=None, compare=False)


def counted_by_nobody(count: int) -> None:
    pass


class Storage(Protocol):
    def put(self, key: str, data: bytes) -> None: ...

    def put_all(self, objects: Mapping[str, bytes]) -> None: ...

    def create(self, key: str, data: bytes) -> None: ...

    def put_file(self, key: str, source: Path) -> None: ...

    def get(self, key: str) -> bytes: ...

    def get_file(
        self,
        key: str,
        destination: Path,
        arrived: Callable[[int], object] = counted_by_nobody,
    ) -> None:
        """Writes the object to a file.

        `arrived` is called while the bytes come, each time with how many
        have come since it was last called. An error it raises ends the read.
        """

    def rename(self, source: str, destination: str) -> None: ...

    def delete(self, key: str) -> None: ...

    def link(self, key: str, expires_in: timedelta) -> str: ...

    def list(self, prefix: str = "") -> Sequence[StoredObject]: ...


def is_valid_key(key: str) -> bool:
    return KEY_PATTERN.fullmatch(key) is not None


def validate_key(key: str) -> None:
    if not is_valid_key(key):
        raise InvalidKeyError(f"Not a storage key: {key!r}")


def validate_prefix(prefix: str) -> None:
    if PREFIX_PATTERN.fullmatch(prefix) is None:
        raise InvalidKeyError(f"Not a storage key prefix: {prefix!r}")


def validate_link_lifetime(expires_in: timedelta) -> None:
    if expires_in <= timedelta(0):
        raise ValueError(f"A link needs a positive lifetime, not {expires_in}")
