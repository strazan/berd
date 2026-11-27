from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Protocol

import modal

from blendercloud.backends.expiry import expire
from blendercloud.core.storage import Storage

STORAGES = "blendercloud-storages"
DEFAULT_KEEP_DAYS = 30


class Storages(Protocol):
    def keys(self) -> Iterable[Storage]: ...

    def get(self, key: Storage) -> float | None: ...

    def __setitem__(self, key: Storage, days: float) -> None: ...


def storages_named(name: str = STORAGES) -> Storages:
    return modal.Dict.from_name(name, create_if_missing=True)


def expire_storages(
    storages: Storages, now: datetime | None = None
) -> dict[str, list[str]]:
    expired = {}
    for storage in list(storages.keys()):
        try:
            days = storages.get(storage)
            expired[str(storage)] = expire(storage, timedelta(days=days), now)
        except Exception:
            continue
    return expired
