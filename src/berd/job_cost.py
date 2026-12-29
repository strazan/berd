from collections.abc import Collection
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from functools import partial

import modal
from modal.exception import NotFoundError

from berd.backends.job_count import (
    COSTS,
    SPENT,
    CostNotReadError,
    CountNotReadError,
    Kept,
    KeptCost,
    cost_key,
)
from berd.backends.modal_registers import counts_of
from berd.core.job import RUNNING, JobState, JobStatus
from berd.core.modal_storage import LINKS_APP, ModalVolumeStorage
from berd.core.storage import ObjectNotFoundError, Storage
from berd.core.time_limit import TookTooLongError, within

COUNT_SECONDS = 10.0
KEPT_COST = ".json"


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


def so_far(job_id: str) -> Counted | None:
    try:
        text = within(COUNT_SECONDS, partial(kept_count, job_id))
        kept = None if text is None else Kept.from_json(text)
    except (TookTooLongError, CountNotReadError, modal.exception.Error):
        return None
    if kept is None:
        return None
    at = datetime.fromtimestamp(kept.at, UTC)
    return Counted(round(kept.meter[SPENT], 4), at.isoformat(timespec="seconds"), False)


def in_the_end(storage: Storage, job_id: str) -> Counted | None:
    try:
        kept = KeptCost.from_json(storage.get(cost_key(job_id)))
    except (ObjectNotFoundError, CostNotReadError, OSError):
        return None
    if kept.job_id != job_id:
        return None
    return Counted(round(kept.counted_cost, 4), kept.counted_at, kept.final)


def counted(storage: Storage, job_id: str, state: JobState) -> Counted | None:
    if not isinstance(storage, ModalVolumeStorage):
        return None
    if state in RUNNING:
        return so_far(job_id)
    return in_the_end(storage, job_id) or so_far(job_id)


def jobs_with_a_kept_cost(storage: Storage) -> set[str]:
    if not isinstance(storage, ModalVolumeStorage):
        return set()
    return {
        stored.key.removeprefix(COSTS).removesuffix(KEPT_COST)
        for stored in storage.list(COSTS)
        if stored.key.endswith(KEPT_COST)
    }


def counted_of_a_listed_job(
    storage: Storage, job_id: str, state: JobState, with_a_kept_cost: Collection[str]
) -> Counted | None:
    if state in RUNNING:
        return counted(storage, job_id, state)
    return in_the_end(storage, job_id) if job_id in with_a_kept_cost else None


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
