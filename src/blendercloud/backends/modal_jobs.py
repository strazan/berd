from collections.abc import Callable
from dataclasses import dataclass, field

from blendercloud.backends.job_process import closed_key, content
from blendercloud.backends.modal_sweep import Register, volume_is_gone
from blendercloud.core.job import spec_key
from blendercloud.core.local_storage import LocalFolderStorage
from blendercloud.core.modal_storage import ModalVolumeStorage
from blendercloud.core.storage import Storage
from blendercloud.core.storage_setting import MODAL_VOLUME

STOP_JOBS = "--stop-jobs"


@dataclass(frozen=True)
class Unreadable:
    storage: Storage
    reason: str


@dataclass(frozen=True)
class NotEnded:
    readable: dict[str, Storage] = field(default_factory=dict)
    unreadable: dict[str, Unreadable] = field(default_factory=dict)

    def __bool__(self) -> bool:
        return bool(self.readable or self.unreadable)

    def job_ids(self) -> list[str]:
        return [*self.readable, *self.unreadable]


def has_not_ended(storage: Storage, job_id: str) -> bool:
    if content(storage, spec_key(job_id)) is None:
        return False
    return content(storage, closed_key(job_id)) is None


def jobs_not_ended(
    register: Register, gone: Callable[[object], bool] = volume_is_gone
) -> NotEnded:
    not_ended = NotEnded()
    for job_id in sorted(register.keys()):
        storage = register.get(job_id)
        if storage is None:
            continue
        try:
            if has_not_ended(storage, job_id):
                not_ended.readable[job_id] = storage
        except Exception as error:
            if gone(storage):
                register.pop(job_id, None)
            else:
                reason = " ".join(str(error).split()) or type(error).__name__
                not_ended.unreadable[job_id] = Unreadable(storage, reason)
    return not_ended


def named(storage: Storage) -> str:
    if isinstance(storage, ModalVolumeStorage):
        return f"{MODAL_VOLUME}{storage.volume}"
    if isinstance(storage, LocalFolderStorage):
        return str(storage.root)
    return type(storage).__name__


def not_ended_on(app: str, not_ended: NotEnded) -> str:
    sentences = []
    job_ids = list(not_ended.readable)
    if job_ids:
        jobs = "1 job has" if len(job_ids) == 1 else f"{len(job_ids)} jobs have"
        sentences.append(
            f"{jobs} not ended on the app {app} on Modal: {', '.join(job_ids)}."
        )
    for job_id, unreadable in not_ended.unreadable.items():
        sentences.append(
            f"Job {job_id} is in the register of the app {app} on Modal, and its "
            f"storage {named(unreadable.storage)} cannot be read, so the job may "
            f"still render: {unreadable.reason.rstrip('.')}."
        )
    return " ".join(sentences)


def stops_them(not_ended: NotEnded, with_the_flag: str) -> str:
    if not not_ended.unreadable:
        return f"{with_the_flag}."
    return (
        f"{with_the_flag}, which stops the app to end a job whose storage it "
        "cannot read."
    )
