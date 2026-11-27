from blendercloud.backends.modal_log import say
from blendercloud.core.job import job_prefix
from blendercloud.core.modal_storage import remove_staged
from blendercloud.core.storage import Storage

NOT_REMOVED = (
    "what its workers left aside could not be removed now, "
    "the expiry of the job removes it:"
)


def remove_what_workers_left_aside(storage: Storage, job_id: str) -> None:
    """Removes the files that workers of a closed job wrote aside and never moved.

    A job that is closed stays closed when this fails: the reason goes to the
    log, and the expiry of the job removes what is left.
    """
    try:
        remove_staged(storage, job_prefix(job_id).rstrip("/"))
    except Exception as error:
        say(job_id, f"{NOT_REMOVED} {error!r}")
