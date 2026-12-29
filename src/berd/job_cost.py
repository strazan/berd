from dataclasses import dataclass, replace
from datetime import UTC, datetime
from functools import partial

import modal
from modal.exception import NotFoundError

from berd.backends.job_count import CountNotReadError, Kept
from berd.backends.modal_registers import counts_of
from berd.core.job import RUNNING, JobState, JobStatus
from berd.core.modal_storage import LINKS_APP, ModalVolumeStorage
from berd.core.storage import Storage
from berd.core.time_limit import TookTooLongError, within

COUNT_SECONDS = 10.0
SPENT = "spent"


@dataclass(frozen=True)
class Counted:
    cost: float
    at: str
    final: bool


def kept_count(job_id: str) -> str | None:
    try:
        return modal.Dict.from_name(counts_of(LINKS_APP)).get(job_id)
    except NotFoundError:
        return None


def counted(storage: Storage, job_id: str, state: JobState) -> Counted | None:
    if not isinstance(storage, ModalVolumeStorage) or state not in RUNNING:
        return None
    try:
        text = within(COUNT_SECONDS, partial(kept_count, job_id))
        kept = None if text is None else Kept.from_json(text)
    except (TookTooLongError, CountNotReadError, modal.exception.Error):
        return None
    if kept is None:
        return None
    at = datetime.fromtimestamp(kept.at, UTC)
    return Counted(round(kept.meter[SPENT], 4), at.isoformat(timespec="seconds"), False)


def with_its_count(storage: Storage, job_id: str, status: JobStatus) -> JobStatus:
    found = counted(storage, job_id, status.state)
    if found is None:
        return status
    return replace(
        status,
        counted_cost=found.cost,
        counted_at=found.at,
        counted_final=found.final,
    )
