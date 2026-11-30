import os
import sys
from collections.abc import Mapping
from datetime import UTC, datetime

from berd.core.job import Chunk

REGION_VARIABLE = "MODAL_REGION"
NO_REGION = "a region Modal does not name"


def say(job_id: str, what: str) -> None:
    """Writes a line to Modal's log, whole: threads that say something at once do not mix their lines."""
    now = datetime.now(UTC).isoformat(timespec="milliseconds")
    sys.stdout.write(f"{now} berd job {job_id}: {what}\n")
    sys.stdout.flush()


def region_of_this_container(environment: Mapping[str, str] = os.environ) -> str:
    return environment.get(REGION_VARIABLE) or NO_REGION


def of_chunk(chunk: Chunk, what: str) -> str:
    return f"frames {chunk.start} to {chunk.end}: {what}"
