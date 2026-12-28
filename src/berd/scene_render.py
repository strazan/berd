from collections.abc import Callable
from pathlib import Path
from typing import Any

from berd import operations
from berd.backends.base import RenderBackend
from berd.backends.cost_limit import dollars
from berd.core.job import RUNNING, JobState
from berd.core.snapshot import PreflightError
from berd.core.storage import Storage

PROGRESS_SECONDS = 5
ENGINES = {
    "CYCLES": "Cycles",
    "BLENDER_EEVEE": "EEVEE",
    "BLENDER_WORKBENCH": "Workbench",
}
RENDER_AS_IT_IS = "Fix the scene, or render it as it is with --force."

Say = Callable[[str], object]


def video_of_a_scene_file(
    storage: Storage,
    backend: RenderBackend,
    scene: Path,
    say: Say,
    *,
    frames: str | None = None,
    resolution: str | None = None,
    samples: int | None = None,
    force: bool = False,
) -> str:
    try:
        saved = operations.snapshot(storage, scene=scene, force=force)
    except PreflightError as error:
        raise operations.not_ready(error, RENDER_AS_IT_IS) from error
    for line in said_of_the_snapshot(saved):
        say(line)
    job = operations.submit(
        storage, backend, saved["snapshot_id"], frames, resolution, samples
    )
    say(said_of_the_job(job))
    return video_of_the_job(storage, backend, job["job_id"], say)


def video_of_the_job(
    storage: Storage, backend: RenderBackend, job_id: str, say: Say
) -> str:
    try:
        ended = waited_for(storage, job_id, say)
    except KeyboardInterrupt:
        say(f"Stopping job {job_id}, because Ctrl-C ended the command.")
        operations.cancel(backend, job_id)
        say(f"Job {job_id} is cancelled.")
        raise
    video = operations.fetch_video(storage, job_id)
    say(said_at_the_end(ended))
    return video["link"]


def waited_for(storage: Storage, job_id: str, say: Say) -> dict[str, Any]:
    told = None
    while True:
        found = operations.status(storage, job_id, PROGRESS_SECONDS)
        if found["state"] not in RUNNING:
            return found
        line = how_far(found)
        if line != told:
            say(line)
            told = line


def said_of_the_snapshot(saved: dict[str, Any]) -> list[str]:
    width, height = saved["resolution"]
    engine = ENGINES.get(saved["engine"], saved["engine"])
    return [
        f"Saved snapshot {saved['snapshot_id']} of {saved['source']}: frames "
        f"{saved['frame_start']} to {saved['frame_end']} at {width} by {height}, "
        f"rendered with {engine}.",
        *(
            f"{finding['severity']}: {finding['message']}"
            for finding in saved["findings"]
        ),
    ]


def said_of_the_job(job: dict[str, Any]) -> str:
    width, height = job["resolution"]
    renders = (
        f"Job {job['job_id']} renders frames {job['frame_start']} to "
        f"{job['frame_end']} at {width} by {height}"
    )
    if job["max_cost"] is None:
        return f"{renders} on this machine."
    workers = "1 worker" if job["max_workers"] == 1 else f"{job['max_workers']} workers"
    card = f"with a GPU, {job['gpu']}" if job["gpu"] else "without a GPU"
    return (
        f"{renders} on Modal, on up to {workers} {card}. It is stopped before it "
        f"costs more than {dollars(job['max_cost'])}."
    )


def how_far(found: dict[str, Any]) -> str:
    frames = f"{found['frames_done']} of {found['frames_total']} frames"
    if found["state"] == JobState.STITCHING:
        return f"{frames}, making the video"
    waiting, workers = found["waiting_for_a_worker"], found["workers"]
    parts = [frames]
    if waiting and not (workers and workers["rendering"]):
        parts.append(f"waiting for a worker for {lasting(waiting['seconds'])}")
    if found["seconds_left"] is not None:
        parts.append(f"about {lasting(found['seconds_left'])} left")
    if found["estimated_cost"] is not None:
        parts.append(f"about {costing(found['estimated_cost'])} for the whole job")
    return ", ".join(parts)


def said_at_the_end(ended: dict[str, Any]) -> str:
    job_id, frames = ended["job_id"], ended["frames_total"]
    rendered = "1 frame" if frames == 1 else f"{frames} frames"
    took, cost = ended["seconds_running"], ended["estimated_cost"]
    in_that_time = "" if took is None else f" in {lasting(took)}"
    estimated = "" if cost is None else f", estimated at {costing(cost)}"
    return (
        f"Job {job_id} is done: {rendered}{in_that_time}{estimated}. "
        f"`berd fetch {job_id}` brings the frames and the video into a folder, "
        f"and `berd video {job_id}` prints a link to the video again."
    )


def lasting(seconds: int) -> str:
    minutes, rest = divmod(seconds, 60)
    return f"{minutes} min {rest} s" if minutes else f"{rest} s"


def costing(amount: float) -> str:
    return f"${amount:.2f}" if amount >= 0.005 else "less than a cent"
