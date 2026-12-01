from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

import modal

from berd.backends.expiry import expire
from berd.backends.modal_log import say

STORAGES = "berd-storages"
DEFAULT_KEEP_DAYS = 30
EXPIRY_STARTED = "the expiry was last started"
BETWEEN_EXPIRIES = timedelta(days=1)


class Storages(Protocol):
    def keys(self) -> Iterable[Any]: ...

    def get(self, key: Any) -> Any: ...

    def __setitem__(self, key: Any, value: Any) -> None: ...


def storages_named(name: str = STORAGES) -> Storages:
    return modal.Dict.from_name(name, create_if_missing=True)


def expire_storages(
    storages: Storages,
    now: datetime | None = None,
    tell: Callable[[str, str], object] = say,
) -> dict[str, list[str]]:
    expired = {}
    for storage in list(storages.keys()):
        if storage == EXPIRY_STARTED:
            continue
        try:
            days = storages.get(storage)
            expired[str(storage)] = expire(storage, timedelta(days=days), now, tell)
        except Exception:
            continue
    return expired


def start_expiry_if_due(
    storages: Storages, start: Callable[[], object], now: datetime | None = None
) -> bool:
    now = now or datetime.now(UTC)
    last = storages.get(EXPIRY_STARTED)
    if isinstance(last, datetime) and now - last < BETWEEN_EXPIRIES:
        return False
    start()
    storages[EXPIRY_STARTED] = now
    return True
