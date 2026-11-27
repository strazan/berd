import threading
from collections.abc import Iterator
from contextlib import contextmanager, suppress

from blendercloud.core.job import JobSpec, frames_prefix, rendered_frames
from blendercloud.core.storage import Storage
from blendercloud.worker.stitch import FetchedFrames

FETCH_EVERY_SECONDS = 2.0


@contextmanager
def frames_fetched_as_they_come(
    storage: Storage,
    job_id: str,
    spec: JobSpec,
    fetched: FetchedFrames,
    every: float = FETCH_EVERY_SECONDS,
) -> Iterator[None]:
    """Fetch the frames of a job while it renders, so the video waits for the last few.

    What a look cannot fetch is left for the stitch, which fetches what is missing
    and says what is wrong with it.
    """
    stop = threading.Event()

    def fetch_until_stopped() -> None:
        while not stop.wait(every):
            with suppress(Exception):
                keys = [stored.key for stored in storage.list(frames_prefix(job_id))]
                stored = sorted(rendered_frames(job_id, spec, keys))
                fetched.fetch(storage, job_id, stored)

    fetching = threading.Thread(target=fetch_until_stopped, daemon=True)
    fetching.start()
    try:
        yield
    finally:
        stop.set()
        fetching.join()
