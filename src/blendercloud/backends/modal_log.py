import os
from collections.abc import Mapping
from datetime import UTC, datetime

from blendercloud.core.job import Chunk

REGION_VARIABLE = "MODAL_REGION"
NO_REGION = "a region Modal does not name"


def say(job_id: str, what: str) -> None:
    now = datetime.now(UTC).isoformat(timespec="milliseconds")
    print(f"{now} bcloud job {job_id}: {what}", flush=True)


def region_of_this_container(environment: Mapping[str, str] = os.environ) -> str:
    return environment.get(REGION_VARIABLE) or NO_REGION


def of_chunk(chunk: Chunk, what: str) -> str:
    return f"frames {chunk.start} to {chunk.end}: {what}"
