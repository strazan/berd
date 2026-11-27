from datetime import UTC, datetime

from blendercloud.core.job import Chunk


def say(job_id: str, what: str) -> None:
    now = datetime.now(UTC).isoformat(timespec="milliseconds")
    print(f"{now} bcloud job {job_id}: {what}", flush=True)


def of_chunk(chunk: Chunk, what: str) -> str:
    return f"frames {chunk.start} to {chunk.end}: {what}"
