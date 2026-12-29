from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any, Protocol

import modal
from modal.exception import (
    FunctionTimeoutError,
    InternalFailure,
    NotFoundError,
    OutputExpiredError,
    RemoteError,
)

from berd.backends.base import job_status
from berd.backends.job_count import Kept, KeptCost, cost_key
from berd.backends.job_process import (
    RESULT,
    claim,
    closed_key,
    content,
    is_cancelled,
    mark_if_cancelled,
)
from berd.backends.modal_call import call_key
from berd.backends.modal_left_aside import remove_what_workers_left_aside
from berd.core.job import RUNNING, error_key, spec_key
from berd.core.modal_storage import ModalVolumeStorage
from berd.core.storage import ObjectNotFoundError, Storage

REGISTER = "berd-jobs"
STARTING = timedelta(minutes=5)
STOPPED_ON_MODAL = (
    "The process of the job on Modal stopped before the job had ended: it was "
    "cancelled there, its app was stopped, or it ran into its time limit. "
    "Submit the snapshot again."
)
NEVER_STARTED = (
    "The job was written and no call for it was started on Modal. "
    "Submit the snapshot again."
)
CALL_IS_GONE = (
    RemoteError,
    FunctionTimeoutError,
    OutputExpiredError,
    NotFoundError,
    InternalFailure,
)


class Register(Protocol):
    def keys(self) -> Iterable[str]: ...

    def get(self, key: str) -> Storage | None: ...

    def pop(self, key: str, default: None = None) -> Storage | None: ...

    def __setitem__(self, key: str, storage: Storage) -> None: ...


class CallState(StrEnum):
    RUNNING = "running"
    GONE = "gone"
    UNKNOWN = "unknown"


class Swept(StrEnum):
    LEFT = "left"
    FORGOTTEN = "forgotten"
    STOPPED = "stopped"
    ENDED = "ended"


def register_named(name: str = REGISTER) -> Register:
    return modal.Dict.from_name(name, create_if_missing=True)


def volume_is_gone(storage: object) -> bool:
    if not isinstance(storage, ModalVolumeStorage):
        return False
    try:
        modal.Volume.from_name(storage.volume).hydrate()
    except NotFoundError:
        return True
    except Exception:
        return False
    return False


def state_of(call: Any) -> CallState:
    try:
        call.get(timeout=0)
    except TimeoutError:
        return CallState.RUNNING
    except CALL_IS_GONE:
        return CallState.GONE
    except modal.exception.Error:
        return CallState.UNKNOWN
    except Exception:
        return CallState.GONE
    return CallState.GONE


def end(storage: Storage, job_id: str, reason: str) -> Swept:
    claim(storage, job_id, RESULT)
    if is_cancelled(storage, job_id):
        mark_if_cancelled(storage, job_id)
    elif job_status(storage, job_id).state in RUNNING:
        storage.put(error_key(job_id), reason.encode())
    storage.put(closed_key(job_id), b"")
    remove_what_workers_left_aside(storage, job_id)
    return Swept.ENDED


def written(storage: Storage, job_id: str) -> datetime | None:
    key = spec_key(job_id)
    return next(
        (stored.modified for stored in storage.list(key) if stored.key == key), None
    )


def sweep_job(
    storage: Storage,
    job_id: str,
    find_call: Callable[[str], Any],
    now: datetime | None = None,
) -> Swept:
    try:
        storage.get(spec_key(job_id))
    except ObjectNotFoundError:
        return Swept.FORGOTTEN
    if content(storage, closed_key(job_id)) is not None:
        return Swept.FORGOTTEN
    call_id = content(storage, call_key(job_id))
    if is_cancelled(storage, job_id):
        mark_if_cancelled(storage, job_id)
        if call_id is not None:
            find_call(call_id.decode()).cancel()
        storage.put(closed_key(job_id), b"")
        remove_what_workers_left_aside(storage, job_id)
        return Swept.STOPPED
    if call_id is None:
        since = written(storage, job_id)
        if since is None or (now or datetime.now(UTC)) - since < STARTING:
            return Swept.LEFT
        return end(storage, job_id, NEVER_STARTED)
    if state_of(find_call(call_id.decode())) is not CallState.GONE:
        return Swept.LEFT
    return end(storage, job_id, STOPPED_ON_MODAL)


def no_counts() -> None:
    return None


def keep_the_count_that_was_left(
    storage: Storage, job_id: str, counts: Callable[[], Mapping[str, str] | None]
) -> None:
    try:
        kept = (counts() or {}).get(job_id)
        if kept is not None:
            cost = KeptCost.of(job_id, Kept.from_json(kept), final=False)
            storage.create(cost_key(job_id), cost.to_json().encode())
    except Exception:
        return


def sweep(
    register: Register,
    find_call: Callable[[str], Any] = modal.FunctionCall.from_id,
    now: datetime | None = None,
    gone: Callable[[object], bool] = volume_is_gone,
    counts: Callable[[], Mapping[str, str] | None] = no_counts,
) -> dict[str, list[str]]:
    swept: dict[str, list[str]] = {outcome.value: [] for outcome in Swept}
    for job_id in list(register.keys()):
        storage = register.get(job_id)
        try:
            outcome = sweep_job(storage, job_id, find_call, now)
        except Exception:
            outcome = Swept.FORGOTTEN if gone(storage) else Swept.LEFT
        if outcome in (Swept.ENDED, Swept.STOPPED):
            keep_the_count_that_was_left(storage, job_id, counts)
        if outcome is not Swept.LEFT:
            register.pop(job_id, None)
        swept[outcome.value].append(job_id)
    return swept
