"""The build of the app a job on Modal was submitted to."""

from berd.backends.job_process import JobFailedError, content
from berd.core.job import job_prefix
from berd.core.storage import Storage

JOB_VARIABLE = "BERD_JOB"


def build_key(job_id: str) -> str:
    return job_prefix(job_id) + "build"


def keep_build(storage: Storage, job_id: str, source: str) -> None:
    """Writes into the job which build of the app it is submitted to: the fingerprint of its source."""
    storage.put(build_key(job_id), source.encode())


def other_build(
    what: str, storage: Storage, job_id: str, own: str
) -> JobFailedError | None:
    """Why `what` may not work on this job: it is of another build than the job was submitted to.

    Modal can start a call on the build that was deployed before, in the
    seconds after a deploy. A job renders on one build or not at all, so its
    job process and each of its workers ask before they begin. A job that
    names no build is one for any.
    """
    submitted_to = content(storage, build_key(job_id))
    if submitted_to is None or submitted_to.decode() == own:
        return None
    return JobFailedError(
        f"Modal started {what} on another build of the app than the one the job "
        f"was submitted to: on the build from source {own}, where the job names "
        f"{submitted_to.decode()}. That can happen in the seconds after a deploy. "
        "Nothing was rendered there. Submit the snapshot again."
    )
