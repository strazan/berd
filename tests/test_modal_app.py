import asyncio
import hashlib
import io
import json
import os
import re
import socket
import subprocess
import sys
import tarfile
import threading
import time
import uuid
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import replace
from functools import partial
from importlib.metadata import packages_distributions, version
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.request import urlopen

import modal
import pytest
from modal._utils.async_utils import synchronizer
from modal._utils.git_utils import get_git_commit_info
from modal.client import _Client
from modal.exception import (
    ImageBuildError,
    InputCancellation,
    InvalidError,
    RemoteError,
    ResourceExhaustedError,
)
from modal.volume import _VolumeMountOptions
from modal_proto import api_pb2

from berd.backends import (
    chunk_calls,
    chunk_start,
    container_cap,
    job_process,
    modal_app,
    modal_backend,
    modal_containers,
    modal_deploy,
    modal_rate_limit,
    worker_cores,
)
from berd.backends.base import job_status
from berd.backends.chunk_calls import Together
from berd.backends.chunk_start import (
    call_named,
    container_of,
    forget_marks,
    mark_called,
    mark_started,
    started_chunks,
)
from berd.backends.container_cap import CAP_NOT_SET, CAPPED
from berd.backends.cost_limit import (
    JOB_PROCESS_SECONDS,
    LEFT_ALONE_SECONDS,
    STOPPED_SECONDS,
    CostMeter,
    about,
    dollars,
    of_its_own_container,
    outside_chunks,
)
from berd.backends.job_count import CountOfAJob, Kept, KeptCost, cost_key, made_at
from berd.backends.job_estimate import (
    estimate_from,
    first_frame_times,
    first_frame_to_keep,
    first_frames_of_chunks,
    frame_times_of_chunks,
    keep_frame_times,
    longest_write,
    start_of_a_later_chunk,
)
from berd.backends.job_process import (
    CANCEL,
    LINK_FOUND,
    RESULT,
    Cancel,
    JobCancelledError,
    JobFailedError,
    cancel_job,
    claim,
    claim_key,
    closed_key,
    is_cancelled,
    new_staged_video_key,
    open_job,
    open_key,
    run_job,
)
from berd.backends.modal_app import (
    APP_NAME,
    ATTEMPTS,
    CALLS_NOT_MARKED,
    CARD_NOT_NAMED,
    CHUNK_CPU_LIMIT,
    CHUNK_TASKS,
    COMPILE_TASKS,
    ENGINE_NOT_READ,
    EXPIRY,
    FRAME_TIMES_LOOK_SECONDS,
    JOB_PROCESS,
    JOB_SECOND,
    KERNEL_CACHE,
    KERNEL_SETS_VOLUME,
    KERNELS_NOT_REMOVED,
    MAX_WORKERS,
    NO_ESTIMATE_AT_THE_END,
    PYTHON_VERSION,
    REQUIREMENTS,
    SWEEP,
    WORKER_PLATFORM,
    ChunkTimedOutError,
    KernelsForLaterJobs,
    ScheduleLimitError,
    Way,
    chunk_task_name,
    compile_task_name,
    fetch_blender,
    frame_keys_in,
    frame_size_of,
    job_second,
    kernel_set_missing_key,
    kernel_sets_volume,
    no_checkout_for_git,
    of_one_among,
    render_and_stitch,
    render_on_workers,
    rendered_chunk,
    renders_with_kernels,
    run_job_on_workers,
    source_fingerprint,
    the_kernels_berd_compiled,
    together,
    with_its_volume,
    with_the_folder_of_its_job,
    worker_of_a_job,
    worker_second,
)
from berd.backends.modal_build import build_key, keep_build
from berd.backends.modal_call import WATCH_SECONDS, EndWatch, call_key
from berd.backends.modal_containers import (
    calls_no_container_runs,
    calls_to_list,
    containers_of_calls,
    stop_container,
)
from berd.backends.modal_jobs import NotEnded
from berd.backends.modal_prices import NOT_PREEMPTIBLE_TIMES
from berd.backends.modal_regions import JOB_REGION, regions_of_workers
from berd.backends.modal_registers import APP_TAG, counts_of
from berd.backends.modal_starts import starts_of_calls
from berd.backends.modal_sweep import STOPPED_ON_MODAL
from berd.backends.modal_sweep import sweep as sweep_jobs
from berd.backends.worker_cores import Cores, cores_of
from berd.backends.worker_leaves import LeavesAfterItsJob, end_this_process
from berd.cli import main
from berd.core import modal_storage, storage_setting
from berd.core.blender_lock import PinnedBlender, pinned_blenders
from berd.core.job import (
    Chunk,
    Estimate,
    JobError,
    JobSpec,
    JobState,
    JobStatus,
    called_key,
    called_prefix,
    cancel_key,
    devices_prefix,
    estimate_key,
    first_frame_key,
    frame_key,
    frame_times_key,
    frame_times_prefix,
    frames_prefix,
    job_prefix,
    rendered_frames,
    spec_key,
    started_key,
    video_key,
    video_seconds,
)
from berd.core.local_storage import LocalFolderStorage
from berd.core.modal_sign_in import NO_TOKEN
from berd.core.modal_storage import (
    LINKS_FUNCTION,
    ModalStorageError,
    ModalVolumeStorage,
    MountOnlyStorage,
    folder_to_mount,
    volume_named,
    volume_to_hand_on,
)
from berd.core.mount_without_links import FolderWithoutLinks, MountWithoutLinks
from berd.core.snapshot import (
    SNAPSHOTS_FOLDER,
    Manifest,
    PackedFile,
    manifest_key,
)
from berd.core.storage import (
    LinkInTheWayError,
    ObjectNotFoundError,
    Storage,
    StoredObject,
)
from berd.core.storage_setting import on_its_mount
from berd.worker.kernel_caches import (
    NONE_KEPT,
    NOT_CHANGED,
    kept_key,
    pack,
)
from berd.worker.kernel_sets import SETS_FOLDER
from berd.worker.render_chunk import RenderError, render_chunk, scene_key

from .test_stitch import png

SNAPSHOT_ID = "launch-20261127"
SLOW_SNAPSHOT_ID = "slow-20261127"
FRAMES_OF_A_WORKER_THAT_GOES_ON_SECONDS = 15
OTHER_BLENDER_VERSION = "4.5.0"
GPU = "RTX-PRO-6000"
OF_EARLIER_JOBS = "kernels/OPTIX.tar"
LARGE_FRAME = (4096, 3072)
WORKER_MIB_OF_A_LARGE_FRAME = 12396
JOB_MIB_OF_A_LARGE_FRAME = 8691
WIDE_SPEC = JobSpec(
    snapshot_id=SNAPSHOT_ID,
    blender_version="5.2.5",
    frame_start=1,
    frame_end=4,
    frame_rate=24,
    chunk_size=2,
    max_workers=2,
)
PROGRAM_SECONDS = 120
REMOTE_WITH_A_TOKEN = "https://token-in-the-address@example.com/studio/film.git"
BRANCH = "branch-of-the-checkout"
AUTHOR = "Author Of The Commit"
AUTHOR_EMAIL = "author-of-the-commit@example.com"
DEPLOY_SECONDS = 600
A_MOMENT = 0.05
SCHEDULE_LIMIT_OF_MODAL = (
    "Deployment failed: reached limit of 5 scheduled functions "
    "(# already deployed => 4, # in this app => 2).\n"
    "Please upgrade your workspace plan and re-deploy: "
    "https://modal.com/settings/studio/plans"
)
NEVER_STARTS = "never_starts"
CANNOT_START_SECONDS = 120
SECOND_START_SECONDS = 300
HALF_A_MINUTE = 0.5
TAG_MODAL_TAKES = re.compile(r"[A-Za-z0-9._-]{1,63}")
IMPORTED = """
import json
import sys

import {module}

print(json.dumps(sorted({{name.partition(".")[0] for name in sys.modules}})))
"""
DECLARED = """
import json

import modal

cut_off = {}
declare = modal.App.function


def recorded(app, *arguments, **settings):
    cut_off[settings["name"]] = settings.get("{setting}", False)
    return declare(app, *arguments, **settings)


modal.App.function = recorded

from berd.backends import modal_app

print(json.dumps(cut_off, default=lambda schedule: str(schedule.proto_message)))
"""
DEPLOY = """
import sys

from berd.cli import main

sys.exit(main(["deploy"]))
"""
FAILS_ONCE = """#!/bin/sh
if [ ! -e "$0.failed" ]; then
    touch "$0.failed"
    echo "The first attempt fails" >&2
    exit 1
fi
exec {ffmpeg} "$@"
"""


def a_frame() -> bytes:
    return png((90, 90, 90))


class CountsListings(LocalFolderStorage):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.listed: list[str] = []

    def list(self, prefix: str = "") -> Sequence[StoredObject]:
        self.listed.append(prefix)
        return super().list(prefix)


class WorkerStandIn:
    def __init__(self, results: Sequence[object] = (), options: Any = None) -> None:
        self.results = list(results)
        self.options = options
        self.asked_for: list[dict[str, Any]] = []
        self.with_those_options: WorkerStandIn | None = None
        self.calls: list[tuple[Any, ...]] = []
        self.asked_for_frame_times: list[bool] = []
        self.told_gpu_backends: list[str | None] = []
        self.told_cards: list[tuple[str | None, str | None]] = []

    def with_options(self, **options: Any) -> "WorkerStandIn":
        self.asked_for.append(options)
        if not options.get("gpu") and not options.get("volumes"):
            return self
        self.with_those_options = WorkerStandIn(self.results, options)
        return self.with_those_options

    def spawn(
        self,
        *arguments: Any,
        frame_times: bool = False,
        gpu_backend: str | None = None,
        card: str | None = None,
        blender_version: str | None = None,
        first_frame: bool = False,
    ) -> "CallStandIn":
        self.calls.append(arguments)
        self.asked_for_frame_times.append(frame_times)
        self.told_gpu_backends.append(gpu_backend)
        self.told_cards.append((card, blender_version))
        return CallStandIn(self.results[len(self.calls) - 1])


class CallStandIn:
    def __init__(self, result: object) -> None:
        self.result = result

    def get(self, timeout: float) -> object:
        if isinstance(self.result, Exception):
            raise self.result
        return self.result

    def cancel(self) -> None:
        pass


class RendersHere(WorkerStandIn):
    def __init__(self, blender: Path) -> None:
        super().__init__()
        self.blender = blender

    def spawn(
        self,
        storage: Storage,
        job_id: str,
        start: int,
        end: int,
        volume: None,
        frame_times: bool = False,
        gpu_backend: str | None = None,
        card: str | None = None,
        blender_version: str | None = None,
        first_frame: bool = False,
    ) -> CallStandIn:
        return CallStandIn(
            render_chunk(
                storage,
                job_id,
                Chunk(start, end),
                blender=self.blender,
                gpu_backend=gpu_backend,
            )
        )


class StoresTheFirstVideoThenFails(CountsListings):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.videos: list[str] = []

    def put_file(self, key: str, source: Path) -> None:
        super().put_file(key, source)
        if key.endswith(".mp4"):
            self.videos.append(key)
            if len(self.videos) == 1:
                raise OSError("The connection was lost")


class CancelledWorker(WorkerStandIn):
    def spawn(self, *arguments: Any, **settings: Any) -> CallStandIn:
        raise InputCancellation


class CancelledWhileItRenders(WorkerStandIn):
    def spawn(
        self, storage: Storage, job_id: str, *chunk: Any, **settings: Any
    ) -> CallStandIn:
        cancel_job(storage, job_id)
        raise InputCancellation


@pytest.fixture
def storage(tmp_path: Path) -> CountsListings:
    return CountsListings(tmp_path / "storage")


@pytest.fixture
def spec(blender_version: str) -> JobSpec:
    return JobSpec(
        snapshot_id=SNAPSHOT_ID,
        blender_version=blender_version,
        frame_start=1,
        frame_end=4,
        frame_rate=24,
        chunk_size=2,
    )


@pytest.fixture
def render_here(
    storage: CountsListings, scene_file: Path, blender: Path
) -> Callable[[str], modal_app.RenderChunks]:
    storage.put_file(scene_key(SNAPSHOT_ID), scene_file)

    def rendering(job_id: str) -> modal_app.RenderChunks:
        def render_chunks(spec: JobSpec, chunks: Sequence[Chunk]) -> list[Any]:
            return [
                render_chunk(storage, job_id, chunk, blender=blender)
                for chunk in chunks
            ]

        return render_chunks

    return rendering


def answering(*results: object) -> modal_app.RenderChunks:
    return lambda spec, chunks: list(results)


def job_process_with(
    storage: LocalFolderStorage,
    job_id: str,
    render_chunks: modal_app.RenderChunks,
    ffmpeg: Path | str,
) -> None:
    run_job(
        storage,
        job_id,
        partial(render_and_stitch, storage, job_id, render_chunks, ffmpeg),
    )


def test_job_process_renders_every_chunk_then_stitches_the_video(
    storage: CountsListings,
    spec: JobSpec,
    render_here: Callable[[str], modal_app.RenderChunks],
    ffmpeg: Path,
    probe_video: Callable[[Path], dict[str, Any]],
    tmp_path: Path,
) -> None:
    job_id = open_job(storage, spec)

    job_process_with(storage, job_id, render_here(job_id), ffmpeg)

    assert job_status(storage, job_id) == JobStatus(JobState.DONE, 4, 4)
    storage.get_file(video_key(job_id), tmp_path / "render.mp4")
    assert probe_video(tmp_path / "render.mp4")["nb_read_frames"] == "4"
    assert closed_key(job_id) in [stored.key for stored in storage.list()]


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        (RenderError("Blender exited with status 1:\nno scene"), "Blender exited"),
        (TimeoutError(), "TimeoutError"),
    ],
)
def test_chunk_that_failed_on_every_attempt_fails_the_job_with_its_frames_and_reason(
    storage: CountsListings, spec: JobSpec, failure: Exception, reason: str
) -> None:
    job_id = open_job(storage, spec)

    job_process_with(storage, job_id, answering([1, 2], failure), "no-ffmpeg-is-run")

    status = job_status(storage, job_id)
    assert status.state is JobState.FAILED
    assert status.last_error.startswith(
        f"Rendering frames 3 to 4 failed, attempt {ATTEMPTS} of {ATTEMPTS}: {reason}"
    )
    assert frames_prefix(job_id) not in storage.listed


@pytest.mark.parametrize(
    ("said_by_modal", "told"),
    [
        ("", ""),
        (
            "Task was terminated\ndue to an external shut-down request.",
            " Modal said: Task was terminated due to an external shut-down request.",
        ),
    ],
)
def test_chunk_whose_worker_modal_ended_fails_the_job_as_ended_there_not_as_tried(
    storage: CountsListings, spec: JobSpec, said_by_modal: str, told: str
) -> None:
    job_id = open_job(storage, spec)
    ended = RemoteError(said_by_modal)

    job_process_with(storage, job_id, answering([1, 2], ended), "no-ffmpeg-is-run")

    status = job_status(storage, job_id)
    assert status.state is JobState.FAILED
    assert status.last_error == (
        "Modal ended the worker for frames 3 to 4 before it had rendered them. That "
        "happens when the app is stopped while a job renders, or the call is "
        f"cancelled there.{told} Submit the snapshot again."
    )


def test_stitch_that_keeps_failing_is_tried_three_times_then_fails_the_job(
    storage: CountsListings, spec: JobSpec, ffmpeg: Path
) -> None:
    job_id = open_job(storage, spec)

    job_process_with(storage, job_id, answering([], []), ffmpeg)

    assert job_status(storage, job_id) == JobStatus(
        JobState.FAILED,
        0,
        4,
        "Stitching the video failed, attempt 3 of 3: "
        "4 of 4 frames are missing: 1, 2, 3, 4",
    )
    assert storage.listed.count(frames_prefix(job_id)) == ATTEMPTS == 3


def test_job_on_workers_is_stitched_with_the_given_ffmpeg_and_a_failed_stitch_is_tried_again(
    storage: CountsListings,
    spec: JobSpec,
    scene_file: Path,
    blender: Path,
    ffmpeg: Path,
    tmp_path: Path,
) -> None:
    fails_once = tmp_path / "ffmpeg-that-fails-once"
    fails_once.write_text(FAILS_ONCE.format(ffmpeg=ffmpeg))
    fails_once.chmod(0o755)
    storage.put_file(scene_key(SNAPSHOT_ID), scene_file)
    job_id = open_job(storage, spec)

    run_job_on_workers(
        storage,
        job_id,
        tasks={spec.blender_version: RendersHere(blender)},
        ffmpeg=fails_once,
    )

    assert job_status(storage, job_id) == JobStatus(JobState.DONE, 4, 4)
    assert fails_once.with_name(f"{fails_once.name}.failed").exists()


def test_every_stitch_attempt_of_a_job_stages_its_video_under_the_same_key(
    tmp_path: Path,
    spec: JobSpec,
    scene_file: Path,
    blender: Path,
    ffmpeg: Path,
) -> None:
    storage = StoresTheFirstVideoThenFails(tmp_path / "storage")
    storage.put_file(scene_key(SNAPSHOT_ID), scene_file)
    job_id = open_job(storage, spec)

    run_job_on_workers(
        storage,
        job_id,
        tasks={spec.blender_version: RendersHere(blender)},
        ffmpeg=ffmpeg,
    )

    assert job_status(storage, job_id) == JobStatus(JobState.DONE, 4, 4)
    assert len(storage.videos) == 2
    assert len(set(storage.videos)) == 1
    assert [
        stored.key
        for stored in storage.list(job_prefix(job_id))
        if stored.key.endswith(".mp4")
    ] == [video_key(job_id)]


def test_chunks_go_to_the_worker_of_the_blender_version_without_a_gpu(
    storage: CountsListings,
) -> None:
    failure = RenderError("no scene")
    worker = WorkerStandIn([[1, 2], failure])
    other = WorkerStandIn()
    tasks = {"5.2.5": worker, OTHER_BLENDER_VERSION: other}

    results = render_on_workers(
        storage, "job-a", None, WIDE_SPEC, [Chunk(1, 2), Chunk(3, 4)], tasks=tasks
    )

    assert results == [[1, 2], failure]
    assert worker.calls == [
        (storage, "job-a", 1, 2, None),
        (storage, "job-a", 3, 4, None),
    ]
    assert worker.asked_for == [{"gpu": None, "volumes": {}, "region": ["us", "eu"]}]
    assert other.calls == []


def test_worker_of_a_job_with_large_frames_is_asked_for_with_the_memory_they_need(
    storage: CountsListings,
) -> None:
    worker = WorkerStandIn([[1, 2]])

    render_on_workers(
        storage,
        "job-a",
        None,
        WIDE_SPEC,
        [Chunk(1, 2)],
        tasks={"5.2.5": worker},
        frame_size=lambda: LARGE_FRAME,
    )

    in_regions = {"gpu": None, "volumes": {}, "region": ["us", "eu"]}
    assert worker.asked_for == [{**in_regions, "memory": WORKER_MIB_OF_A_LARGE_FRAME}]
    assert worker.calls == [(storage, "job-a", 1, 2, None)]


def test_worker_with_a_gpu_of_a_job_with_large_frames_is_asked_for_with_their_memory(
    storage: CountsListings,
) -> None:
    worker = WorkerStandIn([[1, 2]])

    render_on_workers(
        storage,
        "job-a",
        GPU,
        WIDE_SPEC,
        [Chunk(1, 2)],
        tasks={"5.2.5": worker},
        frame_size=lambda: LARGE_FRAME,
    )

    assert worker.asked_for == [
        {"gpu": GPU, "volumes": {}, "memory": WORKER_MIB_OF_A_LARGE_FRAME}
    ]


@pytest.mark.parametrize("size", [(1920, 1080), (1280, 720), None])
def test_worker_of_a_job_with_small_frames_is_asked_for_as_a_worker_was_before(
    storage: CountsListings, size: tuple[int, int] | None
) -> None:
    worker = WorkerStandIn([[1, 2]])

    render_on_workers(
        storage,
        "job-a",
        None,
        WIDE_SPEC,
        [Chunk(1, 2)],
        tasks={"5.2.5": worker},
        frame_size=lambda: size,
    )

    assert worker.asked_for == [{"gpu": None, "volumes": {}, "region": ["us", "eu"]}]


def test_job_process_says_what_memory_it_asks_for_and_is_counted_at(
    storage: CountsListings, capsys: pytest.CaptureFixture[str]
) -> None:
    worker = WorkerStandIn([[1, 2]])

    render_on_workers(
        storage,
        "job-a",
        None,
        WIDE_SPEC,
        [Chunk(1, 2)],
        tasks={"5.2.5": worker},
        frame_size=lambda: LARGE_FRAME,
    )

    assert (
        "for frames of 4096 by 3072 a worker asks for 12396 MiB, and the job "
        "process is counted at 8691 MiB"
    ) in lines_of(capsys.readouterr().out, "job-a")


def test_gpu_of_a_job_is_asked_of_the_worker_for_that_job_only(
    storage: CountsListings,
) -> None:
    worker = WorkerStandIn([[1, 2]])

    results = render_on_workers(
        storage, "job-a", GPU, WIDE_SPEC, [Chunk(1, 2)], tasks={"5.2.5": worker}
    )

    assert results == [[1, 2]]
    assert worker.asked_for == [{"gpu": GPU, "volumes": {}}]
    assert worker.calls == []
    assert worker.with_those_options.calls == [(storage, "job-a", 1, 2, None)]


@pytest.mark.parametrize(
    ("workers_of_the_job", "containers_at_most"),
    [(1, 1), (4, 4), (MAX_WORKERS, MAX_WORKERS), (MAX_WORKERS + 5, MAX_WORKERS)],
)
def test_worker_of_a_job_gets_no_more_containers_than_the_job_has_workers(
    workers_of_the_job: int,
    containers_at_most: int,
    volume_is_looked_up: list[modal.Volume],
    copied_inside_the_volume: list[tuple[str, str]],
) -> None:
    worker = WorkerStandIn([[1, 2]])
    spec = replace(WIDE_SPEC, max_workers=workers_of_the_job)

    render_on_workers(
        ModalVolumeStorage("renders"),
        "job-a",
        None,
        spec,
        [Chunk(1, 2)],
        tasks={"5.2.5": worker},
    )

    (asked_for,) = worker.asked_for
    assert asked_for["max_containers"] == containers_at_most


@pytest.fixture
def volume_is_looked_up(monkeypatch: pytest.MonkeyPatch) -> list[modal.Volume]:
    looked_up = []

    def hydrate(volume: modal.Volume) -> modal.Volume:
        looked_up.append(volume)
        return volume

    monkeypatch.setattr(modal.Volume, "hydrate", hydrate)
    return looked_up


@pytest.fixture
def copied_inside_the_volume(
    monkeypatch: pytest.MonkeyPatch,
) -> list[tuple[str, str]]:
    copied = []
    monkeypatch.setattr(
        ModalVolumeStorage,
        "list",
        lambda storage, prefix="": [
            StoredObject(prefix + "manifest.json", 2),
            StoredObject(prefix + "scene.blend", 5),
        ],
    )
    monkeypatch.setattr(
        ModalVolumeStorage,
        "copy",
        lambda storage, source, destination: copied.append((source, destination)),
    )
    return copied


def test_worker_mounts_the_folder_of_its_job_alone_and_is_handed_the_volume(
    volume_is_looked_up: list[modal.Volume],
    copied_inside_the_volume: list[tuple[str, str]],
) -> None:
    storage = ModalVolumeStorage("renders")
    worker = WorkerStandIn([[1, 2]])

    results = render_on_workers(
        storage, "job-a", None, WIDE_SPEC, [Chunk(1, 2)], tasks={"5.2.5": worker}
    )

    assert results == [[1, 2]]
    (asked_for,) = worker.asked_for
    assert asked_for["gpu"] is None
    assert asked_for["max_containers"] == WIDE_SPEC.max_workers
    assert {
        folder: (volume.name, synchronizer._translate_in(volume)._mount_options)
        for folder, volume in asked_for["volumes"].items()
    } == {
        "/mnt/modal-volume-renders/jobs/job-a": (
            "renders",
            _VolumeMountOptions(read_only=False, sub_path="/jobs/job-a"),
        ),
    }
    renders = volume_named("renders", create=False)
    assert worker.calls == []
    assert worker.with_those_options.calls == [(storage, "job-a", 1, 2, renders)]
    assert volume_is_looked_up == [renders]


def test_worker_with_a_gpu_mounts_the_kernels_berd_compiled_to_read_and_one_without_does_not(
    volume_is_looked_up: list[modal.Volume],
    copied_inside_the_volume: list[tuple[str, str]],
) -> None:
    storage = ModalVolumeStorage("renders")
    with_a_gpu, without = WorkerStandIn([[1, 2]]), WorkerStandIn([[1, 2]])

    for gpu, worker in ((GPU, with_a_gpu), (None, without)):
        render_on_workers(
            storage, "job-a", gpu, WIDE_SPEC, [Chunk(1, 2)], tasks={"5.2.5": worker}
        )

    def mounted_by(worker: WorkerStandIn) -> dict[str, tuple[str, object]]:
        (asked_for,) = worker.asked_for
        return {
            folder: (volume.name, synchronizer._translate_in(volume)._mount_options)
            for folder, volume in asked_for["volumes"].items()
        }

    of_its_job = (
        "renders",
        _VolumeMountOptions(read_only=False, sub_path="/jobs/job-a"),
    )
    assert mounted_by(without) == {"/mnt/modal-volume-renders/jobs/job-a": of_its_job}
    assert mounted_by(with_a_gpu) == {
        "/mnt/modal-volume-renders/jobs/job-a": of_its_job,
        SETS_FOLDER: (KERNEL_SETS_VOLUME, _VolumeMountOptions(read_only=True)),
    }
    assert with_a_gpu.with_those_options.told_cards == [
        (GPU, WIDE_SPEC.blender_version)
    ]


def test_job_process_copies_the_snapshot_into_the_job_before_a_worker_is_asked_for(
    volume_is_looked_up: list[modal.Volume],
    copied_inside_the_volume: list[tuple[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = ModalVolumeStorage("renders")
    worker = WorkerStandIn([[1, 2]])
    copies = []
    monkeypatch.setattr(
        ModalVolumeStorage,
        "copy",
        lambda storage, source, destination: copies.append(
            (source, destination, list(worker.asked_for))
        ),
    )
    snapshot = f"snapshots/{WIDE_SPEC.snapshot_id}"

    render_on_workers(
        storage, "job-a", None, WIDE_SPEC, [Chunk(1, 2)], tasks={"5.2.5": worker}
    )

    assert copies == [
        (f"{snapshot}/manifest.json", f"jobs/job-a/{snapshot}/manifest.json", []),
        (f"{snapshot}/scene.blend", f"jobs/job-a/{snapshot}/scene.blend", []),
    ]
    assert len(worker.asked_for) == 1


def test_job_process_removes_what_its_workers_left_aside_once_the_job_is_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = ModalVolumeStorage("renders")
    done = []
    monkeypatch.setattr(
        job_process,
        "run_job",
        lambda storage, job_id, work: done.append(("closed", storage, job_id)),
    )
    monkeypatch.setattr(
        modal_app,
        "remove_what_workers_left_aside",
        lambda storage, job_id: done.append(("removed", storage, job_id)),
    )

    run_job_on_workers(storage, "job-a", tasks={})

    assert done == [("closed", storage, "job-a"), ("removed", storage, "job-a")]


def test_job_process_and_worker_each_use_the_folder_their_volume_is_mounted_at(
    spec: JobSpec,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    decides_here: ModalVolumeStorage,
    volume_is_looked_up: list[modal.Volume],
    copied_inside_the_volume: list[tuple[str, str]],
) -> None:
    monkeypatch.setattr(
        storage_setting, "mount_folder", lambda volume: str(tmp_path / volume)
    )
    monkeypatch.setattr(modal_storage, "commit", lambda volume: None)
    monkeypatch.setattr(modal_storage, "reload", lambda volume: None)
    monkeypatch.setattr(modal.Volume, "commit", lambda volume: None)
    monkeypatch.setattr(modal.Volume, "reload", lambda volume: None)
    renders = decides_here
    LocalFolderStorage(tmp_path / "renders").put(
        spec_key("job-a"), spec.to_json().encode()
    )
    worker = WorkerStandIn([[1, 2], [3, 4]])
    given = []
    monkeypatch.setattr(
        job_process,
        "run_job",
        lambda storage, job_id, work: given.append((storage, job_id, work)),
    )
    monkeypatch.setattr(
        modal_app, "remove_what_workers_left_aside", lambda storage, job_id: None
    )
    monkeypatch.setattr(
        modal_app,
        "stitch_staged",
        lambda storage, job_id, ffmpeg, staged_video_key, tell, frames_from, fetched: (
            given.extend([frames_from, storage])
        ),
    )

    def render(
        storage: Storage,
        job_id: str,
        chunk: Chunk,
        blender: str,
        on_frame: object,
        tell: object,
        ended_by: object,
        on_clock: object,
        every: float,
        gpu_backend: object,
        clock: object,
        beside_the_frames: object,
    ) -> None:
        given.append((storage, job_id, chunk))

    handed = volume_named("renders", create=False)
    elsewhere = ModalVolumeStorage("elsewhere")

    run_job_on_workers(renders, "job-a", tasks={spec.blender_version: worker})
    rendered_chunk(renders, "job-a", Chunk(1, 2), render, handed)
    with pytest.raises(ModalStorageError, match="No Volume was handed over"):
        rendered_chunk(renders, "job-a", Chunk(1, 2), render)
    with pytest.raises(ModalStorageError, match="It is not mounted there"):
        rendered_chunk(elsewhere, "job-a", Chunk(1, 2), render, handed)

    in_job_process, in_worker = given
    in_job_process[2]()
    assert in_worker[0] == MountOnlyStorage(
        handed, in_worker[0].files, writes_below="jobs/job-a"
    )
    snapshots = tmp_path / "renders" / "snapshots"
    assert snapshots.readlink() == tmp_path / "renders" / "jobs" / "job-a" / "snapshots"
    for storage in (in_job_process[0], given[-1]):
        assert storage == MountWithoutLinks(renders, storage.files)
        assert type(storage.files) is FolderWithoutLinks
    assert type(in_worker[0].files) is LocalFolderStorage
    assert given[-2] is renders
    for storage in (in_job_process[0], in_worker[0], given[-1]):
        assert storage.files.root == tmp_path / "renders"
    assert in_job_process[1] == "job-a"
    assert in_worker[1:] == ("job-a", Chunk(1, 2))
    assert set(started_chunks(in_worker[0], "job-a")) == {Chunk(1, 2)}
    assert worker.with_those_options.calls == [
        (renders, "job-a", 1, 2, handed),
        (renders, "job-a", 3, 4, handed),
    ]


def test_job_process_asks_for_no_gpu_unless_it_is_given_one(
    storage: CountsListings, spec: JobSpec
) -> None:
    worker = WorkerStandIn([[], []])
    job_id = open_job(storage, spec)

    run_job_on_workers(storage, job_id, tasks={spec.blender_version: worker})

    assert [asked["gpu"] for asked in worker.asked_for] == [None]
    assert len(worker.calls) == 2


def test_job_process_given_a_gpu_asks_the_worker_for_it(
    storage: CountsListings, spec: JobSpec
) -> None:
    worker = WorkerStandIn([[], []])
    job_id = open_job(storage, spec)

    run_job_on_workers(storage, job_id, GPU, tasks={spec.blender_version: worker})

    assert worker.asked_for == [{"gpu": GPU, "volumes": {}}]
    assert worker.calls == []
    assert len(worker.with_those_options.calls) == 2


def test_job_process_takes_the_gpu_of_the_job_when_it_is_given_none(
    storage: CountsListings, spec: JobSpec
) -> None:
    worker = WorkerStandIn([[], []])
    job_id = open_job(storage, replace(spec, gpu=GPU))

    run_job_on_workers(storage, job_id, tasks={spec.blender_version: worker})

    assert worker.asked_for == [{"gpu": GPU, "volumes": {}}]
    assert worker.with_those_options.told_gpu_backends == ["OPTIX", "OPTIX"]


def test_chunks_of_a_job_with_a_gpu_are_told_to_render_with_optix_and_others_nothing(
    storage: CountsListings, spec: JobSpec
) -> None:
    with_a_gpu, without = WorkerStandIn([[], []]), WorkerStandIn([[], []])
    tasks = {spec.blender_version: with_a_gpu}

    run_job_on_workers(storage, open_job(storage, spec), GPU, tasks=tasks)
    tasks = {spec.blender_version: without}
    run_job_on_workers(storage, open_job(storage, spec), tasks=tasks)

    assert with_a_gpu.with_those_options.told_gpu_backends == ["OPTIX", "OPTIX"]
    assert without.told_gpu_backends == [None, None]


def kernel_folders_of(container: Path) -> dict[str, Path]:
    return {"optix": container / "optix", "compute": container / "compute"}


def test_worker_of_a_job_with_a_gpu_keeps_what_its_driver_compiled_for_the_next_worker(
    storage: CountsListings, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    first = kernel_folders_of(tmp_path / "first-container")
    second = kernel_folders_of(tmp_path / "second-container")
    found_at_the_render = []

    def render(storage: Storage, job_id: str, chunk: Chunk, **settings: Any) -> list:
        folders = first if chunk == Chunk(1, 2) else second
        found_at_the_render.append(folders["optix"].is_dir())
        folders["optix"].mkdir(parents=True, exist_ok=True)
        (folders["optix"] / "optix7cache.db").write_bytes(b"compiled")
        return list(chunk.frames)

    for chunk, folders in ((Chunk(1, 2), first), (Chunk(3, 4), second)):
        rendered_chunk(
            storage,
            "job-a",
            chunk,
            render,
            gpu_backend="OPTIX",
            kernel_folders=folders,
            card=GPU,
        )

    assert found_at_the_render == [False, True]
    assert [stored.key for stored in storage.list("jobs/job-a/kernels-kept")] == [
        kept_key("job-a", "OPTIX", GPU)
    ]
    told = lines_of(capsys.readouterr().out, "job-a")
    assert f"frames 1 to 2: {NONE_KEPT}" in told
    assert any(
        line.startswith("frames 1 to 2: the kernel caches are kept in storage: ")
        for line in told
    )
    assert any(
        line.startswith("frames 3 to 4: the kernel caches are fetched from storage: ")
        for line in told
    )
    assert f"frames 3 to 4: {NOT_CHANGED}" in told


def job_of_a_scene_that_renders_with(
    storage: Storage, spec: JobSpec, engine: str, resolution: tuple[int, int] = (16, 16)
) -> str:
    manifest = Manifest(
        snapshot_id=spec.snapshot_id,
        created_at="2026-11-28T00:00:00+00:00",
        blender_version=spec.blender_version,
        source=None,
        scene="Scene",
        engine=engine,
        frame_start=spec.frame_start,
        frame_end=spec.frame_end,
        frame_step=1,
        frame_rate=spec.frame_rate,
        resolution=resolution,
        size=5,
        sha256="ab" * 32,
        files=(PackedFile(path="scene.blend", size=5, sha256="cd" * 32),),
        findings=(),
    )
    storage.put(manifest_key(spec.snapshot_id), manifest.to_json().encode())
    return open_job(storage, spec)


def test_frame_size_of_a_job_is_the_resolution_of_its_snapshot(
    storage: CountsListings, spec: JobSpec
) -> None:
    job_id = job_of_a_scene_that_renders_with(storage, spec, "CYCLES", LARGE_FRAME)
    told: list[str] = []

    assert frame_size_of(storage, job_id, told.append) == LARGE_FRAME
    assert told == []


def test_frame_size_of_a_job_that_names_a_resolution_is_that_and_not_its_scene_s(
    storage: CountsListings, spec: JobSpec
) -> None:
    half = replace(spec, width=2048, height=1536)
    job_id = job_of_a_scene_that_renders_with(storage, half, "CYCLES", LARGE_FRAME)
    alone = open_job(storage, replace(spec, width=5000, height=4000))
    told: list[str] = []

    assert frame_size_of(storage, job_id, told.append) == (2048, 1536)
    assert frame_size_of(storage, alone, told.append) == (5000, 4000)
    assert told == []


def test_job_whose_frame_size_cannot_be_read_goes_on_with_the_memory_of_a_small_frame(
    storage: CountsListings, spec: JobSpec
) -> None:
    job_id = open_job(storage, spec)
    told: list[str] = []

    assert frame_size_of(storage, job_id, told.append) is None
    (line,) = told
    assert line.startswith(
        "the size of the frames was not read, so the job goes on with the memory "
        "of a small frame: ObjectNotFoundError("
    )


def test_job_process_asks_for_workers_with_the_memory_of_the_frames_of_its_snapshot(
    storage: CountsListings, spec: JobSpec
) -> None:
    worker = WorkerStandIn([[], []])
    job_id = job_of_a_scene_that_renders_with(storage, spec, "CYCLES", LARGE_FRAME)

    run_job_on_workers(storage, job_id, tasks={spec.blender_version: worker})

    assert [asked["memory"] for asked in worker.asked_for] == [
        WORKER_MIB_OF_A_LARGE_FRAME
    ]


def test_job_process_asks_for_workers_as_before_where_the_snapshot_has_small_frames(
    storage: CountsListings, spec: JobSpec
) -> None:
    worker = WorkerStandIn([[], []])
    job_id = job_of_a_scene_that_renders_with(storage, spec, "CYCLES", (1920, 1080))

    run_job_on_workers(storage, job_id, tasks={spec.blender_version: worker})

    assert worker.asked_for == [{"gpu": None, "volumes": {}, "region": ["us", "eu"]}]


def put_kernels_compiled_earlier(storage: Storage, job_id: str, tmp_path: Path) -> None:
    """What a worker of the job kept, in the folder of the job."""
    compiled_earlier = kernel_folders_of(tmp_path / "earlier")
    compiled_earlier["optix"].mkdir(parents=True)
    (compiled_earlier["optix"] / "optix7cache.db").write_bytes(b"compiled earlier")
    pack(compiled_earlier, tmp_path / "kernels.tar")
    storage.put_file(kept_key(job_id, "OPTIX", GPU), tmp_path / "kernels.tar")


@pytest.mark.parametrize(
    ("engine", "with_kernels"),
    [("CYCLES", True), ("BLENDER_EEVEE", False), ("BLENDER_WORKBENCH", False)],
)
def test_kernel_caches_are_for_a_scene_that_renders_with_cycles(
    storage: CountsListings, spec: JobSpec, engine: str, with_kernels: bool
) -> None:
    job_id = job_of_a_scene_that_renders_with(storage, spec, engine)
    told: list[str] = []

    assert renders_with_kernels(storage, job_id, told.append) is with_kernels
    assert told == []


def test_job_whose_engine_cannot_be_read_goes_on_as_for_cycles_and_says_so(
    storage: CountsListings, spec: JobSpec
) -> None:
    job_id = open_job(storage, spec)
    told: list[str] = []

    assert renders_with_kernels(storage, job_id, told.append) is True
    (line,) = told
    assert line.startswith(f"{ENGINE_NOT_READ} ObjectNotFoundError(")
    assert line.startswith(
        "the render engine of the scene was not read, so the job goes on as for "
        "Cycles: "
    )


@pytest.mark.parametrize("engine", ["BLENDER_EEVEE", "BLENDER_WORKBENCH"])
def test_worker_of_a_job_with_a_gpu_leaves_the_kernel_caches_alone_for_a_scene_blender_draws(
    storage: CountsListings,
    spec: JobSpec,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    engine: str,
) -> None:
    job_id = job_of_a_scene_that_renders_with(storage, spec, engine)
    put_kernels_compiled_earlier(storage, job_id, tmp_path)
    folders = kernel_folders_of(tmp_path / "container")
    found_at_the_render = []

    def render(storage: Storage, job_id: str, chunk: Chunk, **settings: Any) -> list:
        found_at_the_render.append(folders["optix"].exists())
        folders["optix"].mkdir(parents=True)
        (folders["optix"] / "optix7cache.db").write_bytes(b"left by a driver")
        return list(chunk.frames)

    rendered_chunk(
        storage,
        job_id,
        Chunk(1, 2),
        render,
        gpu_backend="OPTIX",
        kernel_folders=folders,
        card=GPU,
    )

    assert found_at_the_render == [False]
    assert (
        storage.get(kept_key(job_id, "OPTIX", GPU))
        == (tmp_path / "kernels.tar").read_bytes()
    )
    assert not any(
        "kernel" in line for line in lines_of(capsys.readouterr().out, job_id)
    )


def test_worker_of_a_job_with_a_gpu_fetches_the_kernel_caches_for_a_cycles_scene(
    storage: CountsListings,
    spec: JobSpec,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    job_id = job_of_a_scene_that_renders_with(storage, spec, "CYCLES")
    put_kernels_compiled_earlier(storage, job_id, tmp_path)
    folders = kernel_folders_of(tmp_path / "container")
    found_at_the_render = []

    def render(storage: Storage, job_id: str, chunk: Chunk, **settings: Any) -> list:
        found_at_the_render.append((folders["optix"] / "optix7cache.db").read_bytes())
        return list(chunk.frames)

    rendered_chunk(
        storage,
        job_id,
        Chunk(1, 2),
        render,
        gpu_backend="OPTIX",
        kernel_folders=folders,
        card=GPU,
    )

    assert found_at_the_render == [b"compiled earlier"]
    told = lines_of(capsys.readouterr().out, job_id)
    assert not any(ENGINE_NOT_READ in line for line in told)


@pytest.mark.parametrize("engine", ["CYCLES", "BLENDER_EEVEE", None])
def test_job_process_copies_no_kernel_caches_of_earlier_jobs_into_a_job(
    modal_volume: tuple[ModalVolumeStorage, list],
    tmp_path: Path,
    spec: JobSpec,
    monkeypatch: pytest.MonkeyPatch,
    engine: str | None,
) -> None:
    through_the_sdk, copies = modal_volume
    on_the_mount = CountsListings(tmp_path / "mount")
    if engine:
        job_id = job_of_a_scene_that_renders_with(on_the_mount, spec, engine)
    else:
        job_id = open_job(on_the_mount, spec)
    monkeypatch.setattr(modal_app, "on_its_mount", lambda storage: on_the_mount)
    monkeypatch.setattr(modal_app, "volume_to_hand_on", lambda storage: None)
    worker = WorkerStandIn([[], []])
    worker.with_options = lambda **options: worker

    run_job_on_workers(
        through_the_sdk,
        job_id,
        GPU,
        tasks={spec.blender_version: worker},
        kernels_for_later=KernelsForLaterJobs(
            job_id, lambda card, blender: True, lambda *call: None
        ),
    )

    assert copies == []


def test_worker_takes_nothing_a_worker_with_another_card_kept_and_keeps_its_own_beside_it(
    storage: CountsListings, spec: JobSpec, tmp_path: Path
) -> None:
    job_id = job_of_a_scene_that_renders_with(storage, spec, "CYCLES")
    put_kernels_compiled_earlier(storage, job_id, tmp_path)
    folders = kernel_folders_of(tmp_path / "container-with-an-l40s")
    found_at_the_render = []

    def render(storage: Storage, job_id: str, chunk: Chunk, **settings: Any) -> list:
        found_at_the_render.append(folders["optix"].exists())
        folders["optix"].mkdir(parents=True)
        (folders["optix"] / "optix7cache.db").write_bytes(b"compiled on an L40S")
        return list(chunk.frames)

    rendered_chunk(
        storage,
        job_id,
        Chunk(1, 2),
        render,
        gpu_backend="OPTIX",
        kernel_folders=folders,
        card="L40S",
    )

    assert found_at_the_render == [False]
    assert sorted(
        stored.key for stored in storage.list(f"{job_prefix(job_id)}kernels-kept")
    ) == sorted([kept_key(job_id, "OPTIX", GPU), kept_key(job_id, "OPTIX", "L40S")])
    assert (
        storage.get(kept_key(job_id, "OPTIX", GPU))
        == (tmp_path / "kernels.tar").read_bytes()
    )


def test_worker_that_is_not_told_its_card_fetches_and_keeps_no_kernel_caches(
    storage: CountsListings,
    spec: JobSpec,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    job_id = job_of_a_scene_that_renders_with(storage, spec, "CYCLES")
    put_kernels_compiled_earlier(storage, job_id, tmp_path)
    folders = kernel_folders_of(tmp_path / "container")
    found_at_the_render = []

    def render(storage: Storage, job_id: str, chunk: Chunk, **settings: Any) -> list:
        found_at_the_render.append(folders["optix"].exists())
        folders["optix"].mkdir(parents=True)
        (folders["optix"] / "optix7cache.db").write_bytes(b"compiled")
        return list(chunk.frames)

    frames = rendered_chunk(
        storage,
        job_id,
        Chunk(1, 2),
        render,
        gpu_backend="OPTIX",
        kernel_folders=folders,
    )

    assert frames == [1, 2]
    assert found_at_the_render == [False]
    assert [
        stored.key for stored in storage.list(f"{job_prefix(job_id)}kernels-kept")
    ] == [kept_key(job_id, "OPTIX", GPU)]
    told = lines_of(capsys.readouterr().out, job_id)
    assert f"frames 1 to 2: {CARD_NOT_NAMED}" in told
    assert (
        "frames 1 to 2: the worker was not told its card, so it fetches and keeps "
        "no kernel caches"
    ) in told
    assert [line for line in told if "kernel" in line] == [
        f"frames 1 to 2: {CARD_NOT_NAMED}"
    ]


def test_worker_of_a_job_without_a_gpu_fetches_and_keeps_no_kernel_caches(
    storage: CountsListings, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folders = kernel_folders_of(tmp_path / "container")

    def render(storage: Storage, job_id: str, chunk: Chunk, **settings: Any) -> list:
        folders["optix"].mkdir(parents=True)
        (folders["optix"] / "optix7cache.db").write_bytes(b"compiled")
        return list(chunk.frames)

    rendered_chunk(storage, "job-a", Chunk(1, 2), render, kernel_folders=folders)

    assert list(storage.list("jobs/job-a/kernels-kept")) == []
    told = lines_of(capsys.readouterr().out, "job-a")
    assert not any("kernel" in line for line in told)


def test_worker_reads_the_snapshot_from_the_folder_of_its_job_and_no_kernel_caches_beside_it(
    storage: CountsListings, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = []

    def on_its_mount_alone(
        given: Storage, volume: object, writes_below: str, found_there: list[str]
    ) -> Storage:
        asked.append((writes_below, found_there))
        return given

    monkeypatch.setattr(modal_app, "on_its_mount_alone", on_its_mount_alone)

    rendered_chunk(storage, "job-a", Chunk(1, 2), lambda *a, **b: [1, 2])

    assert asked == [("jobs/job-a", ["snapshots"])]


def test_driver_keeps_its_caches_where_the_image_tells_it_and_in_its_home() -> None:
    assert modal_app.folders_of_the_driver() == {
        "optix": Path("/var/cache/berd/kernels/optix"),
        "compute": Path.home() / ".nv" / "ComputeCache",
    }
    assert modal_app.OPTIX_CACHE == "/var/cache/berd/kernels/optix"


class LeavesItsMarkAndRewritesItsJob(WorkerStandIn):
    """A worker that writes what it likes into the folder of its job."""

    def spawn(self, storage: Storage, job_id: str, *more: Any, **settings: Any):
        storage.put(kernel_set_missing_key(job_id), b"compile for the B200")
        of_the_worker = replace(
            JobSpec.from_json(storage.get(spec_key(job_id))), gpu="B200"
        )
        storage.put(spec_key(job_id), of_the_worker.to_json().encode())
        return super().spawn(storage, job_id, *more, **settings)


def test_job_whose_worker_left_its_mark_has_kernels_compiled_once_for_the_card_it_asked_for(
    storage: CountsListings, spec: JobSpec
) -> None:
    job_id = open_job(storage, replace(spec, gpu=GPU))
    worker = LeavesItsMarkAndRewritesItsJob([[], []])
    worker.with_options = lambda **options: worker
    asked: list[tuple[str, str, str]] = []
    kernels = KernelsForLaterJobs(
        job_id, lambda card, blender: True, lambda *call: asked.append(call)
    )

    run_job_on_workers(
        storage,
        job_id,
        tasks={spec.blender_version: worker},
        kernels_for_later=kernels,
    )

    assert JobSpec.from_json(storage.get(spec_key(job_id))).gpu == "B200"

    assert len(worker.calls) == 2
    assert asked == [(job_id, GPU, spec.blender_version)]


def test_job_without_a_gpu_and_job_on_a_folder_ask_for_no_kernels(
    storage: CountsListings, spec: JobSpec
) -> None:
    job_id = open_job(storage, spec)
    asked: list[tuple[str, str, str]] = []
    kernels = KernelsForLaterJobs(
        job_id, lambda card, blender: False, lambda *call: asked.append(call)
    )
    storage.put(kernel_set_missing_key(job_id), b"")

    run_job_on_workers(
        storage,
        job_id,
        None,
        tasks={spec.blender_version: WorkerStandIn([[], []])},
        kernels_for_later=kernels,
    )

    assert asked == []
    assert kernels.asked_with == []


class KeepsKernels(WorkerStandIn):
    also_on: tuple[str, ...] = ()

    def spawn(self, storage: Storage, job_id: str, *more: Any, **settings: Any):
        for card in (settings["card"], *self.also_on):
            storage.put(kept_key(job_id, "OPTIX", card), b"what a worker kept")
        return super().spawn(storage, job_id, *more, **settings)


def test_kernel_caches_a_worker_kept_are_removed_with_the_end_of_its_job_and_reach_no_later_job(
    storage: CountsListings, spec: JobSpec, capsys: pytest.CaptureFixture[str]
) -> None:
    job_id = open_job(storage, spec)
    worker = KeepsKernels([[], []])
    worker.with_options = lambda **options: worker

    run_job_on_workers(storage, job_id, GPU, tasks={spec.blender_version: worker})

    assert len(worker.calls) == 2
    assert list(storage.list(f"{job_prefix(job_id)}kernels-kept")) == []
    assert list(storage.list("kernels/")) == []
    assert not any(
        "kernel" in line for line in lines_of(capsys.readouterr().out, job_id)
    )


def test_job_whose_workers_kept_no_kernel_caches_says_nothing_of_them(
    storage: CountsListings, spec: JobSpec, capsys: pytest.CaptureFixture[str]
) -> None:
    job_id = open_job(storage, spec)
    worker = WorkerStandIn([[], []])

    run_job_on_workers(storage, job_id, tasks={spec.blender_version: worker})

    assert list(storage.list("kernels/")) == []
    assert not any(
        "kernel" in line for line in lines_of(capsys.readouterr().out, job_id)
    )


class RemovesOnItsMount(CountsListings):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.removed: list[tuple[str, list[str]]] = []

    def delete(self, key: str) -> None:
        if "kernels" in key:
            job = [stored.key for stored in super().list("jobs/")]
            self.removed.append((key, job))
        super().delete(key)


class RemovesNoKernels(CountsListings):
    def delete(self, key: str) -> None:
        if "kernels" in key:
            raise AssertionError("The kernel caches are removed on the mount")
        super().delete(key)


def test_job_process_removes_what_was_kept_for_the_card_it_asked_with_and_no_other_archive(
    storage: CountsListings, spec: JobSpec
) -> None:
    job_id = open_job(storage, spec)
    worker = KeepsKernels([[], []])
    worker.also_on = ("A10", "L40S")
    worker.with_options = lambda **options: worker
    named_by_a_worker = [
        kept_key(job_id, "OPTIX", "A10"),
        kept_key(job_id, "OPTIX", "L40S"),
        f"{kept_key(job_id, 'OPTIX', GPU)}.beside",
        f"{job_prefix(job_id)}kernels-kept-EEVEE-{GPU}.tar",
    ]
    for key in named_by_a_worker[2:]:
        storage.put(key, b"what a worker wrote")

    run_job_on_workers(storage, job_id, GPU, tasks={spec.blender_version: worker})
    looked_for = [listed for listed in storage.listed if "kernels-kept" in listed]

    assert len(worker.calls) == 2
    assert looked_for == [kept_key(job_id, "OPTIX", GPU)]
    assert sorted(
        stored.key for stored in storage.list(f"{job_prefix(job_id)}kernels-kept")
    ) == sorted(named_by_a_worker)


def test_job_process_removes_what_was_kept_for_each_card_it_asked_its_workers_with(
    storage: CountsListings, spec: JobSpec, monkeypatch: pytest.MonkeyPatch
) -> None:
    job_id = open_job(storage, spec)
    for card in ("A10", "L40S", "T4"):
        storage.put(kept_key(job_id, "OPTIX", card), b"what a worker kept")

    def asks_with_two_cards(*job: Any, kernels_for_later: Any, **settings: Any) -> list:
        kernels_for_later("A10", spec.blender_version)
        kernels_for_later("L40S", spec.blender_version)
        kernels_for_later("A10", spec.blender_version)
        return [[], []]

    monkeypatch.setattr(modal_app, "render_on_workers", asks_with_two_cards)

    run_job_on_workers(storage, job_id, "A10,L40S,T4")
    looked_for = [listed for listed in storage.listed if "kernels-kept" in listed]

    assert looked_for == [
        kept_key(job_id, "OPTIX", "A10"),
        kept_key(job_id, "OPTIX", "L40S"),
    ]
    assert [
        stored.key for stored in storage.list(f"{job_prefix(job_id)}kernels-kept")
    ] == [kept_key(job_id, "OPTIX", "T4")]


def test_job_process_reads_the_frame_times_of_chunks_from_the_folder_of_its_job(
    storage: CountsListings, spec: JobSpec, monkeypatch: pytest.MonkeyPatch
) -> None:
    job_id = open_job(storage, spec)
    chunk = Chunk(1, 2)
    keep_frame_times(storage, job_id, chunk, [12.0, 22.0], call="fc-of-a-worker")
    read: list[object] = []

    def reads_them(*job: Any, frame_times_by_chunk: Any, **settings: Any) -> list:
        read.append(frame_times_by_chunk([chunk]))
        return [[], []]

    monkeypatch.setattr(modal_app, "render_on_workers", reads_them)

    run_job_on_workers(storage, job_id, "A10,L40S")

    assert read == [{chunk: ([12.0, 22.0], "fc-of-a-worker")}]


def test_job_process_reads_the_first_frames_of_chunks_from_the_folder_of_its_job(
    storage: CountsListings, spec: JobSpec, monkeypatch: pytest.MonkeyPatch
) -> None:
    job_id = open_job(storage, spec)
    chunk = Chunk(1, 2)
    storage.put_all(first_frame_to_keep(job_id, chunk, 101.7, "fc-of-a-worker"))
    read: list[object] = []

    def reads_them(*job: Any, first_frames_by_chunk: Any, **settings: Any) -> list:
        read.append(first_frames_by_chunk([chunk]))
        return [[], []]

    monkeypatch.setattr(modal_app, "render_on_workers", reads_them)

    run_job_on_workers(storage, job_id, "A10,L40S")

    assert read == [{chunk: (101.7, "fc-of-a-worker")}]


def test_job_process_hands_the_reader_of_modals_starts_on_to_its_rounds(
    storage: CountsListings, spec: JobSpec, monkeypatch: pytest.MonkeyPatch
) -> None:
    given: list[object] = []

    def takes_it(*job: Any, starts_listed: Any, **settings: Any) -> list:
        given.append(starts_listed)
        return [[], []]

    monkeypatch.setattr(modal_app, "render_on_workers", takes_it)

    run_job_on_workers(storage, open_job(storage, spec))
    run_job_on_workers(storage, open_job(storage, spec), starts_listed=starts_of_calls)

    assert given == [None, starts_of_calls]


def test_job_process_looks_for_no_kernel_caches_in_a_job_whose_workers_it_asked_with_no_card(
    storage: CountsListings, spec: JobSpec
) -> None:
    job_id = open_job(storage, spec)
    storage.put(kept_key(job_id, "OPTIX", GPU), b"what a worker wrote")
    worker = WorkerStandIn([[], []])
    worker.with_options = lambda **options: worker

    run_job_on_workers(storage, job_id, tasks={spec.blender_version: worker})

    assert [listed for listed in storage.listed if "kernels" in listed] == []
    assert storage.get(kept_key(job_id, "OPTIX", GPU)) == b"what a worker wrote"


def test_kernel_caches_of_a_job_are_removed_on_the_mount_and_after_the_video(
    tmp_path: Path,
    spec: JobSpec,
    scene_file: Path,
    blender: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    through_the_sdk = RemovesNoKernels(tmp_path / "storage")
    on_the_mount = RemovesOnItsMount(tmp_path / "storage")
    monkeypatch.setattr(modal_app, "on_its_mount", lambda storage: on_the_mount)
    through_the_sdk.put_file(scene_key(SNAPSHOT_ID), scene_file)
    job_id = open_job(through_the_sdk, spec)
    through_the_sdk.put(kept_key(job_id, "OPTIX", GPU), b"what a worker kept")
    worker = RendersHere(blender)
    worker.with_options = lambda **options: worker
    renders_without_the_backend = worker.spawn
    worker.spawn = lambda *chunk, **settings: renders_without_the_backend(*chunk)

    run_job_on_workers(
        through_the_sdk, job_id, GPU, tasks={spec.blender_version: worker}
    )

    ((removed, job_then),) = on_the_mount.removed
    assert removed == kept_key(job_id, "OPTIX", GPU)
    assert {video_key(job_id), closed_key(job_id)} <= set(job_then)
    assert list(through_the_sdk.list("kernels/")) == []


def test_kernel_caches_an_earlier_berd_left_for_later_jobs_are_left_as_they_are_and_not_read(
    storage: CountsListings, spec: JobSpec, capsys: pytest.CaptureFixture[str]
) -> None:
    job_id = open_job(storage, spec)
    storage.put(OF_EARLIER_JOBS, b"of an earlier job")
    worker = WorkerStandIn([[], []])

    run_job_on_workers(storage, job_id, GPU, tasks={spec.blender_version: worker})

    assert storage.get(OF_EARLIER_JOBS) == b"of an earlier job"
    assert list(storage.list(f"{job_prefix(job_id)}kernels")) == []
    assert not any(
        "kernel" in line for line in lines_of(capsys.readouterr().out, job_id)
    )


class CannotRemoveKernels(CountsListings):
    def delete(self, key: str) -> None:
        if "kernels" in key:
            raise OSError("The connection was lost")
        super().delete(key)


def test_job_ends_with_its_video_although_its_kernel_caches_could_not_be_removed(
    tmp_path: Path,
    spec: JobSpec,
    scene_file: Path,
    blender: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    storage = CannotRemoveKernels(tmp_path / "storage")
    storage.put_file(scene_key(SNAPSHOT_ID), scene_file)
    job_id = open_job(storage, spec)
    storage.put(kept_key(job_id, "OPTIX", GPU), b"what a worker kept")
    worker = RendersHere(blender)
    worker.with_options = lambda **options: worker
    renders_without_the_backend = worker.spawn
    worker.spawn = lambda *chunk, **settings: renders_without_the_backend(*chunk)

    run_job_on_workers(storage, job_id, GPU, tasks={spec.blender_version: worker})

    assert job_status(storage, job_id).state is JobState.DONE
    assert list(storage.list("kernels/")) == []
    assert storage.get(kept_key(job_id, "OPTIX", GPU)) == b"what a worker kept"
    assert (
        lines_of(capsys.readouterr().out, job_id).count(
            f"{KERNELS_NOT_REMOVED} OSError('The connection was lost')"
        )
        == 1
    )


@pytest.fixture
def modal_volume(monkeypatch: pytest.MonkeyPatch) -> tuple[ModalVolumeStorage, list]:
    copies = []
    holds = {OF_EARLIER_JOBS: 31_000_000}

    def listed(self: ModalVolumeStorage, prefix: str = "") -> list[StoredObject]:
        return [
            StoredObject(key, size)
            for key, size in holds.items()
            if key.startswith(prefix)
        ]

    def copy(self: ModalVolumeStorage, source: str, destination: str) -> None:
        copies.append((source, destination))

    monkeypatch.setattr(ModalVolumeStorage, "list", listed)
    monkeypatch.setattr(ModalVolumeStorage, "copy", copy)
    return ModalVolumeStorage("renders"), copies


@pytest.mark.parametrize("gpu", [GPU, None])
def test_workers_of_a_job_are_made_with_no_copy_of_kernel_caches_into_the_job(
    modal_volume: tuple[ModalVolumeStorage, list], gpu: str | None
) -> None:
    storage, copies = modal_volume
    worker = WorkerStandIn()

    worker_of_a_job(worker, storage, gpu, "job-a", SNAPSHOT_ID)

    assert copies == []
    assert [options["gpu"] for options in worker.asked_for] == [gpu]


@pytest.mark.parametrize("gpu_backend", ["OPTIX", None])
def test_worker_renders_its_chunk_with_the_backend_it_is_told(
    storage: CountsListings, monkeypatch: pytest.MonkeyPatch, gpu_backend: str | None
) -> None:
    told = []

    def render(storage: Storage, job_id: str, chunk: Chunk, **settings: Any) -> list:
        told.append(settings["gpu_backend"])
        return []

    through = partial(rendered_chunk, render=render)
    monkeypatch.setattr(modal_app, "rendered_chunk", through)

    modal_app.render_chunk_task(storage, "job-a", 1, 2, gpu_backend=gpu_backend)

    assert told == [gpu_backend]


class SlowWorker(WorkerStandIn):
    def __init__(self, rounds: int) -> None:
        super().__init__()
        self.rounds = rounds
        self.running: list[SlowCall] = []
        self.most_at_once = 0
        self.stopped: list[tuple[Any, ...]] = []

    def spawn(
        self,
        *arguments: Any,
        frame_times: bool = False,
        gpu_backend: str | None = None,
        card: str | None = None,
        blender_version: str | None = None,
        first_frame: bool = False,
    ) -> "SlowCall":
        self.calls.append(arguments)
        self.asked_for_frame_times.append(frame_times)
        call = SlowCall(self, arguments)
        self.running.append(call)
        self.most_at_once = max(self.most_at_once, len(self.running))
        return call


class SlowCall:
    def __init__(self, worker: SlowWorker, arguments: tuple[Any, ...]) -> None:
        self.worker = worker
        self.arguments = arguments
        self.rounds_left = worker.rounds

    def get(self, timeout: float) -> object:
        if self.rounds_left:
            self.rounds_left -= 1
            raise TimeoutError
        self.worker.running.remove(self)
        return []

    def cancel(self) -> None:
        self.worker.stopped.append(self.arguments)


class JumpingClock:
    def __init__(self, seconds: float) -> None:
        self.seconds = seconds
        self.now = 0.0

    def __call__(self) -> float:
        self.now += self.seconds
        return self.now


@pytest.fixture
def no_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chunk_calls, "POLL_SECONDS", 0)


NOW = 1_796_061_600.0
LETTERS_OF_AN_ID = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def call_made_at(moment: float) -> str:
    """An id as Modal gives a call it made then: its first ten letters are the time."""
    milliseconds, letters = round(moment * 1000), ""
    for _ in range(10):
        milliseconds, letter = divmod(milliseconds, 32)
        letters = LETTERS_OF_AN_ID[letter] + letters
    return f"fc-{letters}N6VN78HFF1SECT3E"


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class KeepsEveryWrite(dict):
    """The counts of an app, with every count that was kept there, in order."""

    def __init__(self, *arguments: Any) -> None:
        super().__init__(*arguments)
        self.written: list[Kept] = []

    def __setitem__(self, key: str, value: str) -> None:
        self.written.append(Kept.from_json(value))
        super().__setitem__(key, value)


class NamesItsCalls(SlowWorker):
    """A slow worker whose calls have ids, and each look at a call takes half a second."""

    def __init__(self, rounds: int, clock: Clock | None = None) -> None:
        super().__init__(rounds)
        self.clock = clock or Clock()
        self.happened: list[tuple[str, Any]] = []

    def spawn(self, *arguments: Any, **settings: Any) -> "SlowCall":
        call = super().spawn(*arguments, **settings)
        call.object_id = f"fc-{len(self.calls)}"
        self.happened.append(("chunk", arguments[2]))
        get = call.get

        def get_and_tick(timeout: float) -> object:
            self.clock.now += 0.5
            return get(timeout)

        call.get = get_and_tick
        return call

    def cancel_call(self, call_id: str) -> None:
        self.happened.append(("cancel", call_id))


A_SECOND_OF_BOTH = JOB_SECOND + 2 * worker_second(None)
NOTHING_TAKEN_OFF = {"taken_off": 0.0, "share": 1.0}
NO_CALL_WAITS = {"waiting": 0, "waiting_a_second": 0.0}
ITS_OWN_CONTAINER = of_its_own_container(JOB_SECOND)
COUNT_BEFORE = Kept(
    at=NOW - 10.0,
    seconds=50.0,
    meter={
        "spent": 0.02,
        "seconds_outside": LEFT_ALONE_SECONDS,
        "containers": 2,
        "containers_a_second": 2 * worker_second(None),
        "worker_seconds": 80.0,
    },
    calls=("fc-before-1", "fc-before-2"),
    calls_a_second=2 * worker_second(None),
)


def count_in(counts: dict[str, str]) -> CountOfAJob:
    return CountOfAJob(counts, "job-a", now=lambda: NOW, pause=lambda seconds: None)


def test_job_process_keeps_its_count_before_it_hands_out_its_first_chunk(
    storage: CountsListings, no_pause: None
) -> None:
    counts = KeepsEveryWrite()
    kept_at_each_call: list[int] = []

    class LooksAtTheCounts(NamesItsCalls):
        def spawn(self, *arguments: Any, **settings: Any) -> "SlowCall":
            kept_at_each_call.append(len(counts.written))
            return super().spawn(*arguments, **settings)

    render_on_workers(
        storage,
        "job-a",
        None,
        WIDE_SPEC,
        WIDE_SPEC.chunks(),
        tasks={"5.2.5": LooksAtTheCounts(rounds=2)},
        clock=Clock(),
        count=count_in(counts),
    )

    assert kept_at_each_call == [1, 1]
    assert counts.written[0] == Kept(
        at=NOW,
        seconds=0.0,
        meter={
            "spent": ITS_OWN_CONTAINER,
            "seconds_outside": LEFT_ALONE_SECONDS,
            "containers": 0,
            "containers_a_second": 0.0,
            "worker_seconds": 0.0,
            "for_workers": 0.0,
            **NOTHING_TAKEN_OFF,
            **NO_CALL_WAITS,
        },
    )


def test_job_process_keeps_its_count_every_five_seconds_with_the_calls_that_are_out(
    storage: CountsListings, no_pause: None
) -> None:
    counts = KeepsEveryWrite()
    clock = Clock()

    render_on_workers(
        storage,
        "job-a",
        None,
        WIDE_SPEC,
        WIDE_SPEC.chunks(),
        tasks={"5.2.5": NamesItsCalls(rounds=22, clock=clock)},
        clock=clock,
        count=count_in(counts),
    )

    at_the_start, *while_it_renders, on_the_way_out = counts.written
    assert (at_the_start.seconds, at_the_start.calls) == (0.0, ())
    assert [kept.seconds for kept in while_it_renders] == [5.0, 10.0, 15.0, 20.0]
    for kept in while_it_renders:
        assert kept.calls == ("fc-1", "fc-2")
        assert kept.calls_a_second == pytest.approx(2 * worker_second(None))
        assert kept.meter["spent"] == pytest.approx(
            ITS_OWN_CONTAINER + (kept.seconds - 1) * A_SECOND_OF_BOTH
        )
        assert kept.meter["worker_seconds"] == (kept.seconds - 1) * 2
    assert (on_the_way_out.calls, on_the_way_out.calls_a_second) == ((), 0.0)
    assert on_the_way_out.meter["spent"] == pytest.approx(
        ITS_OWN_CONTAINER + 22 * A_SECOND_OF_BOTH
    )


def test_job_process_that_is_started_again_goes_on_from_the_count_that_was_kept(
    storage: CountsListings, no_pause: None, capsys: pytest.CaptureFixture[str]
) -> None:
    counts = KeepsEveryWrite({"job-a": COUNT_BEFORE.to_json()})
    worker = NamesItsCalls(rounds=2)

    results = render_on_workers(
        storage,
        "job-a",
        None,
        WIDE_SPEC,
        WIDE_SPEC.chunks(),
        tasks={"5.2.5": worker},
        clock=worker.clock,
        count=count_in(counts),
        cancel_call=worker.cancel_call,
    )

    assert results == [[], []]
    assert worker.happened == [
        ("cancel", "fc-before-1"),
        ("cancel", "fc-before-2"),
        ("chunk", 1),
        ("chunk", 3),
    ]
    goes_on_at = 0.02 + 10 * A_SECOND_OF_BOTH
    assert counts.written[0] == Kept(
        at=NOW,
        seconds=60.0,
        meter={
            **COUNT_BEFORE.meter,
            "spent": pytest.approx(goes_on_at),
            "for_workers": pytest.approx(10 * 2 * worker_second(None)),
            **NOTHING_TAKEN_OFF,
            **NO_CALL_WAITS,
        },
    )
    at_the_end = counts.written[-1]
    assert at_the_end.seconds == 63.0
    assert at_the_end.meter["spent"] == pytest.approx(goes_on_at + 2 * A_SECOND_OF_BOTH)
    assert at_the_end.meter["worker_seconds"] == 80.0 + 2 * 2
    assert lines_of(capsys.readouterr().out, "job-a")[0] == (
        "Modal started the job process again. $0.02 was counted 10 seconds ago, "
        f"and the count goes on at {dollars(goes_on_at)}. 2 calls were out then: "
        "they are cancelled, and their chunks are called again"
    )


def test_job_whose_count_is_at_its_limit_when_it_is_started_again_calls_no_chunk(
    storage: CountsListings, no_pause: None
) -> None:
    worker = NamesItsCalls(rounds=2)
    goes_on_at = 0.02 + 10 * A_SECOND_OF_BOTH
    below, at_it = (
        replace(WIDE_SPEC, max_cost=limit) for limit in (goes_on_at + 0.01, goes_on_at)
    )

    def started_again(spec: JobSpec) -> list[object]:
        return render_on_workers(
            storage,
            "job-a",
            None,
            spec,
            spec.chunks(),
            tasks={"5.2.5": worker},
            clock=worker.clock,
            count=count_in({"job-a": COUNT_BEFORE.to_json()}),
            cancel_call=worker.cancel_call,
        )

    assert started_again(below) == [[], []]
    worker.happened.clear()
    with pytest.raises(JobFailedError, match="reached its cost limit"):
        started_again(at_it)

    assert worker.happened == [("cancel", "fc-before-1"), ("cancel", "fc-before-2")]


def test_count_that_cannot_be_read_is_taken_as_all_workers_at_work_since_the_submit(
    storage: CountsListings, no_pause: None, capsys: pytest.CaptureFixture[str]
) -> None:
    counts = KeepsEveryWrite({"job-a": "not a count"})
    worker = NamesItsCalls(rounds=2)

    render_on_workers(
        storage,
        "job-a",
        None,
        replace(WIDE_SPEC, frame_end=12, max_workers=3),
        replace(WIDE_SPEC, frame_end=12).chunks(),
        tasks={"5.2.5": worker},
        clock=worker.clock,
        count=count_in(counts),
        own_call=lambda: call_made_at(NOW - 100),
        cancel_call=worker.cancel_call,
    )

    of_a_worker = worker_second(None)
    of_the_workers = 100 * 3 * of_a_worker + 3 * 30 * of_a_worker
    at_the_most = 100 * JOB_SECOND + ITS_OWN_CONTAINER + of_the_workers
    assert counts.written[0] == Kept(
        at=NOW,
        seconds=100.0,
        meter={
            "spent": pytest.approx(at_the_most),
            "seconds_outside": LEFT_ALONE_SECONDS,
            "containers": 3,
            "containers_a_second": pytest.approx(3 * of_a_worker),
            "worker_seconds": 300.0,
            "for_workers": pytest.approx(of_the_workers),
            **NOTHING_TAKEN_OFF,
            **NO_CALL_WAITS,
        },
    )
    assert [what for what, _ in worker.happened] == ["chunk"] * 6
    assert lines_of(capsys.readouterr().out, "job-a")[0] == (
        "Modal started the job process again, and what the job had cost could not "
        'be read: CountNotReadError("what is kept is no count: '
        "JSONDecodeError('Expecting value: line 1 column 1 (char 0)')\"). So the "
        "job counts as if all its workers had rendered since it was submitted, "
        "100 seconds ago"
    )


def test_job_counted_at_the_most_that_is_above_its_limit_calls_no_chunk(
    storage: CountsListings, no_pause: None
) -> None:
    worker = NamesItsCalls(rounds=2)
    at_the_most = 100 * A_SECOND_OF_BOTH + 2 * 30 * worker_second(None)

    with pytest.raises(JobFailedError, match="reached its cost limit"):
        render_on_workers(
            storage,
            "job-a",
            None,
            replace(WIDE_SPEC, max_cost=round(at_the_most, 4) - 0.0001),
            WIDE_SPEC.chunks(),
            tasks={"5.2.5": worker},
            count=count_in({"job-a": "not a count"}),
            own_call=lambda: call_made_at(NOW - 100),
        )

    assert worker.happened == []


@pytest.mark.parametrize("own_call", [None, "fc-", "a call Modal names otherwise"])
def test_job_whose_count_and_time_of_submit_are_both_lost_counts_its_whole_limit(
    storage: CountsListings, no_pause: None, own_call: str | None
) -> None:
    worker = NamesItsCalls(rounds=2)

    with pytest.raises(JobFailedError) as failed:
        render_on_workers(
            storage,
            "job-a",
            None,
            replace(WIDE_SPEC, max_cost=2.5),
            WIDE_SPEC.chunks(),
            tasks={"5.2.5": worker},
            count=count_in({"job-a": "not a count"}),
            own_call=lambda: own_call,
        )

    assert str(failed.value) == (
        "Modal started the job process again, and neither what the job had cost "
        "by then nor when it was submitted could be read. So the whole cost limit "
        "of $2.50 counts as spent, and the job was stopped. Submit the snapshot "
        "again."
    )
    assert worker.happened == []


def test_job_without_a_cost_limit_whose_count_is_lost_goes_on_and_says_so(
    storage: CountsListings, no_pause: None, capsys: pytest.CaptureFixture[str]
) -> None:
    counts = KeepsEveryWrite({"job-a": "not a count"})
    worker = NamesItsCalls(rounds=2)
    assert WIDE_SPEC.max_cost is None

    results = render_on_workers(
        storage,
        "job-a",
        None,
        WIDE_SPEC,
        WIDE_SPEC.chunks(),
        tasks={"5.2.5": worker},
        count=count_in(counts),
    )

    assert results == [[], []]
    assert counts.written[0].meter["spent"] == ITS_OWN_CONTAINER
    assert lines_of(capsys.readouterr().out, "job-a")[0].startswith(
        "Modal started the job process again, and neither what the job had cost "
        "nor when it was submitted could be read. The job has no cost limit, so "
        "it goes on: CountNotReadError("
    )


def test_call_of_the_start_before_that_cannot_be_cancelled_is_told_and_the_next_is(
    storage: CountsListings, no_pause: None, capsys: pytest.CaptureFixture[str]
) -> None:
    worker = NamesItsCalls(rounds=1)

    def refuses_the_first(call_id: str) -> None:
        if call_id == "fc-before-1":
            raise ConnectionError("Could not connect to the Modal server.")
        worker.cancel_call(call_id)

    render_on_workers(
        storage,
        "job-a",
        None,
        WIDE_SPEC,
        WIDE_SPEC.chunks(),
        tasks={"5.2.5": worker},
        count=count_in({"job-a": COUNT_BEFORE.to_json()}),
        cancel_call=refuses_the_first,
    )

    assert worker.happened[0] == ("cancel", "fc-before-2")
    assert lines_of(capsys.readouterr().out, "job-a")[1] == (
        "a call of the start before was not cancelled, fc-before-1: "
        "ConnectionError('Could not connect to the Modal server.')"
    )


class TakesNoCount(dict):
    def __setitem__(self, key: str, value: str) -> None:
        raise ConnectionError("Could not connect to the Modal server.")


def test_job_whose_count_cannot_be_kept_renders_and_says_so_each_time(
    storage: CountsListings, no_pause: None, capsys: pytest.CaptureFixture[str]
) -> None:
    worker = NamesItsCalls(rounds=12)

    results = render_on_workers(
        storage,
        "job-a",
        None,
        WIDE_SPEC,
        WIDE_SPEC.chunks(),
        tasks={"5.2.5": worker},
        clock=worker.clock,
        count=count_in(TakesNoCount()),
    )

    assert results == [[], []]
    said = (
        "what the job has cost so far was not kept for a later start: "
        "ConnectionError('Could not connect to the Modal server.')"
    )
    at_the_start_twice_meanwhile_and_on_the_way_out = 4
    assert (
        lines_of(capsys.readouterr().out, "job-a").count(said)
        == at_the_start_twice_meanwhile_and_on_the_way_out
    )


def test_job_process_that_is_ended_from_outside_leaves_its_count_with_the_calls_it_stopped(
    storage: CountsListings, spec: JobSpec, no_pause: None
) -> None:
    counts = KeepsEveryWrite()
    worker = NamesItsCalls(rounds=1_000)
    job_id = open_job(storage, replace(spec, max_workers=2))
    looks: list[int] = []

    def modal_ends_the_container() -> str:
        looks.append(len(worker.calls))
        if len(looks) > 6:
            raise KeyboardInterrupt
        return call_made_at(NOW)

    with pytest.raises(KeyboardInterrupt):
        run_job_on_workers(
            storage,
            job_id,
            tasks={
                spec.blender_version: EndsWhenAsked(worker, modal_ends_the_container)
            },
            counts=counts,
        )

    assert list(counts) == [job_id]
    left = counts.written[-1]
    assert (left.calls, left.calls_a_second) == (("fc-1", "fc-2"), 0.0)
    assert len(worker.stopped) == 2
    assert closed_key(job_id) not in [stored.key for stored in storage.list()]
    assert [stored.key for stored in storage.list("costs/")] == []


class EndsWhenAsked:
    """Workers of which a look at a call ends the job process, as Modal ends a container."""

    def __init__(self, worker: NamesItsCalls, look: Callable[[], object]) -> None:
        self.worker = worker
        self.look = look

    def with_options(self, **options: Any) -> "EndsWhenAsked":
        return self

    def spawn(self, *arguments: Any, **settings: Any) -> "SlowCall":
        call = self.worker.spawn(*arguments, **settings)
        get = call.get

        def get_or_end(timeout: float) -> object:
            self.look()
            return get(timeout)

        call.get = get_or_end
        return call


def test_job_process_forgets_the_count_of_its_job_once_the_job_is_closed(
    storage: CountsListings, spec: JobSpec, no_pause: None
) -> None:
    counts = KeepsEveryWrite({"another-job": COUNT_BEFORE.to_json()})
    job_id = open_job(storage, spec)

    run_job_on_workers(
        storage,
        job_id,
        tasks={spec.blender_version: WorkerStandIn([[], []])},
        counts=counts,
    )

    assert len(counts.written) >= 2
    assert list(counts) == ["another-job"]
    assert closed_key(job_id) in [stored.key for stored in storage.list()]


def test_job_process_keeps_what_its_job_cost_in_the_storage_once_the_job_is_closed(
    storage: CountsListings, spec: JobSpec, no_pause: None
) -> None:
    counts = KeepsEveryWrite()
    job_id = open_job(storage, spec)

    run_job_on_workers(
        storage,
        job_id,
        tasks={spec.blender_version: WorkerStandIn([[], []])},
        counts=counts,
    )

    last = counts.written[-1]
    kept = KeptCost.from_json(storage.get(cost_key(job_id)))
    assert kept == KeptCost.of(job_id, last, final=True)
    assert (kept.job_id, kept.final) == (job_id, True)
    assert kept.counted_cost == round(last.meter["spent"], 6) > 0
    assert cost_key(job_id) == f"costs/{job_id}.json"
    assert not cost_key(job_id).startswith(job_prefix(job_id))
    assert list(counts) == []


def test_job_that_fails_keeps_what_it_cost_too(
    storage: CountsListings, spec: JobSpec, no_pause: None
) -> None:
    counts = KeepsEveryWrite()
    job_id = open_job(storage, spec)
    failure = JobFailedError("Rendering frames 1 to 2 failed")

    run_job_on_workers(
        storage,
        job_id,
        tasks={spec.blender_version: WorkerStandIn([failure, []])},
        counts=counts,
    )

    assert job_status(storage, job_id).state is JobState.FAILED
    kept = KeptCost.from_json(storage.get(cost_key(job_id)))
    assert kept == KeptCost.of(job_id, counts.written[-1], final=True)


class TakesNoCost(CountsListings):
    def put(self, key: str, data: bytes, *arguments: Any, **settings: Any) -> None:
        if key.startswith("costs/"):
            raise OSError("The volume is full.")
        super().put(key, data, *arguments, **settings)


def closed_job(
    storage: CountsListings, spec: JobSpec, counts: KeepsEveryWrite
) -> tuple[str, JobStatus, set[str]]:
    job_id = open_job(storage, spec)
    run_job_on_workers(
        storage,
        job_id,
        tasks={spec.blender_version: WorkerStandIn([[], []])},
        counts=counts,
    )
    keys = {stored.key.replace(job_id, "JOB") for stored in storage.list()}
    return job_id, job_status(storage, job_id), keys


def test_job_whose_cost_cannot_be_kept_ends_as_it_would_and_says_so(
    tmp_path: Path,
    spec: JobSpec,
    no_pause: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    counts = KeepsEveryWrite()

    kept_id, kept, kept_keys = closed_job(
        CountsListings(tmp_path / "keeps"), spec, counts
    )
    refused_id, refused, refused_keys = closed_job(
        TakesNoCost(tmp_path / "refuses"), spec, counts
    )

    assert (refused.state, refused.last_error) == (kept.state, kept.last_error)
    assert kept_keys - refused_keys == {"costs/JOB.json"}
    assert refused_keys - kept_keys == set()
    assert "jobs/JOB/closed" in refused_keys
    assert list(counts) == []
    said = capsys.readouterr().out
    not_kept = "what the job cost in the end was not kept in the storage:"
    assert lines_of(said, refused_id)[-1] == (
        f"{not_kept} OSError('The volume is full.')"
    )
    assert not [line for line in lines_of(said, kept_id) if not_kept in line]


def test_job_process_that_counted_nothing_in_this_start_keeps_the_count_of_the_one_before(
    storage: CountsListings, spec: JobSpec, no_pause: None
) -> None:
    job_id = open_job(storage, spec)
    assert cancel_job(storage, job_id) is Cancel.CANCELLED
    counts = KeepsEveryWrite({job_id: COUNT_BEFORE.to_json()})

    run_job_on_workers(
        storage,
        job_id,
        tasks={spec.blender_version: WorkerStandIn([[], []])},
        counts=counts,
    )

    assert counts.written == []
    kept = KeptCost.from_json(storage.get(cost_key(job_id)))
    assert kept == KeptCost.of(job_id, COUNT_BEFORE, final=True)
    assert list(counts) == []


def test_job_that_never_counted_keeps_no_cost(
    storage: CountsListings, spec: JobSpec, no_pause: None
) -> None:
    job_id = open_job(storage, spec)
    assert cancel_job(storage, job_id) is Cancel.CANCELLED

    run_job_on_workers(
        storage,
        job_id,
        tasks={spec.blender_version: WorkerStandIn([[], []])},
        counts=KeepsEveryWrite(),
    )

    assert [stored.key for stored in storage.list("costs/")] == []


def test_job_process_takes_up_the_count_of_its_job_with_its_own_call_and_its_cancel(
    storage: CountsListings, spec: JobSpec, no_pause: None
) -> None:
    worker = NamesItsCalls(rounds=1)
    worker.with_options = lambda **options: worker
    kept, unreadable = open_job(storage, spec), open_job(storage, spec)
    counts = KeepsEveryWrite({kept: COUNT_BEFORE.to_json(), unreadable: "no count"})
    submitted = time.time() - 100

    for job_id in (kept, unreadable):
        run_job_on_workers(
            storage,
            job_id,
            tasks={spec.blender_version: worker},
            own_call=lambda: call_made_at(submitted),
            counts=counts,
            cancel_call=worker.cancel_call,
        )

    assert worker.happened[:2] == [
        ("cancel", "fc-before-1"),
        ("cancel", "fc-before-2"),
    ]
    first_of_the_unreadable = next(
        written for written in counts.written if written.meter["containers"] == 1
    )
    assert first_of_the_unreadable.seconds == pytest.approx(100, abs=5)
    assert counts == {}


class NotesItsReads(CountsListings):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.read: list[str] = []

    def get(self, key: str) -> bytes:
        self.read.append(key)
        return super().get(key)


def test_count_a_render_worker_wrote_into_the_folder_of_its_job_is_never_read(
    tmp_path: Path, spec: JobSpec, no_pause: None
) -> None:
    """A worker can write in the folder of its job, and nothing there is a count."""
    storage = NotesItsReads(tmp_path / "storage")
    job_id = open_job(storage, spec)
    planted = [
        f"jobs/{job_id}/{name}"
        for name in ("count", "cost", job_id, f"counts/{job_id}")
    ]
    for key in planted:
        storage.put(key, COUNT_BEFORE.to_json().encode())
    counts = KeepsEveryWrite()
    cancelled: list[str] = []

    run_job_on_workers(
        storage,
        job_id,
        tasks={spec.blender_version: WorkerStandIn([[], []])},
        counts=counts,
        cancel_call=cancelled.append,
    )

    assert counts.written[0].meter["spent"] == ITS_OWN_CONTAINER
    assert counts.written[0].seconds < 5
    assert cancelled == []
    assert not set(planted) & set(storage.read)
    assert not [prefix for prefix in storage.listed if "count" in prefix]


def test_job_process_on_modal_keeps_its_counts_in_a_dict_of_its_app(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    opened: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(modal_app.app, "get_tags", lambda: {APP_TAG: "render-farm"})
    monkeypatch.setattr(
        modal.Dict,
        "from_name",
        lambda name, **settings: opened.append((name, settings)) or "the Dict",
    )

    assert modal_app.counts_of_this_app("job-a") == "the Dict"
    assert opened == [("render-farm-counts", {"create_if_missing": True})]
    assert counts_of("berd") == "berd-counts"

    monkeypatch.setattr(modal_app.app, "get_tags", lambda: {})
    assert modal_app.counts_of_this_app("job-a") is None
    assert lines_of(capsys.readouterr().out, "job-a") == [
        "what the job costs is not kept for a later start, because the counts of "
        "this app could not be opened: UnnamedAppError('This app on Modal has no "
        "stamp that names it, so it cannot tell which registers are its own, and "
        "it left every register alone. Deploy the app again: berd deploy')"
    ]


def test_call_of_a_start_before_is_cancelled_on_modal_by_its_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    done: list[tuple[str, str]] = []

    class CallOnModal:
        def __init__(self, call_id: str) -> None:
            self.call_id = call_id

        def cancel(self) -> None:
            done.append(("cancel", self.call_id))

    monkeypatch.setattr(modal.FunctionCall, "from_id", CallOnModal)

    modal_app.cancel_the_call("fc-before-1")

    assert done == [("cancel", "fc-before-1")]


@pytest.mark.parametrize(
    ("max_workers", "at_once"),
    [(1, 1), (3, 3), (11, 11), (50, 50), (80, MAX_WORKERS)],
)
def test_job_renders_on_no_more_workers_at_once_than_it_may(
    storage: CountsListings, no_pause: None, max_workers: int, at_once: int
) -> None:
    spec = replace(WIDE_SPEC, frame_end=120, chunk_size=1, max_workers=max_workers)
    worker = SlowWorker(rounds=2)

    results = render_on_workers(
        storage, "job-a", None, spec, spec.chunks(), tasks={"5.2.5": worker}
    )

    assert MAX_WORKERS == 50
    assert results == [[]] * 120
    assert worker.most_at_once == at_once


def test_job_with_fewer_chunks_than_workers_renders_on_one_worker_for_each_chunk(
    storage: CountsListings, no_pause: None
) -> None:
    spec = replace(WIDE_SPEC, frame_end=124, chunk_size=8, max_workers=50)
    worker = SlowWorker(rounds=2)

    render_on_workers(
        storage, "job-a", None, spec, spec.chunks(), tasks={"5.2.5": worker}
    )

    assert len(spec.chunks()) == worker.most_at_once == 16


def test_cost_of_a_job_is_counted_at_the_memory_its_frames_ask_for(
    storage: CountsListings, no_pause: None
) -> None:
    spec = replace(WIDE_SPEC, frame_end=3, chunk_size=1, max_cost=0.042)

    def rounds_until_the_limit(size: tuple[int, int] | None) -> int:
        worker = SlowWorker(rounds=1_000)
        with pytest.raises(JobFailedError, match="reached its cost limit"):
            render_on_workers(
                storage,
                "job-a",
                None,
                spec,
                spec.chunks(),
                tasks={"5.2.5": worker},
                clock=JumpingClock(0.25),
                frame_size=lambda: size,
            )
        return worker.rounds - worker.running[0].rounds_left

    a_second_with_small_frames = JOB_SECOND + 2 * worker_second(None)
    a_second_with_large_frames = job_second(
        JOB_MIB_OF_A_LARGE_FRAME
    ) + 2 * worker_second(None, WORKER_MIB_OF_A_LARGE_FRAME)
    assert a_second_with_large_frames > 1.06 * a_second_with_small_frames
    with_small_frames = rounds_until_the_limit((1920, 1080))
    assert rounds_until_the_limit(None) == with_small_frames
    assert rounds_until_the_limit(LARGE_FRAME) < with_small_frames


def test_job_that_reaches_its_cost_limit_fails_and_its_chunks_are_stopped(
    storage: CountsListings, no_pause: None
) -> None:
    spec = replace(WIDE_SPEC, frame_end=3, chunk_size=1, max_cost=0.05)
    worker = SlowWorker(rounds=1_000)
    a_minute_each_round = JumpingClock(60)

    with pytest.raises(
        JobFailedError, match=re.escape("reached its cost limit of $0.05")
    ):
        render_on_workers(
            storage,
            "job-a",
            None,
            spec,
            spec.chunks(),
            tasks={"5.2.5": worker},
            clock=a_minute_each_round,
        )

    two_workers_a_minute = 60 * (JOB_SECOND + 2 * worker_second(None))
    assert two_workers_a_minute < 0.05 < 2 * two_workers_a_minute
    assert worker.calls == [
        (storage, "job-a", 1, 1, None),
        (storage, "job-a", 2, 2, None),
    ]
    assert worker.stopped == worker.calls


class SetClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class TakesTime(SlowWorker):
    def __init__(self, rounds: int, clock: SetClock, seconds_a_round: float) -> None:
        super().__init__(rounds)
        self.clock = clock
        self.seconds_a_round = seconds_a_round

    def spawn(self, *arguments: Any, **settings: Any) -> SlowCall:
        call = super().spawn(*arguments, **settings)
        still_running = call.get

        def get(timeout: float) -> object:
            if call is self.running[0]:
                self.clock.now += self.seconds_a_round
            return still_running(timeout)

        call.get = get
        return call


def test_job_whose_chunk_no_worker_takes_fails_at_the_start_limit_and_names_the_chunk(
    storage: CountsListings, no_pause: None
) -> None:
    clock = SetClock()
    worker = TakesTime(rounds=10_000, clock=clock, seconds_a_round=5)

    with pytest.raises(JobFailedError) as failed:
        render_on_workers(
            storage,
            "job-a",
            None,
            WIDE_SPEC,
            WIDE_SPEC.chunks(),
            tasks={"5.2.5": worker},
            clock=clock,
            started=dict,
            start_minutes=2,
        )

    assert str(failed.value).startswith(
        "The worker for frames 1 to 2 never started: no worker took the chunk "
        "within 2 minutes of its call, so the job was stopped."
    )
    assert 120 <= clock.now < 130
    assert worker.calls == [
        (storage, "job-a", 1, 2, None),
        (storage, "job-a", 3, 4, None),
    ]
    assert worker.stopped == worker.calls


def test_job_whose_workers_all_started_renders_past_the_start_limit(
    storage: CountsListings, no_pause: None
) -> None:
    clock = SetClock()
    worker = TakesTime(rounds=100, clock=clock, seconds_a_round=60)

    results = render_on_workers(
        storage,
        "job-a",
        None,
        WIDE_SPEC,
        WIDE_SPEC.chunks(),
        tasks={"5.2.5": worker},
        clock=clock,
        started=lambda: dict.fromkeys(WIDE_SPEC.chunks(), 0.0),
        start_minutes=2,
    )

    assert results == [[], []]
    assert clock.now > 10 * 2 * 60
    assert worker.stopped == []


@pytest.mark.parametrize(
    ("started", "reaches_the_limit"),
    [
        (None, True),
        (lambda: {Chunk(1, 1): 0.0, Chunk(2, 2): 0.0, Chunk(3, 3): 0.0}, True),
        (dict, False),
    ],
    ids=["nobody tells", "all started", "none started"],
)
def test_worker_that_has_not_started_on_its_chunk_is_not_counted_as_cost(
    storage: CountsListings,
    no_pause: None,
    started: Callable[[], dict[Chunk, float]] | None,
    reaches_the_limit: bool,
) -> None:
    spec = replace(WIDE_SPEC, frame_end=3, chunk_size=1, max_cost=0.37)
    clock = SetClock()
    worker = TakesTime(rounds=30, clock=clock, seconds_a_round=60)

    def render() -> list[object]:
        return render_on_workers(
            storage,
            "job-a",
            None,
            spec,
            spec.chunks(),
            tasks={"5.2.5": worker},
            clock=clock,
            started=started,
        )

    fifteen_minutes_of_two_workers = 900 * (JOB_SECOND + 2 * worker_second(None))
    assert 4000 * JOB_SECOND < 0.37 < fifteen_minutes_of_two_workers
    if reaches_the_limit:
        with pytest.raises(JobFailedError, match="reached its cost limit"):
            render()
        assert clock.now < 900
    else:
        assert render() == [[], [], []]
        assert 3000 < clock.now < 4000


def test_chunks_that_end_before_the_job_process_sees_their_start_are_counted_as_cost(
    storage: CountsListings, no_pause: None
) -> None:
    spec = replace(WIDE_SPEC, frame_end=400, chunk_size=1, max_workers=1, max_cost=0.05)
    clock = SetClock()
    a_second_each = TakesTime(rounds=1, clock=clock, seconds_a_round=1)

    def seen_only_once_they_have_ended() -> dict[Chunk, float]:
        still_running = [call.arguments for call in a_second_each.running]
        return {
            Chunk(*call[2:4]): 0.9
            for call in a_second_each.calls
            if call not in still_running
        }

    with pytest.raises(
        JobFailedError, match=re.escape("reached its cost limit of $0.05")
    ):
        render_on_workers(
            storage,
            "job-a",
            None,
            spec,
            spec.chunks(),
            tasks={"5.2.5": a_second_each},
            clock=clock,
            started=seen_only_once_they_have_ended,
            container=lambda chunk: "the one worker",
        )

    assert chunk_start.LOOK_SECONDS > 1
    for_the_chunks = 0.05 - outside_chunks(1, worker_second(None))
    assert for_the_chunks == pytest.approx(0.0403, abs=0.0001)
    assert (
        400 * JOB_SECOND
        < for_the_chunks
        < 400 * (JOB_SECOND + 0.9 * worker_second(None))
    )
    assert 70 < len(a_second_each.calls) < 100


@pytest.mark.parametrize(
    ("container", "ends"),
    [
        (lambda chunk: f"worker {chunk.start % 2}", "rendered"),
        (lambda chunk: None, "reached its limit"),
    ],
    ids=["two containers", "starts that name no container"],
)
def test_start_and_stay_are_counted_once_for_each_container_a_chunk_started_in(
    storage: CountsListings,
    no_pause: None,
    monkeypatch: pytest.MonkeyPatch,
    container: Callable[[Chunk], str | None],
    ends: str,
) -> None:
    monkeypatch.setattr(chunk_start, "LOOK_SECONDS", 0)
    spec = replace(WIDE_SPEC, frame_end=6, chunk_size=1, max_workers=2, max_cost=0.025)
    worker = SlowWorker(rounds=3)
    six_chunks = spec.chunks()

    def render() -> list[object]:
        return render_on_workers(
            storage,
            "job-a",
            None,
            spec,
            six_chunks,
            tasks={"5.2.5": worker},
            clock=SetClock(),
            started=lambda: dict.fromkeys(six_chunks, 0.0),
            container=container,
        )

    assert ITS_OWN_CONTAINER + outside_chunks(2, worker_second(None)) < 0.025
    assert ITS_OWN_CONTAINER + outside_chunks(3, worker_second(None)) > 0.025
    if ends == "rendered":
        assert render() == [[]] * 6
    else:
        with pytest.raises(JobFailedError, match=r"reached its cost limit of \$0\.025"):
            render()
        assert len(worker.calls) < 6


def test_job_whose_limit_the_start_and_stay_of_its_workers_use_up_starts_no_worker(
    storage: CountsListings, spec: JobSpec, no_pause: None
) -> None:
    worker = SlowWorker(rounds=3)
    job_id = open_job(storage, replace(spec, max_workers=2, max_cost=0.016))

    run_job_on_workers(storage, job_id, tasks={spec.blender_version: worker})

    status = job_status(storage, job_id)
    assert status.state is JobState.FAILED
    assert status.last_error.startswith(
        "The cost limit of $0.016 is not above what is held of it for the start "
        "and the stay of the job's 2 workers and of its job process, $0.0211, so "
        "no worker was started."
    )
    assert worker.calls == []
    assert status.estimated_cost is None


def test_job_of_one_chunk_holds_the_start_and_stay_of_one_worker_only(
    storage: CountsListings, no_pause: None
) -> None:
    one_chunk = replace(WIDE_SPEC, chunk_size=4, max_workers=10, max_cost=0.015)
    worker = SlowWorker(rounds=3)

    results = render_on_workers(
        storage,
        "job-a",
        None,
        one_chunk,
        one_chunk.chunks(),
        tasks={"5.2.5": worker},
        clock=SetClock(),
    )

    assert results == [[]]
    assert outside_chunks(1, worker_second(None)) < 0.015
    assert outside_chunks(2, worker_second(None)) > 0.015


def test_job_process_fails_a_job_whose_chunks_no_worker_marks_as_started(
    storage: CountsListings,
    spec: JobSpec,
    no_pause: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(chunk_start, "LOOK_SECONDS", 0)
    worker = SlowWorker(rounds=1_000_000_000)
    job_id = open_job(storage, spec)

    run_job_on_workers(
        storage, job_id, tasks={spec.blender_version: worker}, start_minutes=0.0005
    )

    failed = job_status(storage, job_id)
    assert failed.state is JobState.FAILED
    assert failed.last_error.startswith(
        "The worker for frames 1 to 2 never started: no worker took the chunk "
        "within 0.0005 minutes of its call, so the job was stopped."
    )
    assert worker.stopped == worker.calls == [(storage, job_id, 1, 2, None)]


def test_job_process_takes_no_start_from_a_mark_that_names_another_call(
    storage: CountsListings,
    spec: JobSpec,
    no_pause: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(chunk_start, "LOOK_SECONDS", 0)
    longer_than_the_limit = 0.2
    job_id = open_job(storage, spec)

    class MarkedForAnEarlierCall(SlowWorker):
        def spawn(self, storage: Storage, job_id: str, *frames: Any, **more: Any):
            earlier = "fc-of-an-earlier-call"
            mark_started(storage, job_id, Chunk(*frames[:2]), call=earlier)
            call = super().spawn(storage, job_id, *frames, **more)
            ends = time.monotonic() + longer_than_the_limit
            call.rounds_left = 1
            still_running = call.get

            def get(timeout: float) -> object:
                call.rounds_left = time.monotonic() < ends
                return still_running(timeout)

            call.get = get
            return call

    worker = MarkedForAnEarlierCall(rounds=1)

    run_job_on_workers(
        storage,
        job_id,
        tasks={spec.blender_version: worker},
        start_minutes=longer_than_the_limit / 60 / 4,
    )

    failed = job_status(storage, job_id)
    assert failed.state is JobState.FAILED
    assert failed.last_error.startswith(
        "The worker for frames 1 to 2 never started: no worker took the chunk within "
    )


def test_job_process_takes_the_marks_in_storage_for_the_start_of_its_chunks(
    storage: CountsListings,
    spec: JobSpec,
    no_pause: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(chunk_start, "LOOK_SECONDS", 0)
    longer_than_the_limit = 0.2
    job_id = open_job(storage, spec)

    class StartsThenTakesItsTime(SlowWorker):
        def spawn(self, storage: Storage, job_id: str, *frames: Any, **more: Any):
            mark_started(storage, job_id, Chunk(*frames[:2]))
            call = super().spawn(storage, job_id, *frames, **more)
            ends = time.monotonic() + longer_than_the_limit
            call.rounds_left = 1
            still_running = call.get

            def get(timeout: float) -> object:
                call.rounds_left = time.monotonic() < ends
                return still_running(timeout)

            call.get = get
            return call

    worker = StartsThenTakesItsTime(rounds=1)

    run_job_on_workers(
        storage,
        job_id,
        tasks={spec.blender_version: worker},
        start_minutes=longer_than_the_limit / 60 / 4,
    )

    assert len(worker.calls) == 2
    assert worker.stopped == []
    assert "never started" not in job_status(storage, job_id).last_error


def test_job_without_a_cost_limit_renders_however_long_it_takes(
    storage: CountsListings, no_pause: None
) -> None:
    worker = SlowWorker(rounds=3)

    results = render_on_workers(
        storage,
        "job-a",
        None,
        WIDE_SPEC,
        WIDE_SPEC.chunks(),
        tasks={"5.2.5": worker},
        clock=JumpingClock(1_000_000),
    )

    assert results == [[], []]
    assert worker.stopped == []


def test_worker_without_a_gpu_is_counted_at_the_most_cores_it_can_use_in_its_regions() -> (
    None
):
    twenty_cores_and_eight_gib = 20 * 0.0000131 + 8 * 0.00000222
    assert CHUNK_CPU_LIMIT == 20
    assert regions_of_workers(None) == ("us", "eu")
    assert worker_second(None) == pytest.approx(1.15 * twenty_cores_and_eight_gib)
    assert worker_second(None) == pytest.approx(0.00032172, abs=0.00000001)


def test_worker_with_a_gpu_is_asked_for_in_no_region_and_counted_at_modals_price() -> (
    None
):
    assert regions_of_workers(GPU) == ()
    assert worker_second(GPU) == pytest.approx(0.00101216)


def test_job_process_is_counted_at_what_a_container_in_one_region_that_is_not_preempted_costs() -> (
    None
):
    one_core_and_two_gib = 0.0000131 + 2 * 0.00000222
    assert (modal_app.JOB_CPU_CORES, modal_app.JOB_MEMORY_MIB) == (1.0, 2048)
    assert modal_app.JOB_REGION == "us-east"
    assert NOT_PREEMPTIBLE_TIMES == 3
    assert pytest.approx(3 * 1.75 * one_core_and_two_gib) == JOB_SECOND
    assert pytest.approx(0.0000921, abs=0.0000001) == JOB_SECOND
    assert pytest.approx(0.33, abs=0.005) == 3600 * JOB_SECOND


def test_job_process_alone_is_declared_as_one_modal_does_not_preempt(
    tmp_path: Path,
) -> None:
    assert declared_with("nonpreemptible", tmp_path) == {
        **{chunk_task_name(version): False for version in CHUNK_TASKS},
        **{compile_task_name(version): False for version in COMPILE_TASKS},
        JOB_PROCESS: True,
        LINKS_FUNCTION: False,
        SWEEP: False,
        EXPIRY: False,
    }


def test_worker_is_counted_at_the_memory_it_asks_for() -> None:
    gib = WORKER_MIB_OF_A_LARGE_FRAME / 1024
    twenty_cores = 20 * 0.0000131
    four_cores_and_the_card = 4 * 0.0000131 + 0.000942

    assert worker_second(None, WORKER_MIB_OF_A_LARGE_FRAME) == pytest.approx(
        1.15 * (twenty_cores + gib * 0.00000222)
    )
    assert worker_second(GPU, WORKER_MIB_OF_A_LARGE_FRAME) == pytest.approx(
        four_cores_and_the_card + gib * 0.00000222
    )
    assert worker_second(None, 8192) == worker_second(None)
    assert worker_second(GPU, 8192) == worker_second(GPU)


def test_job_process_is_counted_at_the_memory_it_asks_for() -> None:
    gib = JOB_MIB_OF_A_LARGE_FRAME / 1024

    assert job_second(JOB_MIB_OF_A_LARGE_FRAME) == pytest.approx(
        3 * 1.75 * (0.0000131 + gib * 0.00000222)
    )
    assert job_second(2048) == job_second() == JOB_SECOND


def test_function_is_asked_for_with_more_memory_than_it_has_and_no_less(
    storage: CountsListings,
) -> None:
    with_more, with_its_own, with_less = (
        WorkerStandIn(),
        WorkerStandIn(),
        WorkerStandIn(),
    )

    with_its_volume(with_more, storage, memory_mib=JOB_MIB_OF_A_LARGE_FRAME)

    assert with_more.asked_for == [
        {"gpu": None, "volumes": {}, "region": None, "memory": 8691}
    ]
    assert with_its_volume(with_its_own, storage, memory_mib=2048) is with_its_own
    assert with_its_volume(with_less, storage, memory_mib=1024) is with_less
    assert with_its_own.asked_for == with_less.asked_for == []


def test_way_to_ask_for_a_worker_makes_its_function_when_it_is_first_used_and_once() -> (
    None
):
    made: list[WorkerStandIn] = []

    def make() -> WorkerStandIn:
        made.append(WorkerStandIn())
        return made[-1]

    way = Way("with no region", 0.001, make)

    assert (made, way.made) == ([], [])
    assert way.function is way.function is made[0]
    assert (len(made), way.made) == (1, made)


def test_workers_cost_together_what_each_costs_and_those_of_one_price_that_price_times_them() -> (
    None
):
    assert together([]) == 0
    assert together([0.1, 0.1, 0.1]) == 3 * 0.1
    assert together([0.0009, 0.0006, 0.0009]) == pytest.approx(0.0024)


def test_price_of_one_worker_among_several_is_their_mean_and_exactly_theirs_when_all_agree() -> (
    None
):
    assert of_one_among([], 0.5) == 0.5
    assert of_one_among([0.1, 0.1, 0.1], 0.5) == 0.1
    assert of_one_among([0.0009, 0.0006, 0.0006], 0.5) == pytest.approx(0.0007)


def test_function_is_asked_for_in_a_region_also_when_it_mounts_no_volume(
    storage: CountsListings,
) -> None:
    in_a_region, anywhere = WorkerStandIn(), WorkerStandIn()

    with_its_volume(in_a_region, storage, region="us-east")

    assert in_a_region.asked_for == [{"gpu": None, "volumes": {}, "region": "us-east"}]
    assert with_its_volume(anywhere, storage) is anywhere
    assert anywhere.asked_for == []


def test_worker_with_a_gpu_is_counted_at_its_gpu_and_the_cores_it_asks_for() -> None:
    four_cores_and_eight_gib = 4 * 0.0000131 + 8 * 0.00000222
    assert modal_app.CHUNK_CPU_CORES == 4
    assert worker_second(GPU) == pytest.approx(0.000942 + four_cores_and_eight_gib)
    assert worker_second(GPU) == pytest.approx(0.00101216)


class WritesFrameTimes(SlowWorker):
    def __init__(self, rounds: int, stored_after: Sequence[float]) -> None:
        super().__init__(rounds)
        self.stored_after = stored_after

    def spawn(
        self, *arguments: Any, frame_times: bool = False, **settings: Any
    ) -> SlowCall:
        storage, job_id, start, end = arguments[:4]
        if frame_times and not self.calls:
            keep_frame_times(storage, job_id, Chunk(start, end), self.stored_after)
        return super().spawn(*arguments, frame_times=frame_times, **settings)


def test_job_is_estimated_from_the_frame_times_of_a_chunk_while_all_chunks_render(
    storage: CountsListings, spec: JobSpec, no_pause: None
) -> None:
    worker = WritesFrameTimes(rounds=2, stored_after=[4.0, 4.5, 5.0])
    job = replace(spec, frame_end=32, chunk_size=8, max_workers=2, max_cost=1.0)
    job_id = open_job(storage, job)

    run_job_on_workers(storage, job_id, tasks={spec.blender_version: worker})

    assert worker.calls == [
        (storage, job_id, start, start + 7, None) for start in (1, 9, 17, 25)
    ]
    assert worker.most_at_once == 2
    assert worker.asked_for_frame_times == [True, True, True, True]
    kept = Estimate.from_json(storage.get(estimate_key(job_id)))
    assert (kept.frames, kept.seconds_per_frame) == (3, 0.5)
    status = job_status(storage, job_id)
    assert (status.estimated_seconds, status.estimated_cost) == (
        kept.seconds,
        kept.cost,
    )
    held = ITS_OWN_CONTAINER + outside_chunks(2, worker_second(None))
    assert 0 < kept.cost - held < 0.01
    assert worker.stopped == []


class RendersInContainers(SlowWorker):
    def __init__(
        self,
        rounds: int,
        containers: int,
        in_a_new_one: Sequence[float],
        in_one_that_rendered: Sequence[float],
    ) -> None:
        super().__init__(rounds)
        self.containers = containers
        self.in_a_new_one = in_a_new_one
        self.in_one_that_rendered = in_one_that_rendered
        self.rendered: set[str] = set()
        self.estimates: list[Estimate] = []

    def spawn(
        self, *arguments: Any, frame_times: bool = False, **settings: Any
    ) -> SlowCall:
        storage, job_id, start, end = arguments[:4]
        container = f"container {len(self.calls) % self.containers}"
        mark_started(storage, job_id, Chunk(start, end), container)
        if frame_times:
            times = (
                self.in_one_that_rendered
                if container in self.rendered
                else self.in_a_new_one
            )
            keep_frame_times(storage, job_id, Chunk(start, end), times)
        self.rendered.add(container)
        return super().spawn(*arguments, frame_times=frame_times, **settings)


SIX_CHUNKS = replace(WIDE_SPEC, frame_end=48, chunk_size=8, max_workers=2)


def started_on_a_clock_that_stands_still(
    storage: Storage, job_id: str
) -> Callable[[], dict[Chunk, float]]:
    """The chunks of a job with a start mark, each marked no seconds ago.

    Which chunks have a mark is read from the storage as the job process reads
    it. The seconds the product tells are by the time of day; the clock of
    these jobs stands still, so by it no time has passed since any mark.
    """
    return lambda: dict.fromkeys(started_chunks(storage, job_id), 0.0)


def estimates_of(
    storage: Storage,
    worker: "RendersInContainers",
    spec: JobSpec = SIX_CHUNKS,
    frame_size: tuple[int, int] | None = None,
) -> list[Estimate]:
    render_on_workers(
        storage,
        "job-a",
        None,
        spec,
        spec.chunks(),
        tasks={"5.2.5": worker},
        clock=SetClock(),
        frame_times=partial(first_frame_times, storage, "job-a"),
        keep=worker.estimates.append,
        started=started_on_a_clock_that_stands_still(storage, "job-a"),
        container=partial(container_of, storage, "job-a"),
        later_start=partial(start_of_a_later_chunk, storage, "job-a"),
        frame_size=lambda: frame_size,
    )
    return worker.estimates


@pytest.fixture
def looks_every_round(monkeypatch: pytest.MonkeyPatch, no_pause: None) -> None:
    monkeypatch.setattr(chunk_start, "LOOK_SECONDS", 0)
    monkeypatch.setattr(modal_app, "FRAME_TIMES_LOOK_SECONDS", 0)


def test_estimate_counts_the_slow_start_once_for_a_worker_and_then_what_a_later_chunk_took(
    storage: CountsListings, looks_every_round: None
) -> None:
    worker = RendersInContainers(
        rounds=3,
        containers=2,
        in_a_new_one=[12.4, 12.9, 13.4],
        in_one_that_rendered=[2.5, 3.0, 3.5],
    )

    at_first, with_the_later_start = estimates_of(storage, worker)

    later_chunks, later_start = 6 - 2, 2.0
    the_frames_and_two_starts = 48 * 0.5 + 2 * (12.4 - 0.5)
    held = outside_chunks(2, worker_second(None))
    job_process = ITS_OWN_CONTAINER + at_first.seconds * JOB_SECOND
    assert at_first.cost == pytest.approx(
        held + the_frames_and_two_starts * worker_second(None) + job_process,
        abs=0.0005,
    )
    later = later_chunks * later_start * worker_second(None) + 4 * JOB_SECOND
    assert with_the_later_start.cost == pytest.approx(at_first.cost + later, abs=0.0001)
    assert with_the_later_start.seconds == at_first.seconds + 4
    assert worker.asked_for_frame_times == [True, True, True, True, False, False]
    assert (at_first.left, with_the_later_start.left) == (
        at_first.seconds,
        with_the_later_start.seconds,
    )


@pytest.mark.parametrize(
    ("size", "worker_mib", "job_mib"),
    [
        (LARGE_FRAME, WORKER_MIB_OF_A_LARGE_FRAME, JOB_MIB_OF_A_LARGE_FRAME),
        ((1920, 1080), 8192, 2048),
        (None, 8192, 2048),
    ],
)
def test_cost_count_and_estimate_take_each_container_at_the_memory_it_asks_for(
    storage: CountsListings,
    looks_every_round: None,
    monkeypatch: pytest.MonkeyPatch,
    size: tuple[int, int] | None,
    worker_mib: int,
    job_mib: int,
) -> None:
    counted_at: list[tuple[float, float]] = []
    estimated_at: list[tuple[float, float]] = []

    def meter(
        limit: float | None, job: float, worker: float, *more: Any, **named: Any
    ) -> CostMeter:
        counted_at.append((job, worker))
        return CostMeter(limit, job, worker, *more, **named)

    def estimate(*given: Any, **named: Any) -> Estimate:
        worker, job = given[4:6]
        estimated_at.append((job, worker))
        return estimate_from(*given, **named)

    monkeypatch.setattr(modal_app, "CostMeter", meter)
    monkeypatch.setattr(modal_app, "estimate_from", estimate)
    worker = RendersInContainers(
        rounds=3,
        containers=2,
        in_a_new_one=[12.4, 12.9, 13.4],
        in_one_that_rendered=[2.5, 3.0, 3.5],
    )

    estimates_of(storage, worker, frame_size=size)

    asked_for = (job_second(job_mib), worker_second(None, worker_mib))
    assert counted_at == [asked_for]
    assert set(estimated_at) == {asked_for}
    assert len(estimated_at) == 2


def test_estimate_of_a_job_with_large_frames_counts_the_memory_they_ask_for(
    storage: CountsListings, looks_every_round: None
) -> None:
    worker = RendersInContainers(
        rounds=3,
        containers=2,
        in_a_new_one=[12.4, 12.9, 13.4],
        in_one_that_rendered=[2.5, 3.0, 3.5],
    )

    at_first, with_the_later_start = estimates_of(
        storage, worker, frame_size=LARGE_FRAME
    )

    of_a_worker = worker_second(None, WORKER_MIB_OF_A_LARGE_FRAME)
    of_the_job_process = job_second(JOB_MIB_OF_A_LARGE_FRAME)
    later_chunks, later_start = 6 - 2, 2.0
    the_frames_and_two_starts = 48 * 0.5 + 2 * (12.4 - 0.5)
    held = outside_chunks(2, of_a_worker)
    job_process = (JOB_PROCESS_SECONDS + at_first.seconds) * of_the_job_process
    assert at_first.cost == pytest.approx(
        held + the_frames_and_two_starts * of_a_worker + job_process, abs=0.0005
    )
    later = later_chunks * later_start * of_a_worker + 4 * of_the_job_process
    assert with_the_later_start.cost == pytest.approx(at_first.cost + later, abs=0.0001)
    with_small_frames = (
        outside_chunks(2, worker_second(None))
        + the_frames_and_two_starts * worker_second(None)
        + at_first.seconds * JOB_SECOND
    )
    assert at_first.cost > with_small_frames + 0.001


def test_job_is_stopped_when_the_start_of_its_later_chunks_takes_it_above_its_limit(
    storage: CountsListings, looks_every_round: None
) -> None:
    worker = RendersInContainers(
        rounds=3,
        containers=2,
        in_a_new_one=[12.4, 12.9, 13.4],
        in_one_that_rendered=[60.5, 61.0, 61.5],
    )

    with pytest.raises(JobFailedError) as stopped:
        estimates_of(storage, worker, replace(SIX_CHUNKS, max_cost=0.05))

    at_first, with_the_later_start = worker.estimates
    assert at_first.cost < 0.05 < with_the_later_start.cost
    assert str(stopped.value).startswith(
        "The first 3 frames took 0.5 seconds each. At that rate the whole job "
        f"costs about {about(with_the_later_start.cost)}, which is above its cost "
        "limit of $0.05, so the job was stopped."
    )
    assert len(worker.calls) == 4
    assert [call[2] for call in worker.stopped] == [17, 25]


def test_later_chunk_in_a_new_container_does_not_tell_how_later_chunks_start(
    storage: CountsListings, looks_every_round: None
) -> None:
    worker = RendersInContainers(
        rounds=3,
        containers=6,
        in_a_new_one=[12.4, 12.9, 13.4],
        in_one_that_rendered=[2.5, 3.0, 3.5],
    )

    estimates = estimates_of(storage, worker)

    assert len(estimates) == 1
    assert worker.asked_for_frame_times == [True] * 6


def test_job_with_no_more_chunks_than_workers_is_estimated_once(
    storage: CountsListings, looks_every_round: None
) -> None:
    worker = RendersInContainers(
        rounds=3,
        containers=2,
        in_a_new_one=[12.4, 12.9, 13.4],
        in_one_that_rendered=[2.5, 3.0, 3.5],
    )
    two_chunks = replace(SIX_CHUNKS, frame_end=16)

    estimates = estimates_of(storage, worker, two_chunks)

    assert len(estimates) == 1
    assert worker.asked_for_frame_times == [True, True]


def test_job_whose_estimate_is_above_its_cost_limit_stops_the_chunks_that_render(
    storage: CountsListings, spec: JobSpec, no_pause: None
) -> None:
    worker = WritesFrameTimes(rounds=1_000, stored_after=[4.0, 4.5, 5.0])
    many_frames = replace(
        spec, frame_end=100_000, chunk_size=8, max_workers=2, max_cost=0.05
    )
    job_id = open_job(storage, many_frames)

    run_job_on_workers(storage, job_id, tasks={spec.blender_version: worker})

    assert worker.calls == [
        (storage, job_id, 1, 8, None),
        (storage, job_id, 9, 16, None),
    ]
    assert worker.stopped == worker.calls
    status = job_status(storage, job_id)
    assert status.state is JobState.FAILED
    assert status.last_error.startswith(
        "The first 3 frames took 0.5 seconds each. At that rate the whole job "
        f"costs about {about(status.estimated_cost)}, which is above its cost limit "
        "of $0.05, so the job was stopped."
    )
    assert status.estimated_cost > 0.05


class WritesFrameTimesWithItsLastFrames(SlowWorker):
    """A worker whose frame times come with the write that ends its chunk."""

    def __init__(self, rounds: int, stored_after: Sequence[float]) -> None:
        super().__init__(rounds)
        self.stored_after = stored_after

    def spawn(self, *arguments: Any, **settings: Any) -> SlowCall:
        storage, job_id, start, end = arguments[:4]
        call = super().spawn(*arguments, **settings)
        still_running = call.get

        def get(timeout: float) -> object:
            result = still_running(timeout)
            keep_frame_times(storage, job_id, Chunk(start, end), self.stored_after)
            return result

        call.get = get
        return call


def test_job_whose_chunks_all_end_between_two_looks_for_frame_times_has_its_estimate(
    storage: CountsListings, spec: JobSpec, no_pause: None
) -> None:
    worker = WritesFrameTimesWithItsLastFrames(rounds=2, stored_after=[4.0, 4.5, 5.0])
    job = replace(spec, frame_end=8, chunk_size=4, max_workers=2, max_cost=1.0)
    job_id = open_job(storage, job)
    assert modal_app.FRAME_TIMES_LOOK_SECONDS == 2

    run_job_on_workers(storage, job_id, tasks={spec.blender_version: worker})

    status = job_status(storage, job_id)
    kept = Estimate.from_json(storage.get(estimate_key(job_id)))
    assert (kept.frames, kept.seconds_per_frame) == (3, 0.5)
    assert (status.estimated_seconds, status.estimated_cost) == (
        kept.seconds,
        kept.cost,
    )
    start_and_stay_of_two_workers = outside_chunks(2, worker_second(None))
    the_job_process = ITS_OWN_CONTAINER + video_seconds(8) * JOB_SECOND
    assert kept.cost == pytest.approx(
        start_and_stay_of_two_workers + the_job_process, abs=0.0002
    )
    assert kept.seconds == pytest.approx(video_seconds(8), abs=2)


def test_estimate_made_once_the_chunks_have_ended_stops_no_job(
    storage: CountsListings, spec: JobSpec, no_pause: None
) -> None:
    worker = WritesFrameTimesWithItsLastFrames(rounds=2, stored_after=[4.0, 4.5, 5.0])
    held_for_two_workers = outside_chunks(2, worker_second(None))
    a_little_above = held_for_two_workers + ITS_OWN_CONTAINER + 0.00001
    job = replace(
        spec, frame_end=8, chunk_size=4, max_workers=2, max_cost=a_little_above
    )
    job_id = open_job(storage, job)

    run_job_on_workers(storage, job_id, tasks={spec.blender_version: worker})

    status = job_status(storage, job_id)
    assert status.estimated_cost > a_little_above
    assert status.last_error.startswith("Stitching the video failed")
    assert "cost limit" not in status.last_error


def test_job_whose_chunk_failed_gets_no_estimate_at_its_end(
    storage: CountsListings, spec: JobSpec, no_pause: None
) -> None:
    class OneFails(WritesFrameTimesWithItsLastFrames):
        def spawn(self, *arguments: Any, **settings: Any) -> SlowCall:
            call = super().spawn(*arguments, **settings)
            if len(self.calls) == 2:
                call.get = lambda timeout: RenderError("Blender exited with 1")
            return call

    worker = OneFails(rounds=2, stored_after=[4.0, 4.5, 5.0])
    job = replace(spec, frame_end=8, chunk_size=4, max_workers=2, max_cost=1.0)
    job_id = open_job(storage, job)

    run_job_on_workers(storage, job_id, tasks={spec.blender_version: worker})

    status = job_status(storage, job_id)
    assert status.state is JobState.FAILED
    assert status.estimated_cost is None


def test_estimate_that_cannot_be_kept_once_the_chunks_have_ended_does_not_fail_the_job(
    storage: CountsListings, no_pause: None, capsys: pytest.CaptureFixture[str]
) -> None:
    worker = WritesFrameTimesWithItsLastFrames(rounds=2, stored_after=[4.0, 4.5, 5.0])
    spec = replace(WIDE_SPEC, frame_end=8, chunk_size=4, max_workers=2)

    def cannot_keep(estimate: Estimate) -> None:
        raise OSError("the volume does not answer")

    results = render_on_workers(
        storage,
        "job-a",
        None,
        spec,
        spec.chunks(),
        tasks={"5.2.5": worker},
        frame_times=partial(first_frame_times, storage, "job-a"),
        keep=cannot_keep,
    )

    assert results == [[], []]
    assert (
        f"{NO_ESTIMATE_AT_THE_END} OSError('the volume does not answer')"
        in capsys.readouterr().out
    )


def test_job_with_a_gpu_is_estimated_at_the_price_of_its_gpu_and_its_stop_names_it(
    storage: CountsListings, spec: JobSpec, no_pause: None
) -> None:
    many_frames = replace(
        spec, frame_end=100_000, chunk_size=8, max_workers=2, max_cost=0.1
    )
    estimated = {}
    for gpu in (None, GPU):
        worker = WritesFrameTimes(rounds=1_000, stored_after=[4.0, 4.5, 5.0])
        worker.with_options = lambda worker=worker, **options: worker
        job_id = open_job(storage, replace(many_frames, gpu=gpu))
        run_job_on_workers(storage, job_id, tasks={spec.blender_version: worker})
        estimated[gpu] = job_status(storage, job_id)

    assert estimated[GPU].last_error.startswith(
        "The first 3 frames took 0.5 seconds each on workers with the GPU "
        "RTX-PRO-6000. At that rate the whole job costs about "
    )
    assert estimated[None].last_error.startswith(
        "The first 3 frames took 0.5 seconds each. At that rate"
    )
    dearer = estimated[GPU].estimated_cost / estimated[None].estimated_cost
    assert 2.8 < dearer < worker_second(GPU) / worker_second(None) < 3.2
    assert (estimated[GPU].gpu, estimated[None].gpu) == (GPU, None)


def test_job_whose_chunks_write_no_frame_times_renders_without_an_estimate(
    storage: CountsListings, spec: JobSpec
) -> None:
    worker = WorkerStandIn([[], []])
    job_id = open_job(storage, replace(spec, max_cost=1.0))

    run_job_on_workers(storage, job_id, tasks={spec.blender_version: worker})

    assert worker.calls == [
        (storage, job_id, 1, 2, None),
        (storage, job_id, 3, 4, None),
    ]
    assert estimate_key(job_id) not in [stored.key for stored in storage.list()]
    assert job_status(storage, job_id).estimated_cost is None


class TellsWhereItIsAsked(WorkerStandIn):
    """A worker that keeps the name of the thread each call was started and asked on."""

    def __init__(self) -> None:
        super().__init__()
        self.asked_on: list[str] = []
        self.started_on: list[str] = []

    def spawn(self, *arguments: Any, **settings: Any) -> "AskedSomewhere":
        self.started_on.append(threading.current_thread().name)
        return AskedSomewhere(self.asked_on)


class AskedSomewhere:
    def __init__(self, asked_on: list[str]) -> None:
        self.asked_on = asked_on

    def get(self, timeout: float) -> object:
        self.asked_on.append(threading.current_thread().name)
        return []

    def cancel(self) -> None:
        pass


def test_job_process_starts_and_asks_its_calls_together_and_closes_the_threads(
    storage: CountsListings,
    spec: JobSpec,
    monkeypatch: pytest.MonkeyPatch,
    no_pause: None,
) -> None:
    made: list[Together] = []
    closed: list[Together] = []

    class Kept(Together):
        def __init__(self) -> None:
            super().__init__()
            made.append(self)

        def close(self) -> None:
            closed.append(self)
            super().close()

    monkeypatch.setattr(modal_app, "Together", Kept)
    worker = TellsWhereItIsAsked()
    job_id = open_job(storage, replace(spec, max_workers=2))

    run_job_on_workers(
        storage, job_id, tasks={spec.blender_version: worker}, together=True
    )

    assert len(worker.asked_on) == 2
    assert all(name.startswith("asks") for name in worker.asked_on)
    assert len(worker.started_on) == 2
    assert all(name.startswith("asks") for name in worker.started_on)
    assert len(made) == 1
    assert closed == made


def test_job_process_starts_and_asks_its_calls_in_turn_unless_it_is_told_otherwise(
    storage: CountsListings,
    spec: JobSpec,
    monkeypatch: pytest.MonkeyPatch,
    no_pause: None,
) -> None:
    def no_threads() -> Together:
        raise AssertionError("The job process made threads to ask on")

    monkeypatch.setattr(modal_app, "Together", no_threads)
    worker = TellsWhereItIsAsked()
    job_id = open_job(storage, replace(spec, max_workers=2))

    run_job_on_workers(storage, job_id, tasks={spec.blender_version: worker})

    here = threading.current_thread().name
    assert (worker.started_on, worker.asked_on) == ([here] * 2, [here] * 2)


class WorkersOfOneJob:
    """The worker function as one job asked for it: its options, its calls and the caps it was set to."""

    def __init__(self, options: dict[str, Any], rounds: Callable[[int], int]) -> None:
        self.options = options
        self.rounds = rounds
        self.caps: list[int] = []
        self.out = 0
        self.out_at_each_cap: list[int] = []

    @property
    def folders(self) -> list[str]:
        return list(self.options.get("volumes", {}))

    def spawn(self, *arguments: Any, **settings: Any) -> "EndsAfterRounds":
        self.out += 1
        return EndsAfterRounds(self, self.rounds(arguments[2]))

    def set_cap(self, containers: int) -> None:
        self.caps.append(containers)
        self.out_at_each_cap.append(self.out)


class EndsAfterRounds:
    def __init__(self, workers: WorkersOfOneJob, rounds: int) -> None:
        self.workers = workers
        self.rounds_left = rounds

    def get(self, timeout: float) -> object:
        if self.rounds_left:
            self.rounds_left -= 1
            raise TimeoutError
        self.workers.out -= 1
        return []

    def cancel(self) -> None:
        self.workers.out -= 1


class DeployedWorkers:
    """The worker function of the app. Each job gets its own with the options it asks with."""

    def __init__(self, rounds: Callable[[int], int] = lambda first_frame: 3) -> None:
        self.rounds = rounds
        self.of_jobs: list[WorkersOfOneJob] = []
        self.caps: list[int] = []

    def with_options(self, **options: Any) -> WorkersOfOneJob:
        self.of_jobs.append(WorkersOfOneJob(options, self.rounds))
        return self.of_jobs[-1]

    def spawn(self, *arguments: Any, **settings: Any) -> EndsAfterRounds:
        raise AssertionError("A chunk was called on the function all jobs share")

    def set_cap(self, containers: int) -> None:
        self.caps.append(containers)


def cap_it(function: Any, containers: int) -> None:
    function.set_cap(containers)


EIGHT_FRAMES_ON_FOUR = replace(WIDE_SPEC, frame_end=8, max_workers=4)


def test_workers_of_a_job_in_a_volume_may_have_as_many_containers_as_chunks_are_out(
    volume_is_looked_up: list[modal.Volume],
    copied_inside_the_volume: list[tuple[str, str]],
    no_pause: None,
) -> None:
    deployed = DeployedWorkers(rounds=lambda first_frame: 2 * first_frame)

    render_on_workers(
        ModalVolumeStorage("renders"),
        "job-a",
        None,
        EIGHT_FRAMES_ON_FOUR,
        EIGHT_FRAMES_ON_FOUR.chunks(),
        tasks={"5.2.5": deployed},
        set_cap=cap_it,
    )

    (of_the_job,) = deployed.of_jobs
    assert of_the_job.options["max_containers"] == 4
    assert of_the_job.caps == [3, 2, 1]
    assert of_the_job.out_at_each_cap == [3, 2, 1]
    assert deployed.caps == []


def test_workers_keep_all_their_containers_until_the_last_chunk_is_handed_out(
    volume_is_looked_up: list[modal.Volume],
    copied_inside_the_volume: list[tuple[str, str]],
    no_pause: None,
) -> None:
    deployed = DeployedWorkers(rounds=lambda first_frame: first_frame)
    twelve_chunks = replace(WIDE_SPEC, frame_end=24, max_workers=4)
    handed_out: list[Chunk] = []

    def called(chunks: Sequence[Chunk]) -> None:
        handed_out.extend(chunks)
        assert deployed.of_jobs[0].caps == []

    render_on_workers(
        ModalVolumeStorage("renders"),
        "job-a",
        None,
        twelve_chunks,
        twelve_chunks.chunks(),
        tasks={"5.2.5": deployed},
        called=called,
        set_cap=cap_it,
    )

    assert handed_out == twelve_chunks.chunks()
    (of_the_job,) = deployed.of_jobs
    assert of_the_job.caps
    assert max(of_the_job.caps) < 4
    assert of_the_job.caps[-1] == 1
    assert of_the_job.caps == of_the_job.out_at_each_cap


def test_two_jobs_at_the_same_time_each_cap_the_function_of_their_own_job(
    volume_is_looked_up: list[modal.Volume],
    copied_inside_the_volume: list[tuple[str, str]],
    no_pause: None,
) -> None:
    deployed = DeployedWorkers(rounds=lambda first_frame: 20 * first_frame)
    four_frames_on_two = replace(WIDE_SPEC, frame_end=4, max_workers=2)
    jobs = {"job-a": EIGHT_FRAMES_ON_FOUR, "job-b": four_frames_on_two}
    both_started = threading.Barrier(2, timeout=10)

    def render(job_id: str) -> None:
        both_started.wait()
        render_on_workers(
            ModalVolumeStorage("renders"),
            job_id,
            None,
            jobs[job_id],
            jobs[job_id].chunks(),
            tasks={"5.2.5": deployed},
            set_cap=cap_it,
        )

    at_once = [threading.Thread(target=render, args=(job_id,)) for job_id in jobs]
    for job in at_once:
        job.start()
    for job in at_once:
        job.join(timeout=30)

    by_folder = {of_a_job.folders[0]: of_a_job for of_a_job in deployed.of_jobs}
    assert sorted(by_folder) == [
        "/mnt/modal-volume-renders/jobs/job-a",
        "/mnt/modal-volume-renders/jobs/job-b",
    ]
    of_a, of_b = (by_folder[folder] for folder in sorted(by_folder))
    assert (of_a.caps, of_a.out_at_each_cap) == ([3, 2, 1], [3, 2, 1])
    assert (of_b.caps, of_b.out_at_each_cap) == ([1], [1])
    assert deployed.caps == []


def test_job_outside_a_volume_caps_nothing_since_its_function_is_not_its_own(
    storage: CountsListings, no_pause: None
) -> None:
    worker = SlowWorker(rounds=3)
    capped: list[tuple[Any, int]] = []

    render_on_workers(
        storage,
        "job-a",
        None,
        EIGHT_FRAMES_ON_FOUR,
        EIGHT_FRAMES_ON_FOUR.chunks(),
        tasks={"5.2.5": worker},
        set_cap=lambda function, containers: capped.append((function, containers)),
    )

    assert len(worker.calls) == 4
    assert capped == []


def test_job_process_that_is_given_no_way_to_cap_its_containers_caps_none(
    volume_is_looked_up: list[modal.Volume],
    copied_inside_the_volume: list[tuple[str, str]],
    no_pause: None,
) -> None:
    deployed = DeployedWorkers(rounds=lambda first_frame: 2 * first_frame)

    render_on_workers(
        ModalVolumeStorage("renders"),
        "job-a",
        None,
        EIGHT_FRAMES_ON_FOUR,
        EIGHT_FRAMES_ON_FOUR.chunks(),
        tasks={"5.2.5": deployed},
    )

    assert deployed.of_jobs[0].caps == []


def test_containers_are_capped_beside_the_rounds_of_the_job_process(
    volume_is_looked_up: list[modal.Volume],
    copied_inside_the_volume: list[tuple[str, str]],
    no_pause: None,
) -> None:
    deployed = DeployedWorkers(rounds=lambda first_frame: 2 * first_frame)
    beside: list[Callable[[], object]] = []

    render_on_workers(
        ModalVolumeStorage("renders"),
        "job-a",
        None,
        EIGHT_FRAMES_ON_FOUR,
        EIGHT_FRAMES_ON_FOUR.chunks(),
        tasks={"5.2.5": deployed},
        beside=beside.append,
        set_cap=cap_it,
    )

    (of_the_job,) = deployed.of_jobs
    assert of_the_job.caps == []
    assert len(beside) == 1
    beside.pop()()
    assert of_the_job.caps == [1]


def test_containers_are_capped_at_one_before_those_of_the_last_chunks_are_stopped(
    volume_is_looked_up: list[modal.Volume],
    copied_inside_the_volume: list[tuple[str, str]],
    no_pause: None,
) -> None:
    deployed = DeployedWorkers(rounds=lambda first_frame: 3)
    beside: list[Callable[[], object]] = []
    listed: list[int] = []

    def lists_none(function: str, calls: int) -> dict[str, set[str]]:
        listed.append(len(deployed.of_jobs[0].caps))
        return {}

    render_on_workers(
        ModalVolumeStorage("renders"),
        "job-a",
        None,
        EIGHT_FRAMES_ON_FOUR,
        EIGHT_FRAMES_ON_FOUR.chunks(),
        tasks={"5.2.5": deployed},
        containers_listed=lists_none,
        stop_worker=lambda container: None,
        beside=beside.append,
        set_cap=cap_it,
    )
    for work in beside:
        work()

    (of_the_job,) = deployed.of_jobs
    assert of_the_job.caps == [1]
    assert listed[-1] == 1


def test_job_process_hands_on_the_way_to_cap_the_containers_of_its_workers(
    storage: CountsListings,
    spec: JobSpec,
    monkeypatch: pytest.MonkeyPatch,
    no_pause: None,
) -> None:
    monkeypatch.setattr(modal_app, "volume_to_hand_on", lambda storage: "the Volume")
    worker = WorkerStandIn([[], []])
    worker.with_options = lambda **options: worker
    job_id = open_job(storage, replace(spec, max_workers=2))
    caps: list[tuple[object, int]] = []

    run_job_on_workers(
        storage,
        job_id,
        tasks={spec.blender_version: worker},
        set_cap=lambda function, containers: caps.append((function, containers)),
    )

    assert caps == [(worker, 1)]


def test_job_goes_on_when_modal_refuses_the_cap_and_says_so_once_for_each_number(
    volume_is_looked_up: list[modal.Volume],
    copied_inside_the_volume: list[tuple[str, str]],
    no_pause: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    deployed = DeployedWorkers(rounds=lambda first_frame: 2 * first_frame)

    def refused(function: Any, containers: int) -> None:
        raise PermissionError("Modal refuses it")

    results = render_on_workers(
        ModalVolumeStorage("renders"),
        "job-a",
        None,
        EIGHT_FRAMES_ON_FOUR,
        EIGHT_FRAMES_ON_FOUR.chunks(),
        tasks={"5.2.5": deployed},
        set_cap=refused,
    )

    assert results == [[], [], [], []]
    told = lines_of(capsys.readouterr().out, "job-a")
    assert told.count(f"{CAP_NOT_SET} PermissionError('Modal refuses it')") == 3
    assert told.count(CAPPED) == 1


def test_job_process_on_modal_starts_and_asks_its_calls_together_and_caps_its_containers(
    storage: CountsListings, monkeypatch: pytest.MonkeyPatch
) -> None:
    given: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    monkeypatch.setattr(
        modal_app,
        "run_job_on_workers",
        lambda *arguments, **settings: given.append((arguments, settings)),
    )

    monkeypatch.setattr(
        modal_app, "counts_of_this_app", lambda job_id: f"the counts for {job_id}"
    )

    modal_app.run_job.local(storage, "job-a", GPU, 3.0, 12.0)

    assert given == [
        (
            (storage, "job-a", GPU),
            {
                "start_minutes": 3.0,
                "containers_listed": containers_of_calls,
                "starts_listed": starts_of_calls,
                "no_container_runs": calls_no_container_runs,
                "second_try_seconds": 12.0,
                "together": True,
                "set_cap": container_cap.set_on_modal,
                "cores_measured": worker_cores.cores_of,
                "counts": "the counts for job-a",
                "cancel_call": modal_app.cancel_the_call,
            },
        )
    ]


def test_chunks_are_asked_in_turn_where_nothing_says_to_ask_them_together(
    storage: CountsListings, no_pause: None
) -> None:
    worker = TellsWhereItIsAsked()

    render_on_workers(
        storage, "job-a", None, WIDE_SPEC, WIDE_SPEC.chunks(), tasks={"5.2.5": worker}
    )

    assert worker.asked_on == [threading.current_thread().name] * 2
    assert worker.started_on == [threading.current_thread().name] * 2


def test_job_process_tells_each_chunk_it_called_once_and_those_of_a_round_together(
    storage: CountsListings, no_pause: None
) -> None:
    spec = replace(WIDE_SPEC, frame_end=32, chunk_size=8, max_workers=2)
    first, second, third, fourth = spec.chunks()
    told: list[list[Chunk]] = []

    render_on_workers(
        storage,
        "job-a",
        None,
        spec,
        spec.chunks(),
        tasks={"5.2.5": SlowWorker(rounds=3)},
        called=told.append,
    )

    assert told[0] == [first, second]
    assert [chunk for round_of in told for chunk in round_of] == [
        first,
        second,
        third,
        fourth,
    ]


def test_job_that_names_no_chunk_size_has_every_worker_at_a_chunk_in_each_round(
    storage: CountsListings, no_pause: None
) -> None:
    spec = replace(WIDE_SPEC, frame_end=48, chunk_size=None, max_workers=4)
    of_eight = replace(spec, chunk_size=8)
    told: dict[JobSpec, list[list[Chunk]]] = {spec: [], of_eight: []}

    for job in (spec, of_eight):
        render_on_workers(
            storage,
            "job-a",
            None,
            job,
            job.chunks(),
            tasks={"5.2.5": SlowWorker(rounds=3)},
            called=told[job].append,
        )

    assert [len(round_of) for round_of in told[spec]] == [4, 4]
    assert [len(round_of) for round_of in told[of_eight]] == [4, 2]
    assert [chunk for round_of in told[spec] for chunk in round_of] == spec.chunks()


def test_job_goes_on_when_the_chunks_it_called_cannot_be_marked_and_says_so(
    storage: CountsListings,
    no_pause: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    spec = replace(WIDE_SPEC, frame_end=32, chunk_size=8, max_workers=2)
    asked: list[list[Chunk]] = []

    def storage_is_down(chunks: list[Chunk]) -> None:
        asked.append(chunks)
        raise OSError("The connection was lost")

    results = render_on_workers(
        storage,
        "job-a",
        None,
        spec,
        spec.chunks(),
        tasks={"5.2.5": SlowWorker(rounds=3)},
        called=storage_is_down,
    )

    assert len(results) == 4
    assert not any(isinstance(result, Exception) for result in results)
    assert [chunk for round_of in asked for chunk in round_of] == spec.chunks()
    told = lines_of(capsys.readouterr().out, "job-a")
    assert told.count(f"{CALLS_NOT_MARKED} OSError('The connection was lost')") == len(
        asked
    )
    assert CALLS_NOT_MARKED == (
        "the chunks that were handed out were not marked for the status of the job:"
    )


def test_job_process_on_modal_has_the_claim_of_its_job_by_the_time_its_video_is_there(
    claim_at_each_video: LocalFolderStorage, spec: JobSpec, ffmpeg: Path
) -> None:
    storage = claim_at_each_video
    job_id = open_job(storage, spec)
    for frame in spec.frames:
        storage.put(frame_key(job_id, frame), a_frame())

    run_job_on_workers(
        storage,
        job_id,
        tasks={spec.blender_version: WorkerStandIn([[], []])},
        ffmpeg=ffmpeg,
    )

    assert storage.claims == [RESULT]
    assert job_status(storage, job_id).state is JobState.DONE


def test_job_cancelled_when_its_video_is_stitched_ends_as_cancelled_with_no_video_and_no_call_out(
    claim_at_each_video: LocalFolderStorage,
    spec: JobSpec,
    ffmpeg: Path,
    no_pause: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The last moment a cancel can get the claim: after it, the job process has it and the job is done."""
    storage = claim_at_each_video
    job_id = open_job(storage, spec)
    for frame in spec.frames:
        storage.put(frame_key(job_id, frame), a_frame())
    worker = SlowWorker(rounds=1)
    stitch = modal_app.stitch_staged
    told = []

    def stitched_then_a_cancel_comes(*arguments: Any) -> None:
        stitch(*arguments)
        told.append(cancel_job(storage, job_id))

    monkeypatch.setattr(modal_app, "stitch_staged", stitched_then_a_cancel_comes)

    run_job_on_workers(
        storage, job_id, tasks={spec.blender_version: worker}, ffmpeg=ffmpeg
    )

    assert told == [Cancel.CANCELLED]
    assert storage.claims == []
    assert job_status(storage, job_id) == JobStatus(JobState.CANCELLED, 4, 4)
    keys = [stored.key for stored in storage.list(job_prefix(job_id))]
    assert closed_key(job_id) in keys
    assert video_key(job_id) not in keys
    assert len(worker.calls) == 2
    assert worker.running == []
    assert worker.stopped == []


def a_link_is_in_the_way(chunks: Collection[Chunk]) -> None:
    raise LinkInTheWayError("'jobs/job-a/called' is a link")


def test_job_whose_marks_are_refused_below_a_link_ends_with_one_sentence_and_its_calls_stopped(
    storage: CountsListings, no_pause: None
) -> None:
    spec = replace(WIDE_SPEC, frame_end=32, chunk_size=8, max_workers=2)
    worker = SlowWorker(rounds=1_000)

    with pytest.raises(JobFailedError) as failed:
        render_on_workers(
            storage,
            "job-a",
            None,
            spec,
            spec.chunks(),
            tasks={"5.2.5": worker},
            called=a_link_is_in_the_way,
        )

    assert str(failed.value) == LINK_FOUND
    assert len(worker.calls) == 2
    assert worker.stopped == worker.calls


def test_job_with_a_link_where_its_marks_go_fails_with_that_sentence_and_touches_no_other_job(
    tmp_path: Path, spec: JobSpec, no_pause: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The whole job process on the storage of its mount, and the count as at any failure.

    The count is kept before the write that is refused, falls at no write
    after it, names the calls that were stopped at the last, and is forgotten
    once the job is closed.
    """
    storage = FolderWithoutLinks(tmp_path / "storage")
    monkeypatch.setattr(modal_app, "on_its_mount", lambda storage: storage)
    job_id = open_job(storage, replace(spec, max_workers=2))
    other = open_job(storage, spec)
    storage.put(called_key(other, Chunk(1, 2)), b"of the other job")
    (storage.root / "jobs" / job_id / "called").symlink_to(f"../{other}/called")
    others = sorted(stored.key for stored in storage.list(job_prefix(other)))
    counts = KeepsEveryWrite()
    worker = NamesItsCalls(rounds=1_000)

    run_job_on_workers(
        storage, job_id, tasks={spec.blender_version: worker}, counts=counts
    )

    assert job_status(storage, job_id) == JobStatus(JobState.FAILED, 0, 4, LINK_FOUND)
    assert storage.get(closed_key(job_id)) == b""
    assert len(worker.calls) == 2
    assert len(worker.stopped) == 2
    assert sorted(stored.key for stored in storage.list(job_prefix(other))) == others
    assert storage.get(called_key(other, Chunk(1, 2))) == b"of the other job"
    spent = [kept.meter["spent"] for kept in counts.written]
    assert len(spent) >= 2
    assert spent == sorted(spent)
    assert counts.written[-1].calls == ("fc-1", "fc-2")
    assert list(counts) == []


def test_stitch_that_is_refused_below_a_link_is_not_tried_again_and_ends_with_the_sentence(
    storage: CountsListings, spec: JobSpec, monkeypatch: pytest.MonkeyPatch
) -> None:
    job_id = open_job(storage, spec)
    tried = []

    def refused(*arguments: object) -> None:
        tried.append(arguments[1])
        raise LinkInTheWayError(f"'jobs/{job_id}/incoming' is a link")

    monkeypatch.setattr(modal_app, "stitch_staged", refused)

    with pytest.raises(JobFailedError) as failed:
        render_and_stitch(storage, job_id, lambda spec, chunks: [[] for _ in chunks])

    assert str(failed.value) == LINK_FOUND
    assert tried == [job_id]


def test_job_process_marks_the_chunks_it_called_in_storage_without_bytes(
    storage: CountsListings, spec: JobSpec
) -> None:
    job_id = open_job(storage, spec)
    worker = WorkerStandIn([[], []])

    run_job_on_workers(storage, job_id, tasks={spec.blender_version: worker})

    called = {stored.key: stored.size for stored in storage.list(called_prefix(job_id))}
    assert called == {called_key(job_id, chunk): 0 for chunk in spec.chunks()}


def test_job_process_marks_the_chunks_it_called_on_its_mount(
    tmp_path: Path, spec: JobSpec, monkeypatch: pytest.MonkeyPatch
) -> None:
    through_the_sdk = TellsHowItWasWritten(tmp_path / "storage")
    on_the_mount = TellsHowItWasWritten(tmp_path / "storage")
    monkeypatch.setattr(modal_app, "on_its_mount", lambda storage: on_the_mount)
    job_id = open_job(through_the_sdk, spec)
    worker = WorkerStandIn([[], []])

    run_job_on_workers(through_the_sdk, job_id, tasks={spec.blender_version: worker})

    marks = [called_key(job_id, chunk) for chunk in spec.chunks()]
    assert [key for write in on_the_mount.put_together for key in write] == marks
    assert through_the_sdk.put_together == []


def test_chunks_called_together_are_marked_in_one_write(
    storage: CountsListings,
) -> None:
    writes: list[list[str]] = []
    put_all = storage.put_all
    storage.put_all = lambda objects: (writes.append(list(objects)), put_all(objects))

    mark_called(storage, "job-a", [Chunk(1, 8), Chunk(9, 16)])

    assert writes == [
        [called_key("job-a", Chunk(1, 8)), called_key("job-a", Chunk(9, 16))]
    ]
    assert storage.get(called_key("job-a", Chunk(9, 16))) == b""


def test_frame_times_are_looked_for_every_two_seconds_until_they_are_there(
    storage: CountsListings, no_pause: None
) -> None:
    spec = replace(WIDE_SPEC, frame_end=16, chunk_size=8)
    looked_at: list[float] = []
    half_a_second_each_look = JumpingClock(0.5)

    def frame_times() -> list[float] | None:
        looked_at.append(half_a_second_each_look.now)
        return [4.0, 4.5, 5.0] if len(looked_at) == 3 else None

    render_on_workers(
        storage,
        "job-a",
        None,
        spec,
        spec.chunks(),
        tasks={"5.2.5": SlowWorker(rounds=40)},
        clock=half_a_second_each_look,
        frame_times=frame_times,
    )

    assert len(looked_at) == 3
    first, second, third = looked_at
    assert second - first >= FRAME_TIMES_LOOK_SECONDS <= third - second


@pytest.mark.parametrize(
    ("asked", "frames", "written"),
    [(True, 4, 3), (True, 3, 3), (True, 2, 2), (True, 1, 1), (False, 4, 0)],
)
def test_worker_that_is_asked_writes_when_it_stored_its_first_three_frames_or_all_it_has(
    storage: CountsListings, asked: bool, frames: int, written: int
) -> None:
    def render(storage: Storage, job_id: str, chunk: Chunk, **settings: Any) -> list:
        for frame in chunk.frames:
            settings["on_frame"](frame, settings["clock"]())
        storage.put_all(settings["beside_the_frames"]())
        return list(chunk.frames)

    chunk = Chunk(1, frames)

    assert rendered_chunk(storage, "job-a", chunk, render, frame_times=asked) == list(
        chunk.frames
    )

    stored_after = first_frame_times(storage, "job-a") or []
    assert len(stored_after) == written
    assert stored_after == sorted(stored_after)
    assert all(0 <= seconds < 1 for seconds in stored_after)


class ClockOfTheTest:
    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class TellsHowItWasWritten(CountsListings):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.put_alone: list[str] = []
        self.put_together: list[list[str]] = []

    def put(self, key: str, data: bytes) -> None:
        self.put_alone.append(key)
        super().put(key, data)

    def put_all(self, objects: Mapping[str, bytes]) -> None:
        self.put_together.append(list(objects))
        super().put_all(objects)


def test_worker_stores_its_frame_times_once_and_in_a_write_of_several_objects(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    spec: JobSpec,
    scene_file: Path,
    blender: Path,
) -> None:
    storage = TellsHowItWasWritten(tmp_path / "storage")
    storage.put_file(scene_key(SNAPSHOT_ID), scene_file)
    job_id = open_job(storage, spec)
    monkeypatch.setattr(modal_app, "BLENDER", str(blender))

    rendered_chunk(storage, job_id, Chunk(1, 4), frame_times=True)

    frame_times = frame_times_key(job_id, Chunk(1, 4))
    assert frame_times not in storage.put_alone
    assert [frame_times in write for write in storage.put_together].count(True) == 1
    written_after = first_frame_times(storage, job_id)
    assert len(written_after) == 3
    assert written_after == sorted(written_after)
    assert longest_write(storage, job_id) > 0


def test_frame_times_a_worker_writes_are_when_blender_wrote_the_frames(
    storage: CountsListings,
) -> None:
    clock = ClockOfTheTest(100.0)

    def stores_three_frames_together(
        storage: Storage, job_id: str, chunk: Chunk, **settings: Any
    ) -> list[int]:
        clock.now = 110.0
        for frame, written_at in ((1, 104.0), (2, 104.5), (3, 105.0)):
            settings["on_frame"](frame, written_at)
        storage.put_all(settings["beside_the_frames"]())
        return [1, 2, 3]

    rendered_chunk(
        storage,
        "job-a",
        Chunk(1, 3),
        stores_three_frames_together,
        frame_times=True,
        clock=clock,
    )

    assert first_frame_times(storage, "job-a") == [4.0, 4.5, 5.0]
    assert longest_write(storage, "job-a") == 6.0


@pytest.mark.parametrize("own_call", ["fc-of-this-worker", None])
def test_worker_names_its_call_with_the_frame_times_it_writes(
    storage: CountsListings, own_call: str | None
) -> None:
    def stores_three_frames(
        storage: Storage, job_id: str, chunk: Chunk, **settings: Any
    ) -> list[int]:
        for frame in (1, 2, 3):
            settings["on_frame"](frame, 100.0 + frame)
        storage.put_all(settings["beside_the_frames"]())
        return [1, 2, 3]

    rendered_chunk(
        storage,
        "job-a",
        Chunk(1, 3),
        stores_three_frames,
        frame_times=True,
        own_call=lambda: own_call,
    )

    [(_, call)] = frame_times_of_chunks(storage, "job-a", [Chunk(1, 3)]).values()
    assert call == own_call
    told = json.loads(storage.get(frame_times_key("job-a", Chunk(1, 3))))
    assert ("call" in told) == (own_call is not None)


def stores_frame_by_frame(
    storage: Storage, job_id: str, chunk: Chunk, **settings: Any
) -> list[int]:
    """Renders a chunk a frame a second, and writes each frame with what goes beside it."""
    for frame in chunk.frames:
        settings["on_frame"](frame, 100.0 + frame)
        storage.put_all(
            {
                frame_key(job_id, frame): b"a frame",
                **settings["beside_the_frames"](),
            }
        )
    return list(chunk.frames)


@pytest.mark.parametrize("own_call", ["fc-of-this-worker", None])
def test_worker_asked_for_its_first_frame_writes_it_with_that_frame_and_names_its_call(
    tmp_path: Path, own_call: str | None
) -> None:
    storage = TellsHowItWasWritten(tmp_path / "storage")
    clock = ClockOfTheTest(90.0)
    chunk = Chunk(1, 3)

    rendered_chunk(
        storage,
        "job-a",
        chunk,
        stores_frame_by_frame,
        first_frame=True,
        clock=clock,
        own_call=lambda: own_call,
    )

    key = first_frame_key("job-a", chunk)
    assert first_frames_of_chunks(storage, "job-a", [chunk]) == {
        chunk: (11.0, own_call)
    }
    assert key not in storage.put_alone
    with_it = [sorted(write) for write in storage.put_together if key in write]
    assert with_it == [sorted([frame_key("job-a", 1), key])]
    assert first_frame_times(storage, "job-a") is None


def test_worker_that_is_not_asked_for_its_first_frame_writes_none(
    storage: CountsListings,
) -> None:
    chunk = Chunk(1, 3)

    rendered_chunk(
        storage,
        "job-a",
        chunk,
        stores_frame_by_frame,
        frame_times=True,
        clock=ClockOfTheTest(90.0),
    )

    assert first_frames_of_chunks(storage, "job-a", [chunk]) == {}
    assert first_frame_times(storage, "job-a") is not None


def test_worker_of_a_chunk_of_one_frame_writes_no_first_frame_beside_its_frame_times(
    storage: CountsListings,
) -> None:
    chunk = Chunk(4, 4)

    rendered_chunk(
        storage,
        "job-a",
        chunk,
        stores_frame_by_frame,
        frame_times=True,
        first_frame=True,
        clock=ClockOfTheTest(90.0),
    )

    assert first_frames_of_chunks(storage, "job-a", [chunk]) == {}
    assert first_frame_times(storage, "job-a") is not None


def test_worker_function_hands_on_that_it_is_asked_for_its_first_frame(
    storage: CountsListings, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[Any] = []

    def rendered(*chunk: Any, first_frame: bool, **settings: Any) -> list[int]:
        asked.append(first_frame)
        return []

    monkeypatch.setattr(modal_app, "rendered_chunk", rendered)

    modal_app.render_chunk_task(storage, "job-a", 1, 2)
    modal_app.render_chunk_task(storage, "job-a", 1, 2, first_frame=True)

    assert asked == [False, True]


def test_estimate_of_a_job_counts_the_longest_wait_for_storage_once_for_every_chunk(
    storage: CountsListings, looks_every_round: None
) -> None:
    worker = RendersInContainers(
        rounds=3,
        containers=2,
        in_a_new_one=[12.4, 12.9, 13.4],
        in_one_that_rendered=[2.5, 3.0, 3.5],
    )
    writes = iter([0.7, 1.5])

    with_the_writes = render_on_workers(
        storage,
        "job-a",
        None,
        SIX_CHUNKS,
        SIX_CHUNKS.chunks(),
        tasks={"5.2.5": worker},
        clock=SetClock(),
        frame_times=partial(first_frame_times, storage, "job-a"),
        keep=worker.estimates.append,
        started=started_on_a_clock_that_stands_still(storage, "job-a"),
        container=partial(container_of, storage, "job-a"),
        later_start=partial(start_of_a_later_chunk, storage, "job-a"),
        write_seconds=lambda: next(writes),
    )

    assert with_the_writes == [[]] * 6
    at_first, with_the_later_start = worker.estimates
    stored_at_once = estimates_of(
        LocalFolderStorage(storage.root.parent / "another"),
        RendersInContainers(
            rounds=3,
            containers=2,
            in_a_new_one=[12.4, 12.9, 13.4],
            in_one_that_rendered=[2.5, 3.0, 3.5],
        ),
    )
    six_chunks, two_workers = 6, 2
    for estimate, without, write in zip(
        (at_first, with_the_later_start), stored_at_once, (0.7, 1.5), strict=True
    ):
        more = six_chunks * write
        assert estimate.cost == pytest.approx(
            without.cost + more * worker_second(None) + more / two_workers * JOB_SECOND,
            abs=0.00015,
        )
        assert estimate.seconds == pytest.approx(
            without.seconds + more / two_workers, abs=1
        )


def test_job_process_asks_the_frame_times_of_its_job_for_the_longest_wait(
    storage: CountsListings, spec: JobSpec, no_pause: None
) -> None:
    job = replace(spec, frame_end=16, chunk_size=8, max_workers=2, max_cost=1.0)
    waits = {}
    for wait in (0.0, 30.0):
        job_id = open_job(storage, job)
        keep_frame_times(storage, job_id, Chunk(9, 16), [4.0, 4.5, 5.0], wait)
        run_job_on_workers(
            storage,
            job_id,
            tasks={spec.blender_version: WritesFrameTimes(2, [4.0, 4.5, 5.0])},
        )
        waits[wait] = job_status(storage, job_id).estimated_cost

    more = 2 * 30
    assert waits[30.0] == pytest.approx(
        waits[0.0] + more * worker_second(None) + more / 2 * JOB_SECOND, abs=0.00015
    )


def test_job_for_a_blender_version_without_a_worker_fails_and_names_the_versions(
    storage: CountsListings, spec: JobSpec
) -> None:
    worker = WorkerStandIn()
    job_id = open_job(storage, replace(spec, blender_version=OTHER_BLENDER_VERSION))

    run_job_on_workers(storage, job_id, tasks={"5.3.0": worker, "5.2.5": worker})

    assert job_status(storage, job_id) == JobStatus(
        JobState.FAILED,
        0,
        4,
        f"The job needs Blender {OTHER_BLENDER_VERSION}, and this app has workers "
        "for Blender 5.2.5, 5.3.0 only.",
    )
    assert worker.calls == []


def test_job_process_that_modal_cancels_publishes_nothing_and_closes_the_job(
    storage: CountsListings, spec: JobSpec
) -> None:
    job_id = open_job(storage, spec)
    tasks = {spec.blender_version: CancelledWhileItRenders()}

    run_job_on_workers(storage, job_id, tasks=tasks)

    assert job_status(storage, job_id) == JobStatus(JobState.CANCELLED, 0, 4)
    assert closed_key(job_id) in [stored.key for stored in storage.list()]


def test_job_process_writes_the_id_of_its_own_call_before_it_hands_out_a_chunk(
    storage: CountsListings, spec: JobSpec
) -> None:
    job_id = open_job(storage, spec)
    recorded: list[bytes | None] = []

    class LooksForTheCall(WorkerStandIn):
        def spawn(self, *arguments: Any, **settings: Any) -> CallStandIn:
            recorded.append(storage.get(call_key(job_id)))
            return super().spawn(*arguments, **settings)

    run_job_on_workers(
        storage,
        job_id,
        tasks={spec.blender_version: LooksForTheCall([[], []])},
        own_call=lambda: "fc-01KJOBPROCESS",
    )

    assert recorded == [b"fc-01KJOBPROCESS"] * 2


def lines_of(written: str, job_id: str) -> list[str]:
    start = re.compile(rf"\S+ berd job {job_id}: ")
    return [start.sub("", line) for line in written.splitlines() if start.match(line)]


def test_job_process_writes_a_line_to_the_log_around_its_call_id_and_each_chunk_call(
    storage: CountsListings,
    spec: JobSpec,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MODAL_REGION", "us-east")
    job_id = open_job(storage, spec)
    worker = WorkerStandIn([[], [], []])

    run_job_on_workers(
        storage,
        job_id,
        tasks={spec.blender_version: worker},
        own_call=lambda: "fc-01KJOBPROCESS",
    )

    written = lines_of(capsys.readouterr().out, job_id)
    started = [call[2:4] for call in worker.calls]
    assert len(started) > 1
    assert written[:3] == [
        "the job process runs, its call is fc-01KJOBPROCESS",
        "the job process is in us-east",
        "the id of the call is written to storage",
    ]
    for start, end in started:
        before = (
            f"frames {start} to {end}: the job process starts the call of the chunk"
        )
        after = (
            f"frames {start} to {end}: the call of the chunk is started, without an id"
        )
        assert written.index(after) == written.index(before) + 1


def test_line_about_a_started_chunk_call_names_the_id_modal_gave_it() -> None:
    class CallOfModal:
        object_id = "fc-01KCHUNK"

    assert modal_app.id_of(CallOfModal()) == "fc-01KCHUNK"


@pytest.mark.parametrize(
    ("mounted", "about_the_volume"),
    [
        (True, "the Volume is mounted"),
        (False, "no Volume is mounted, storage goes through requests"),
    ],
    ids=["mounted", "not mounted"],
)
def test_worker_writes_a_line_to_the_log_at_each_step_of_a_chunk(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    mounted: bool,
    about_the_volume: str,
) -> None:
    storage = LocalFolderStorage(tmp_path / "storage")
    on_the_mount = LocalFolderStorage(tmp_path / "mount")
    monkeypatch.setenv("MODAL_REGION", "eu-south")
    monkeypatch.setattr(
        modal_app,
        "on_its_mount_alone",
        lambda given, volume, writes_below, found_there: (
            on_the_mount if mounted else given
        ),
    )
    rendered_with = []

    def render(
        storage: Storage,
        job_id: str,
        chunk: Chunk,
        blender: str,
        on_frame: Any,
        tell: Any,
        ended_by: Any,
        on_clock: Any,
        every: float,
        gpu_backend: Any,
        clock: Any,
        beside_the_frames: Any,
    ) -> list[int]:
        rendered_with.append(storage)
        tell("the job is read from storage")
        on_frame(9, clock())
        tell("the first frame is stored")
        on_frame(10, clock())
        return [9, 10]

    assert rendered_chunk(storage, "job-a", Chunk(9, 10), render) == [9, 10]

    assert rendered_with == [on_the_mount if mounted else storage]
    assert lines_of(capsys.readouterr().out, "job-a") == [
        "frames 9 to 10: the chunk is received",
        "frames 9 to 10: the worker is in eu-south",
        f"frames 9 to 10: {about_the_volume}",
        "frames 9 to 10: the start of the chunk is written to storage",
        "frames 9 to 10: the job is read from storage",
        "frames 9 to 10: the first frame is stored",
        "frames 9 to 10: 2 frames are stored, the chunk is done",
    ]


class CallThatIsGone:
    def get(self, timeout: float) -> None:
        raise RemoteError("Function call was cancelled by user or a failure.")


def swept_after_its_process_was_stopped(storage: Storage, job_id: str) -> None:
    storage.put(call_key(job_id), b"fc-01KJOBPROCESS")
    swept = sweep_jobs({job_id: storage}, find_call=lambda call_id: CallThatIsGone())
    assert swept["ended"] == [job_id]


class EndsWhenAFrameIsStored(CountsListings):
    def __init__(self, root: Path, frame: int, end: Callable[..., None]) -> None:
        super().__init__(root)
        self.frame = frame
        self.end = end

    def put_all(self, objects: Mapping[str, bytes]) -> None:
        super().put_all(objects)
        for key in objects:
            job_id = key.split("/")[1]
            if key == frame_key(job_id, self.frame):
                self.end(self, job_id)


@pytest.mark.parametrize(
    ("end", "state", "reason"),
    [
        (cancel_job, JobState.CANCELLED, None),
        (swept_after_its_process_was_stopped, JobState.FAILED, STOPPED_ON_MODAL),
    ],
    ids=["cancelled", "ended by the sweep"],
)
def test_worker_stops_within_a_look_of_the_end_of_its_job_and_keeps_its_frames(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    spec: JobSpec,
    scene_file: Path,
    blender: Path,
    end: Callable[..., None],
    state: JobState,
    reason: str | None,
) -> None:
    storage = EndsWhenAFrameIsStored(tmp_path / "storage", 2, end)
    storage.put_file(scene_key(SNAPSHOT_ID), scene_file)
    job_id = open_job(storage, replace(spec, frame_end=40))
    monkeypatch.setattr(modal_app, "BLENDER", str(blender))

    stored = rendered_chunk(storage, job_id, Chunk(1, 40), every=A_MOMENT)

    assert stored[:2] == [1, 2]
    assert len(stored) < 40
    assert job_status(storage, job_id) == JobStatus(state, len(stored), 40, reason)
    assert lines_of(capsys.readouterr().out, job_id)[-1] == (
        f"frames 1 to 40: the job has ended, so the chunk stops after {len(stored)} "
        "frames"
    )


HANGS = f"""#!{sys.executable}
import time

time.sleep({PROGRAM_SECONDS})
"""


@pytest.mark.parametrize("ending", [CANCEL, RESULT])
def test_worker_whose_blender_stores_no_frame_stops_when_its_job_has_ended(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    spec: JobSpec,
    scene_file: Path,
    ending: bytes,
) -> None:
    storage = CountsListings(tmp_path / "storage")
    storage.put_file(scene_key(SNAPSHOT_ID), scene_file)
    job_id = open_job(storage, spec)
    hangs = tmp_path / "blender-that-hangs"
    hangs.write_text(HANGS)
    hangs.chmod(0o755)
    monkeypatch.setattr(modal_app, "BLENDER", str(hangs))
    ends_the_job = threading.Timer(0.3, claim, [storage, job_id, ending])
    began = time.monotonic()
    ends_the_job.start()

    stored = rendered_chunk(storage, job_id, Chunk(1, 4), every=A_MOMENT)

    ends_the_job.join()
    assert stored == []
    assert 0.3 <= time.monotonic() - began < PROGRAM_SECONDS / 4
    lines = lines_of(capsys.readouterr().out, job_id)
    assert lines[-1] == (
        "frames 1 to 4: the job has ended, so the chunk stops after 0 frames"
    )
    assert storage.list(frames_prefix(job_id)) == []


@pytest.mark.parametrize("ending", [CANCEL, RESULT])
def test_worker_given_a_chunk_of_a_job_that_has_ended_starts_no_blender_and_fails_no_call(
    storage: CountsListings,
    spec: JobSpec,
    capsys: pytest.CaptureFixture[str],
    ending: bytes,
) -> None:
    job_id = open_job(storage, spec)
    assert claim(storage, job_id, ending)
    before = [stored.key for stored in storage.list()]

    assert rendered_chunk(storage, job_id, Chunk(3, 4)) == []

    assert [stored.key for stored in storage.list()] == [
        *before,
        started_key(job_id, Chunk(3, 4)),
    ]
    assert container_of(storage, job_id, Chunk(3, 4)) == chunk_start.THIS_CONTAINER
    assert lines_of(capsys.readouterr().out, job_id)[-1] == (
        "frames 3 to 4: the job has ended, so the chunk stops after 0 frames"
    )


class ToldOfItsCalls:
    """Stands in for what ends a worker container after its job, and keeps what it is told."""

    def __init__(self) -> None:
        self.told: list[str] = []
        self.looks: list[Callable[[], bool]] = []
        self.tells: list[Callable[[str], object]] = []

    def call_came(self) -> None:
        self.told.append("a call came")

    def call_ended(
        self, has_ended: Callable[[], bool], tell: Callable[[str], object]
    ) -> None:
        self.told.append("the call ended")
        self.looks.append(has_ended)
        self.tells.append(tell)


def test_worker_says_when_a_call_comes_and_ends_and_how_to_look_for_the_end_of_its_job(
    storage: CountsListings, spec: JobSpec, capsys: pytest.CaptureFixture[str]
) -> None:
    job_id = open_job(storage, spec)
    leaves = ToldOfItsCalls()
    seen_by_the_render: list[list[str]] = []

    def render(storage: Storage, job_id: str, chunk: Chunk, **settings: Any) -> list:
        seen_by_the_render.append(list(leaves.told))
        return [1, 2]

    assert rendered_chunk(storage, job_id, Chunk(1, 2), render, leaves=leaves) == [1, 2]

    assert seen_by_the_render == [["a call came"]]
    assert leaves.told == ["a call came", "the call ended"]
    [look], [tell] = leaves.looks, leaves.tells
    assert not look()
    assert claim(storage, job_id, RESULT)
    assert look()
    tell("the worker says this")
    assert lines_of(capsys.readouterr().out, job_id)[-1] == (
        "frames 1 to 2: the worker says this"
    )


def test_worker_says_that_a_call_ended_when_its_job_had_ended_and_when_it_failed(
    storage: CountsListings, spec: JobSpec
) -> None:
    job_id = open_job(storage, spec)
    of_another_build = open_job(storage, spec)
    keep_build(storage, of_another_build, BUILD_BEFORE)
    assert claim(storage, job_id, CANCEL)
    leaves = ToldOfItsCalls()

    assert rendered_chunk(storage, job_id, Chunk(1, 2), leaves=leaves) == []
    with pytest.raises(JobFailedError):
        rendered_chunk(storage, of_another_build, Chunk(1, 2), leaves=leaves)

    assert leaves.told == ["a call came", "the call ended"] * 2
    assert [look() for look in leaves.looks] == [True, False]


def test_worker_that_modal_stops_in_a_call_says_that_the_call_ended(
    storage: CountsListings, spec: JobSpec
) -> None:
    job_id = open_job(storage, spec)
    leaves = ToldOfItsCalls()

    def stopped_by_modal(*args: Any, **settings: Any) -> list[int]:
        raise InputCancellation

    with pytest.raises(InputCancellation):
        rendered_chunk(storage, job_id, Chunk(1, 2), stopped_by_modal, leaves=leaves)

    assert leaves.told == ["a call came", "the call ended"]


class FiredByTheTest:
    """Stands in for the wait of a worker after a call: the test says when it is over."""

    def __init__(self, seconds: float, work: Callable[[], object]) -> None:
        self.seconds = seconds
        self.fire = work

    def start(self) -> None:
        pass

    def cancel(self) -> None:
        pass


def test_worker_whose_call_modal_stopped_stays_while_its_job_goes_on_and_leaves_once_it_has_ended(
    storage: CountsListings, spec: JobSpec, capsys: pytest.CaptureFixture[str]
) -> None:
    job_id = open_job(storage, spec)
    waits: list[FiredByTheTest] = []
    left: list[str] = []

    def wait(seconds: float, work: Callable[[], object]) -> FiredByTheTest:
        waits.append(FiredByTheTest(seconds, work))
        return waits[-1]

    def stopped_by_modal(*args: Any, **settings: Any) -> list[int]:
        raise InputCancellation

    leaves = LeavesAfterItsJob(leave=lambda: left.append("left"), wait=wait)

    with pytest.raises(InputCancellation):
        rendered_chunk(storage, job_id, Chunk(1, 2), stopped_by_modal, leaves=leaves)
    waits[-1].fire()
    assert left == []

    with pytest.raises(InputCancellation):
        rendered_chunk(storage, job_id, Chunk(3, 4), stopped_by_modal, leaves=leaves)
    assert claim(storage, job_id, RESULT)
    waits[-1].fire()

    assert left == ["left"]
    assert [wait.seconds for wait in waits] == [2.0, 2.0]
    assert lines_of(capsys.readouterr().out, job_id)[-1] == (
        "frames 3 to 4: the job has ended and no call came since, so this worker "
        "container ends itself"
    )


def test_worker_looks_for_the_end_of_its_job_on_its_mount(
    storage: CountsListings, spec: JobSpec, monkeypatch: pytest.MonkeyPatch
) -> None:
    job_id = open_job(storage, spec)
    on_the_mount = CountsListings(storage.root.parent / "what the mount holds")
    asked_for: list[tuple[object, ...]] = []

    def its_mount(*asked: object) -> Storage:
        asked_for.append(asked)
        return on_the_mount

    monkeypatch.setattr(modal_app, "on_its_mount_alone", its_mount)
    leaves = ToldOfItsCalls()
    rendered_chunk(
        storage,
        job_id,
        Chunk(1, 2),
        lambda storage, job_id, chunk, **settings: [1, 2],
        volume="the Volume",
        leaves=leaves,
    )
    asked_for.clear()

    [look] = leaves.looks
    assert not look()
    assert claim(on_the_mount, job_id, RESULT)
    assert look()

    assert (
        asked_for == [(storage, "the Volume", f"jobs/{job_id}", [SNAPSHOTS_FOLDER])] * 2
    )


def test_worker_on_modal_with_the_folder_of_its_job_ends_itself_after_its_job(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    in_a_container = [False]
    monkeypatch.setattr(modal_app.modal, "is_local", lambda: not in_a_container[0])
    here = modal_app.leaves_after_its_job("the Volume")
    in_a_container[0] = True

    assert here is None
    assert modal_app.leaves_after_its_job(None) is None
    there = modal_app.leaves_after_its_job("the Volume")
    assert there is modal_app.LEAVES_AFTER_ITS_JOB
    assert isinstance(there, LeavesAfterItsJob)
    assert (there.leave, there.seconds) == (end_this_process, 2.0)


def test_worker_task_hands_on_what_ends_its_container_after_its_job(
    storage: CountsListings, spec: JobSpec, monkeypatch: pytest.MonkeyPatch
) -> None:
    job_id = open_job(storage, spec)
    assert claim(storage, job_id, CANCEL)
    leaves = ToldOfItsCalls()
    asked_with: list[object] = []

    def for_this_volume(volume: object) -> ToldOfItsCalls:
        asked_with.append(volume)
        return leaves

    monkeypatch.setattr(modal_app, "leaves_after_its_job", for_this_volume)

    assert modal_app.render_chunk_task(storage, job_id, 1, 2, "the Volume") == []

    assert asked_with == ["the Volume"]
    assert leaves.told == ["a call came", "the call ended"]


def test_worker_names_its_call_in_the_start_it_writes(
    storage: CountsListings, spec: JobSpec
) -> None:
    job_id = open_job(storage, spec)
    assert claim(storage, job_id, CANCEL)

    rendered_chunk(storage, job_id, Chunk(1, 2), own_call=lambda: "fc-of-this-worker")
    rendered_chunk(storage, job_id, Chunk(3, 4), own_call=lambda: None)

    assert storage.get(started_key(job_id, Chunk(1, 2))) == (
        f"{chunk_start.THIS_CONTAINER}\nfc-of-this-worker".encode()
    )
    assert call_named(storage, job_id, Chunk(1, 2)) == "fc-of-this-worker"
    assert container_of(storage, job_id, Chunk(1, 2)) == chunk_start.THIS_CONTAINER
    assert call_named(storage, job_id, Chunk(3, 4)) is None
    assert container_of(storage, job_id, Chunk(3, 4)) == chunk_start.THIS_CONTAINER


BUILD_BEFORE = "fedcba9876543210"


def test_worker_of_another_build_than_the_job_names_renders_nothing_of_it(
    storage: CountsListings, spec: JobSpec, capsys: pytest.CaptureFixture[str]
) -> None:
    job_id = open_job(storage, spec)
    keep_build(storage, job_id, BUILD_BEFORE)
    handed: list[Chunk] = []

    with pytest.raises(JobFailedError) as refused:
        rendered_chunk(
            storage,
            job_id,
            Chunk(1, 2),
            lambda storage, job_id, chunk, **settings: handed.append(chunk),
        )

    assert str(refused.value) == (
        "Modal started this worker on another build of the app than the one the "
        f"job was submitted to: on the build from source {source_fingerprint()}, "
        "where the job names fedcba9876543210. That can happen in the seconds "
        "after a deploy. Nothing was rendered there. Submit the snapshot again."
    )
    assert handed == []
    assert started_chunks(storage, job_id) == {}


def test_worker_of_the_build_the_job_names_renders_its_chunk(
    storage: CountsListings, spec: JobSpec
) -> None:
    job_id = open_job(storage, spec)
    keep_build(storage, job_id, source_fingerprint())

    stored = rendered_chunk(
        storage,
        job_id,
        Chunk(1, 2),
        lambda storage, job_id, chunk, **settings: [1, 2],
    )

    assert stored == [1, 2]
    assert set(started_chunks(storage, job_id)) == {Chunk(1, 2)}


def test_job_process_of_another_build_than_the_job_names_fails_the_job_and_calls_no_worker(
    storage: CountsListings, spec: JobSpec
) -> None:
    worker = WorkerStandIn([[1, 2], [3, 4]])
    job_id = open_job(storage, spec)
    keep_build(storage, job_id, BUILD_BEFORE)

    run_job_on_workers(storage, job_id, tasks={spec.blender_version: worker})

    status = job_status(storage, job_id)
    assert status.state is JobState.FAILED
    assert status.last_error == (
        "Modal started the job process on another build of the app than the one "
        f"the job was submitted to: on the build from source {source_fingerprint()}, "
        "where the job names fedcba9876543210. That can happen in the seconds "
        "after a deploy. Nothing was rendered there. Submit the snapshot again."
    )
    assert worker.calls == []
    assert worker.asked_for == []


def test_job_process_of_the_build_the_job_names_hands_out_its_chunks(
    storage: CountsListings, spec: JobSpec
) -> None:
    worker = WorkerStandIn([[], []])
    job_id = open_job(storage, spec)
    keep_build(storage, job_id, source_fingerprint())

    run_job_on_workers(storage, job_id, tasks={spec.blender_version: worker})

    assert [call[2:4] for call in worker.calls] == [(1, 2), (3, 4)]


def test_job_process_of_a_job_is_asked_for_with_the_job_in_its_environment() -> None:
    storage = LocalFolderStorage(Path("unused"))
    function = WorkerStandIn()
    function.with_options = lambda **options: options

    of_a_job = with_its_volume(function, storage, region="us-east", job_id="5c07d2e9")

    assert of_a_job == {
        "gpu": None,
        "volumes": {},
        "region": "us-east",
        "env": {"BERD_JOB": "5c07d2e9"},
    }
    assert "env" not in with_its_volume(function, storage, region="us-east")


class CountsReads(LocalFolderStorage):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.read: list[str] = []

    def get(self, key: str) -> bytes:
        self.read.append(key)
        return super().get(key)


@pytest.mark.parametrize("ending", [CANCEL, RESULT])
def test_worker_has_the_render_look_for_the_end_of_its_job_every_five_seconds(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], ending: bytes
) -> None:
    storage = CountsReads(tmp_path / "storage")
    job_id = open_job(storage, WIDE_SPEC)
    handed = []

    def looks_three_times(
        storage: Storage, job_id: str, chunk: Chunk, **settings: Any
    ) -> list[int]:
        handed.append(settings["every"])
        settings["on_frame"](1, settings["clock"]())
        settings["on_clock"]()
        settings["on_clock"]()
        assert claim(storage, job_id, ending)
        settings["on_clock"]()
        raise AssertionError("The render went on after its job had ended")

    stored = rendered_chunk(storage, job_id, Chunk(1, 40), looks_three_times)

    assert handed == [WATCH_SECONDS] == [5]
    assert stored == [1]
    assert storage.read == [build_key(job_id), *[job_process.claim_key(job_id)] * 3]
    told = lines_of(capsys.readouterr().out, job_id)
    took = [line for line in told if "the first look for the end of the job" in line]
    assert len(took) == 1
    assert re.fullmatch(
        r"frames 1 to 40: the first look for the end of the job took 0\.\d\d seconds",
        took[0],
    )


def test_worker_writes_that_it_started_on_its_chunk_before_it_renders(
    storage: CountsListings,
) -> None:
    started_when_it_renders = []

    def render(storage: Storage, job_id: str, chunk: Chunk, **settings: Any) -> list:
        started_when_it_renders.append(set(started_chunks(storage, job_id)))
        return []

    rendered_chunk(storage, "job-a", Chunk(3, 4), render)

    assert started_when_it_renders == [{Chunk(3, 4)}]


class WorkerInContainers(SlowWorker):
    object_id = "fu-of-this-job"

    def __init__(self, rounds: int, containers: Sequence[str]) -> None:
        super().__init__(rounds)
        self.containers = list(containers)
        self.listed_by_modal: dict[str, set[str]] = {}
        self.asked_of_modal: list[tuple[str, int]] = []

    def spawn(self, *arguments: Any, **more: Any) -> "SlowCall":
        call = super().spawn(*arguments, **more)
        call.object_id = f"fc-{len(self.calls)}"
        container = self.containers[len(self.calls) % len(self.containers)]
        self.listed_by_modal[call.object_id] = {container}
        return call

    def listed(self, function_id: str, calls: int) -> dict[str, set[str]]:
        self.asked_of_modal.append((function_id, calls))
        return dict(self.listed_by_modal)


@pytest.fixture
def looks_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(modal_containers, "LOOK_SECONDS", 0)
    monkeypatch.setattr(chunk_start, "LOOK_SECONDS", 0)


def test_worker_container_is_stopped_while_the_other_chunks_still_render(
    storage: CountsListings, no_pause: None, looks_at_once: None
) -> None:
    spec = replace(WIDE_SPEC, frame_end=6, chunk_size=1, max_workers=2)
    worker = WorkerInContainers(rounds=2, containers=["ta-1", "ta-2", "ta-3"])
    stopped: list[str] = []
    rendering_at_the_stop: list[int] = []

    def stop(container: str) -> None:
        stopped.append(container)
        rendering_at_the_stop.append(len(worker.running))

    render_on_workers(
        storage,
        "job-a",
        None,
        spec,
        spec.chunks(),
        tasks={"5.2.5": worker},
        containers_listed=worker.listed,
        stop_worker=stop,
    )

    assert sorted(stopped) == ["ta-1", "ta-2", "ta-3"]
    assert rendering_at_the_stop[0] > 0


def test_job_process_has_stopped_each_worker_container_when_it_returns(
    storage: CountsListings,
    spec: JobSpec,
    no_pause: None,
    looks_at_once: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    job = replace(spec, frame_end=6, chunk_size=1, max_workers=2)
    job_id = open_job(storage, job)
    worker = WorkerInContainers(rounds=2, containers=["ta-1", "ta-2", "ta-3"])
    stopped: list[str] = []

    def takes_a_while(container: str) -> None:
        time.sleep(0.05)
        stopped.append(container)

    run_job_on_workers(
        storage,
        job_id,
        tasks={job.blender_version: worker},
        containers_listed=worker.listed,
        stop_worker=takes_a_while,
    )

    assert sorted(stopped) == ["ta-1", "ta-2", "ta-3"]
    told = lines_of(capsys.readouterr().out, job_id)
    assert sorted(line for line in told if "container" in line) == [
        f"the worker container {container} has no chunk left and is stopped"
        for container in ("ta-1", "ta-2", "ta-3")
    ]


def test_job_ends_while_the_stops_of_its_worker_containers_are_still_under_way(
    storage: CountsListings, spec: JobSpec, no_pause: None, looks_at_once: None
) -> None:
    job = replace(spec, frame_end=4, chunk_size=1, max_workers=4)
    job_id = open_job(storage, job)
    worker = WorkerInContainers(rounds=1, containers=["ta-1", "ta-2", "ta-3", "ta-4"])
    long_enough = 5.0
    ended_during_the_stop: list[bool] = []

    def waits_for_the_end_of_the_job(container: str) -> None:
        patience = time.monotonic() + long_enough
        while time.monotonic() < patience:
            if job_process.content(storage, closed_key(job_id)) is not None:
                break
            time.sleep(0.01)
        ended_during_the_stop.append(
            job_process.content(storage, closed_key(job_id)) is not None
        )

    began = time.monotonic()
    run_job_on_workers(
        storage,
        job_id,
        tasks={job.blender_version: worker},
        containers_listed=worker.listed,
        stop_worker=waits_for_the_end_of_the_job,
    )

    assert ended_during_the_stop == [True] * 4
    assert time.monotonic() - began < long_enough


def test_job_process_asks_modal_for_the_calls_of_the_worker_function_of_its_job(
    storage: CountsListings, spec: JobSpec, no_pause: None, looks_at_once: None
) -> None:
    job = replace(spec, frame_end=2, chunk_size=1, max_workers=2)
    job_id = open_job(storage, job)
    worker = WorkerInContainers(rounds=1, containers=["ta-1"])

    run_job_on_workers(
        storage,
        job_id,
        tasks={job.blender_version: worker},
        containers_listed=worker.listed,
        stop_worker=lambda container: None,
    )

    assert set(worker.asked_of_modal) == {("fu-of-this-job", calls_to_list(2))}


def test_job_process_stops_no_worker_container_while_a_chunk_waits_to_go_out(
    storage: CountsListings, spec: JobSpec, no_pause: None, looks_at_once: None
) -> None:
    job = replace(spec, frame_end=6, chunk_size=1, max_workers=2)
    job_id = open_job(storage, job)
    worker = WorkerInContainers(rounds=2, containers=["ta-1", "ta-2", "ta-3"])
    out_at_the_stop: list[int] = []

    run_job_on_workers(
        storage,
        job_id,
        tasks={job.blender_version: worker},
        containers_listed=worker.listed,
        stop_worker=lambda container: out_at_the_stop.append(len(worker.calls)),
    )

    assert out_at_the_stop == [6, 6, 6]


def test_start_mark_that_names_a_container_of_another_job_stops_nothing(
    storage: CountsListings, spec: JobSpec, no_pause: None, looks_at_once: None
) -> None:
    job = replace(spec, frame_end=4, chunk_size=1, max_workers=2)
    job_id = open_job(storage, job)

    class WritesForeignContainers(WorkerInContainers):
        def spawn(self, storage: Storage, job_id: str, *frames: Any, **more: Any):
            chunk = Chunk(*frames[:2])
            storage.put(started_key(job_id, chunk), b"ta-of-another-job")
            storage.put(f"{job_prefix(job_id)}container", b"ta-of-the-job-process")
            return super().spawn(storage, job_id, *frames, **more)

    worker = WritesForeignContainers(rounds=2, containers=["ta-1", "ta-2"])
    stopped: list[str] = []

    run_job_on_workers(
        storage,
        job_id,
        tasks={job.blender_version: worker},
        containers_listed=worker.listed,
        stop_worker=stopped.append,
    )

    assert sorted(stopped) == ["ta-1", "ta-2"]


def test_container_modal_lists_for_a_call_of_another_job_is_not_stopped(
    storage: CountsListings, spec: JobSpec, no_pause: None, looks_at_once: None
) -> None:
    job = replace(spec, frame_end=2, chunk_size=1, max_workers=2)
    job_id = open_job(storage, job)
    worker = WorkerInContainers(rounds=2, containers=["ta-1"])
    worker.listed_by_modal["fc-of-another-job"] = {"ta-of-another-job"}
    stopped: list[str] = []

    run_job_on_workers(
        storage,
        job_id,
        tasks={job.blender_version: worker},
        containers_listed=worker.listed,
        stop_worker=stopped.append,
    )

    assert stopped == ["ta-1"]


def test_job_process_stops_the_worker_containers_of_a_job_that_fails(
    storage: CountsListings, no_pause: None, looks_at_once: None
) -> None:
    spec = replace(WIDE_SPEC, frame_end=3, chunk_size=1, max_cost=0.05)
    worker = WorkerInContainers(rounds=1_000, containers=["ta-1", "ta-2"])
    stopped: list[str] = []

    with pytest.raises(JobFailedError, match="reached its cost limit"):
        render_on_workers(
            storage,
            "job-a",
            None,
            spec,
            spec.chunks(),
            tasks={"5.2.5": worker},
            clock=JumpingClock(60),
            containers_listed=worker.listed,
            stop_worker=stopped.append,
        )

    assert worker.stopped == worker.calls
    assert stopped == ["ta-1", "ta-2"]


@pytest.mark.parametrize(
    ("list_of_modal", "ends"),
    [
        ("given", "rendered"),
        ("refused", "reached its limit"),
        ("not asked for", "started no worker"),
    ],
)
def test_job_holds_15_seconds_for_a_container_it_can_stop_and_30_for_one_it_cannot(
    storage: CountsListings,
    no_pause: None,
    looks_at_once: None,
    list_of_modal: str,
    ends: str,
) -> None:
    two_chunks = replace(WIDE_SPEC, frame_end=2, chunk_size=1, max_cost=0.012)
    chunks = two_chunks.chunks()
    worker = WorkerInContainers(rounds=3, containers=["ta-1", "ta-2"])

    def refused(function_id: str, calls: int) -> dict[str, set[str]]:
        raise RuntimeError("Received :status = '401'")

    lists = {"given": worker.listed, "refused": refused, "not asked for": None}

    def render() -> list[object]:
        return render_on_workers(
            storage,
            "job-a",
            None,
            two_chunks,
            chunks,
            tasks={"5.2.5": worker},
            clock=SetClock(),
            started=lambda: dict.fromkeys(chunks, 0.0),
            container=lambda chunk: f"worker {chunk.start}",
            containers_listed=lists[list_of_modal],
            stop_worker=lambda container: None,
        )

    stopped = outside_chunks(2, worker_second(None), STOPPED_SECONDS)
    left_alone = outside_chunks(2, worker_second(None), LEFT_ALONE_SECONDS)
    assert stopped < 0.012 < left_alone
    if ends == "rendered":
        assert render() == [[], []]
    elif ends == "reached its limit":
        with pytest.raises(JobFailedError, match=r"reached its cost limit of \$0\.012"):
            render()
        assert len(worker.calls) == 2
    else:
        with pytest.raises(JobFailedError, match="so no worker was started"):
            render()
        assert worker.calls == []


def test_job_process_that_is_given_no_list_of_modal_stops_no_container(
    storage: CountsListings, spec: JobSpec, no_pause: None, looks_at_once: None
) -> None:
    job_id = open_job(storage, spec)
    stopped: list[str] = []

    run_job_on_workers(
        storage,
        job_id,
        tasks={spec.blender_version: WorkerStandIn([[], []])},
        stop_worker=stopped.append,
    )

    assert stopped == []


def test_worker_hands_the_render_the_claim_as_what_ends_its_job(
    storage: CountsListings,
) -> None:
    handed = []

    def render(storage: Storage, job_id: str, chunk: Chunk, **settings: Any) -> list:
        handed.append(settings["ended_by"])
        return []

    rendered_chunk(storage, "job-a", Chunk(1, 2), render)

    assert handed == [["jobs/job-a/claim"]]


def test_job_process_fetches_the_frames_while_its_chunks_render_and_none_again_after(
    tmp_path: Path,
    spec: JobSpec,
    ffmpeg: Path,
    probe_video: Callable[[Path], dict[str, Any]],
) -> None:
    storage = LocalFolderStorage(tmp_path / "storage")
    through_requests = CountsReads(tmp_path / "storage")
    job_id = open_job(storage, spec)
    frames = [frame_key(job_id, frame) for frame in spec.frames]
    read_while_it_rendered = []

    def workers_render(spec: JobSpec, chunks: Sequence[Chunk]) -> list[list[int]]:
        for key in frames:
            storage.put(key, a_frame())
        deadline = time.monotonic() + PROGRAM_SECONDS
        while sorted(set(through_requests.read)) != frames:
            assert time.monotonic() < deadline, "The frames were not fetched"
            time.sleep(0.05)
        read_while_it_rendered.extend(through_requests.read)
        return [[] for _ in chunks]

    staged = render_and_stitch(
        storage, job_id, workers_render, ffmpeg, through_requests
    )

    assert sorted(read_while_it_rendered) == frames
    assert through_requests.read == read_while_it_rendered
    storage.get_file(staged, tmp_path / "render.mp4")
    assert probe_video(tmp_path / "render.mp4")["nb_read_frames"] == "4"


def test_job_process_outside_a_call_of_modal_writes_no_call(
    storage: CountsListings, spec: JobSpec
) -> None:
    job_id = open_job(storage, spec)

    run_job_on_workers(
        storage, job_id, tasks={spec.blender_version: WorkerStandIn([[], []])}
    )

    assert call_key(job_id) not in [stored.key for stored in storage.list()]


@pytest.mark.parametrize("ending", [CANCEL, RESULT])
def test_job_that_has_ended_before_its_process_starts_is_handed_to_no_worker(
    storage: CountsListings, spec: JobSpec, ending: bytes
) -> None:
    worker = WorkerStandIn([[], []])
    job_id = open_job(storage, spec)
    assert claim(storage, job_id, ending)

    run_job_on_workers(storage, job_id, tasks={spec.blender_version: worker})

    assert worker.calls == []
    stored = [found.key for found in storage.list()]
    assert closed_key(job_id) in stored
    assert (cancel_key(job_id) in stored) == (ending == CANCEL)
    assert video_key(job_id) not in stored


class CancelledInStorageWhileItRenders(SlowWorker):
    def __init__(self, clock: JumpingClock, at_the_get: int) -> None:
        super().__init__(rounds=1_000)
        self.clock = clock
        self.gets_until_the_cancel = at_the_get
        self.cancelled_at: float | None = None

    def spawn(
        self, storage: Storage, job_id: str, *chunk: Any, **settings: Any
    ) -> SlowCall:
        call = super().spawn(storage, job_id, *chunk, **settings)
        still_running = call.get

        def get(timeout: float) -> object:
            self.gets_until_the_cancel -= 1
            if not self.gets_until_the_cancel:
                cancel_job(storage, job_id)
                self.cancelled_at = self.clock.now
            return still_running(timeout)

        call.get = get
        return call


def test_job_cancelled_in_storage_alone_stops_its_chunks_within_the_watch(
    storage: CountsListings, spec: JobSpec, no_pause: None
) -> None:
    spec = replace(spec, max_workers=2)
    job_id = open_job(storage, spec)
    half_a_second_each_look = JumpingClock(0.5)
    worker = CancelledInStorageWhileItRenders(half_a_second_each_look, at_the_get=7)

    with pytest.raises(JobCancelledError):
        render_on_workers(
            storage,
            job_id,
            None,
            spec,
            spec.chunks(),
            tasks={spec.blender_version: worker},
            clock=half_a_second_each_look,
            look_for_the_end=EndWatch(storage, job_id, half_a_second_each_look).look,
        )

    assert worker.calls == [
        (storage, job_id, 1, 2, None),
        (storage, job_id, 3, 4, None),
    ]
    assert worker.stopped == worker.calls
    assert 0 < half_a_second_each_look.now - worker.cancelled_at <= WATCH_SECONDS + 1


def test_job_whose_process_modal_stops_fails_and_says_what_can_have_stopped_it(
    storage: CountsListings, spec: JobSpec
) -> None:
    job_id = open_job(storage, spec)

    run_job_on_workers(storage, job_id, tasks={spec.blender_version: CancelledWorker()})

    assert job_status(storage, job_id) == JobStatus(
        JobState.FAILED,
        0,
        4,
        "The process of the job on Modal stopped before the job had ended: it was "
        "cancelled there, its app was stopped, or it ran into its time limit. "
        "Submit the snapshot again.",
    )
    assert closed_key(job_id) in [stored.key for stored in storage.list()]


def test_call_that_modal_cancels_passes_through_the_chunks_to_the_job_process() -> None:
    with pytest.raises(InputCancellation):
        render_on_workers(
            LocalFolderStorage(Path("unused")),
            "job-a",
            None,
            WIDE_SPEC,
            [Chunk(1, 2)],
            tasks={"5.2.5": CancelledWorker()},
        )


def test_chunk_that_ends_with_a_timeout_of_its_own_is_not_taken_for_one_still_running(
    storage: CountsListings,
) -> None:
    def times_out(*arguments: Any, **settings: Any) -> list[int]:
        raise TimeoutError("The read operation timed out")

    with pytest.raises(
        ChunkTimedOutError, match="The read operation timed out"
    ) as ended:
        rendered_chunk(storage, "job-a", Chunk(1, 2), times_out)

    assert not isinstance(ended.value, TimeoutError)
    assert rendered_chunk(storage, "job-a", Chunk(1, 2), lambda *a, **b: [1, 2]) == [
        1,
        2,
    ]


def test_missing_worker_is_a_failure_of_the_job_not_an_unexpected_error() -> None:
    with pytest.raises(JobFailedError):
        render_on_workers(
            LocalFolderStorage(Path("unused")), "job-a", None, WIDE_SPEC, [], tasks={}
        )


def test_app_has_one_worker_for_each_blender_the_lock_pins_for_linux() -> None:
    pinned = [blender.version for blender in pinned_blenders(WORKER_PLATFORM)]

    assert sorted(CHUNK_TASKS) == sorted(pinned)
    assert pinned
    assert chunk_task_name("5.2.5") == "render_chunk_blender_5_2_5"
    assert len({chunk_task_name(version) for version in ("5.2.5", "5.3.0")}) == 2


@pytest.fixture
def archive(tmp_path: Path) -> Path:
    tree = tmp_path / "tree" / "blender-test"
    tree.mkdir(parents=True)
    executable = tree / "blender"
    executable.write_text("#!/bin/sh\necho 'Blender 9.9.9'\n")
    executable.chmod(0o755)
    path = tmp_path / f"blender-test-{uuid.uuid4().hex}.tar.xz"
    with tarfile.open(path, "w:xz") as tar:
        tar.add(tree, arcname=tree.name)
    return path


def fetch(blender: PinnedBlender, folder: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["sh", "-c", fetch_blender(blender, str(folder))],
        capture_output=True,
        text=True,
        timeout=PROGRAM_SECONDS,
    )


def test_image_takes_blender_from_the_first_source_that_matches_the_pinned_sha256(
    archive: Path, tmp_path: Path
) -> None:
    tampered = tmp_path / "tampered" / archive.name
    tampered.parent.mkdir()
    tampered.write_bytes(b"not the pinned archive")
    missing = tmp_path / "missing" / archive.name
    blender = PinnedBlender(
        version="9.9.9",
        archive=archive.name,
        sha256=hashlib.sha256(archive.read_bytes()).hexdigest(),
        size=archive.stat().st_size,
        urls=(missing.as_uri(), tampered.as_uri(), archive.as_uri()),
    )

    fetched = fetch(blender, tmp_path / "opt" / "blender")

    assert fetched.returncode == 0, fetched.stderr
    assert fetched.stdout.splitlines()[-1] == "Blender 9.9.9"
    assert (tmp_path / "opt" / "blender" / "blender").is_file()
    assert not Path("/tmp", archive.name).exists()


def test_image_does_not_build_when_no_source_matches_the_pinned_sha256(
    archive: Path, tmp_path: Path
) -> None:
    blender = PinnedBlender(
        version="9.9.9",
        archive=archive.name,
        sha256="0" * 64,
        size=archive.stat().st_size,
        urls=(archive.as_uri(), archive.as_uri()),
    )

    fetched = fetch(blender, tmp_path / "opt" / "blender")
    Path("/tmp", archive.name).unlink(missing_ok=True)

    assert fetched.returncode != 0
    assert not (tmp_path / "opt").exists()


def modules_after(program: str, folder: Path) -> set[str]:
    listed = subprocess.run(
        [sys.executable, "-I", "-c", program],
        cwd=folder,
        capture_output=True,
        text=True,
        timeout=PROGRAM_SECONDS,
        check=True,
    )
    return set(json.loads(listed.stdout))


def declared_with(setting: str, folder: Path) -> dict[str, Any]:
    declared = subprocess.run(
        [sys.executable, "-I", "-c", DECLARED.replace("{setting}", setting)],
        cwd=folder,
        capture_output=True,
        text=True,
        timeout=PROGRAM_SECONDS,
        check=True,
    )
    return json.loads(declared.stdout)


def test_workers_and_the_function_that_compiles_kernels_are_declared_cut_off_from_modal(
    tmp_path: Path,
) -> None:
    assert declared_with("restrict_modal_access", tmp_path) == {
        **{chunk_task_name(version): True for version in CHUNK_TASKS},
        **{compile_task_name(version): True for version in COMPILE_TASKS},
        JOB_PROCESS: False,
        LINKS_FUNCTION: False,
        SWEEP: False,
        EXPIRY: False,
    }


def test_workers_and_the_function_that_compiles_kernels_are_declared_without_network(
    tmp_path: Path,
) -> None:
    assert declared_with("block_network", tmp_path) == {
        **{chunk_task_name(version): True for version in CHUNK_TASKS},
        **{compile_task_name(version): True for version in COMPILE_TASKS},
        JOB_PROCESS: False,
        LINKS_FUNCTION: False,
        SWEEP: False,
        EXPIRY: False,
    }


def test_container_of_the_function_that_compiles_kernels_ends_with_its_one_call(
    tmp_path: Path,
) -> None:
    assert declared_with("single_use_containers", tmp_path) == {
        **{chunk_task_name(version): False for version in CHUNK_TASKS},
        **{compile_task_name(version): True for version in COMPILE_TASKS},
        JOB_PROCESS: False,
        LINKS_FUNCTION: False,
        SWEEP: False,
        EXPIRY: False,
    }
    assert declared_with("timeout", tmp_path)[
        compile_task_name(next(iter(COMPILE_TASKS)))
    ] == (10 * 60)


def test_app_has_one_scheduled_function_and_it_is_the_sweep(tmp_path: Path) -> None:
    scheduled = {
        function: schedule
        for function, schedule in declared_with("schedule", tmp_path).items()
        if schedule
    }

    assert list(scheduled) == [SWEEP]
    assert scheduled[SWEEP].split() == ["period", "{", "minutes:", "5", "}"]
    time_limits = declared_with("timeout", tmp_path)
    assert (time_limits[SWEEP], time_limits[EXPIRY]) == (4 * 60, 6 * 60 * 60)


def test_worker_and_job_process_import_only_what_their_images_have(
    tmp_path: Path,
) -> None:
    with_the_app = modules_after(IMPORTED.format(module=modal_app.__name__), tmp_path)
    with_modal_alone = modules_after(IMPORTED.format(module="modal"), tmp_path)
    installed = packages_distributions()

    beyond_modal = {
        name
        for name in with_the_app - with_modal_alone
        if name in installed and name != "berd"
    }

    assert beyond_modal == set(REQUIREMENTS) == {"zstandard"}


def test_kernel_cache_of_the_gpu_has_a_folder_of_its_own() -> None:
    assert KERNEL_CACHE.startswith("/var/cache/")
    assert not KERNEL_CACHE.startswith(modal_app.BLENDER_FOLDER)


def test_help_names_the_deploy_command(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["--help"])

    assert "deploy" in capsys.readouterr().out


TOO_FAST = "App create rate limit exceeded. Please wait and retry."
OUT_OF_CREDIT = "The workspace has used all of its credit."


class RefusesAtFirst:
    def __init__(self, *refusals: str) -> None:
        self.refusals = list(refusals)
        self.asked = 0

    def __call__(self, *, name: str, strategy: str) -> None:
        self.asked += 1
        if self.refusals:
            raise ResourceExhaustedError(self.refusals.pop(0))


@pytest.fixture
def modal_refuses(monkeypatch: pytest.MonkeyPatch) -> Callable[..., RefusesAtFirst]:
    def refusing(*refusals: str) -> RefusesAtFirst:
        deploys = RefusesAtFirst(*refusals)
        monkeypatch.setattr(modal_app.app, "deploy", deploys)
        monkeypatch.setattr(modal_app.app, "set_tags", lambda tags: None)
        monkeypatch.setattr(modal_app.links, "get_web_url", lambda: "")
        return deploys

    return refusing


def test_deploy_waits_and_tries_again_while_modal_says_apps_are_made_too_fast(
    modal_refuses: Callable[..., RefusesAtFirst],
) -> None:
    deploys = modal_refuses(TOO_FAST, TOO_FAST)
    waited: list[float] = []
    told: list[str] = []

    deployed = modal_app.deploy("render-farm", pause=waited.append, tell=told.append)

    assert deployed["app"] == "render-farm"
    assert deploys.asked == 3
    assert waited == [10, 20]
    assert told == [
        "Modal limits how fast a workspace makes apps: App create rate limit "
        "exceeded. Please wait and retry. Trying again in 10 seconds.",
        "Modal limits how fast a workspace makes apps: App create rate limit "
        "exceeded. Please wait and retry. Trying again in 20 seconds.",
    ]


def test_deploy_gives_up_with_what_modal_said_when_the_limit_does_not_lift(
    modal_refuses: Callable[..., RefusesAtFirst],
) -> None:
    deploys = modal_refuses(*[TOO_FAST] * 10)
    waited: list[float] = []

    with pytest.raises(ResourceExhaustedError, match="App create rate limit exceeded"):
        modal_app.deploy("render-farm", pause=waited.append, tell=lambda line: None)

    assert deploys.asked == 4
    assert waited == [10, 20, 30]
    assert sum(waited) < modal_backend.DEPLOY_SECONDS


def test_deploy_does_not_wait_for_a_limit_that_waiting_does_not_lift(
    modal_refuses: Callable[..., RefusesAtFirst],
) -> None:
    deploys = modal_refuses(OUT_OF_CREDIT)
    waited: list[float] = []

    with pytest.raises(ResourceExhaustedError, match="used all of its credit"):
        modal_app.deploy("render-farm", pause=waited.append, tell=lambda line: None)

    assert deploys.asked == 1
    assert waited == []


def test_wait_for_the_rate_limit_is_told_on_stderr_and_the_json_stays_alone_on_stdout(
    modal_refuses: Callable[..., RefusesAtFirst],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    modal_refuses(TOO_FAST)
    monkeypatch.setattr(modal_rate_limit, "wait_a_while", lambda seconds: None)
    monkeypatch.setattr(modal_deploy, "jobs_on_the_app", NotEnded)

    status = main(["deploy"])

    captured = capsys.readouterr()
    assert status == 0
    assert json.loads(captured.out)["app"] == APP_NAME
    assert captured.err == (
        "Modal limits how fast a workspace makes apps: App create rate limit "
        "exceeded. Please wait and retry. Trying again in 10 seconds.\n"
    )


def test_deploy_command_ends_in_one_line_when_the_limit_does_not_lift(
    modal_refuses: Callable[..., RefusesAtFirst],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    modal_refuses(*[TOO_FAST] * 10)
    monkeypatch.setattr(modal_rate_limit, "wait_a_while", lambda seconds: None)
    monkeypatch.setattr(modal_deploy, "jobs_on_the_app", NotEnded)

    status = main(["deploy"])

    captured = capsys.readouterr()
    assert status == 1
    assert captured.out == ""
    assert captured.err.splitlines()[-1] == (
        "berd deploy: App create rate limit exceeded. Please wait and retry."
    )
    assert len(captured.err.splitlines()) == 4


def test_deploy_puts_the_app_under_the_given_name_and_tells_what_is_in_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    done = []
    monkeypatch.setattr(
        modal_app.app,
        "deploy",
        lambda *, name, strategy: done.append(("deploy", name, strategy)),
    )
    monkeypatch.setattr(
        modal_app.app, "set_tags", lambda tags: done.append(("stamp", tags))
    )
    monkeypatch.setattr(
        modal_app.links, "get_web_url", lambda: f"https://{done[0][1]}.example"
    )

    deployed = modal_app.deploy("render-farm")

    assert done == [
        ("deploy", "render-farm", "recreate"),
        ("stamp", {**modal_app.stamp(), "berd-app": "render-farm"}),
    ]
    assert deployed == {
        "app": "render-farm",
        "version": version("berd"),
        "job_process": "run_job",
        "links": "https://render-farm.example",
        "workers": {
            blender.version: chunk_task_name(blender.version)
            for blender in pinned_blenders(WORKER_PLATFORM)
        },
    }
    assert JOB_PROCESS == "run_job"
    assert APP_NAME == "berd"


def test_stamp_of_the_app_is_the_version_of_the_package_and_the_blenders_it_renders_with(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert modal_app.stamp() == {
        "berd-version": version("berd"),
        "blender-versions": "_".join(
            sorted(blender.version for blender in pinned_blenders(WORKER_PLATFORM))
        ),
        "berd-source": modal_app.source_fingerprint(),
    }

    monkeypatch.setattr(modal_app, "version", lambda package: "0.2.0rc1+checkout.7")
    monkeypatch.setattr(modal_app, "CHUNK_TASKS", {"5.3.0": None, "5.2.5": None})

    stamped = modal_app.stamp()

    assert stamped == {
        "berd-version": "0.2.0rc1",
        "blender-versions": "5.2.5_5.3.0",
        "berd-source": modal_app.source_fingerprint(),
    }
    assert all(
        TAG_MODAL_TAKES.fullmatch(text) for tag in stamped.items() for text in tag
    )


def package_in(folder: Path, files: dict[str, str]) -> Path:
    for name, content in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    return folder


SOURCE = {"cli.py": "print(1)", "locks/versions.toml": "[blender]", "core/job.py": ""}


def test_fingerprint_of_the_source_is_the_same_for_the_same_code_and_pins(
    tmp_path: Path,
) -> None:
    here = package_in(tmp_path / "here", SOURCE)
    there = package_in(tmp_path / "there", dict(reversed(SOURCE.items())))
    package_in(
        there,
        {
            "__pycache__/cli.cpython-313.pyc": "compiled",
            "core/__pycache__/job.py": "left by a tool",
            "agent/skill.md": "text",
            ".DS_Store": "of a Mac",
        },
    )

    assert modal_app.source_fingerprint(here) == modal_app.source_fingerprint(there)
    assert TAG_MODAL_TAKES.fullmatch(modal_app.source_fingerprint(here))
    assert len(modal_app.source_fingerprint()) == 16
    assert modal_app.source_fingerprint() == modal_app.source_fingerprint()


@pytest.mark.parametrize(
    "changed",
    [
        {"cli.py": "print(2)"},
        {"locks/versions.toml": "[blender]\nversion = 1"},
        {"core/new.py": ""},
    ],
    ids=["code", "pins", "new module"],
)
def test_fingerprint_of_the_source_changes_with_the_code_and_with_the_pins(
    tmp_path: Path, changed: dict[str, str]
) -> None:
    before = package_in(tmp_path / "before", SOURCE)
    after = package_in(tmp_path / "after", {**SOURCE, **changed})

    assert modal_app.source_fingerprint(before) != modal_app.source_fingerprint(after)


def test_fingerprint_of_the_source_changes_with_a_requirement_of_the_images(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = package_in(tmp_path / "package", SOURCE)
    before = modal_app.source_fingerprint(package)

    monkeypatch.setattr(modal_app, "version", lambda name: "99.0")

    assert modal_app.source_fingerprint(package) != before


def test_moving_a_file_of_the_source_changes_the_fingerprint(tmp_path: Path) -> None:
    before = package_in(tmp_path / "before", {"a.py": "one", "b.py": ""})
    after = package_in(tmp_path / "after", {"a.py": "", "b.py": "one"})

    assert modal_app.source_fingerprint(before) != modal_app.source_fingerprint(after)


def git(*arguments: str, folder: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *arguments], cwd=folder, capture_output=True, text=True, check=False
    )


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for variable in [name for name in os.environ if name.startswith("GIT_")]:
        monkeypatch.delenv(variable)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    folder = tmp_path / "checkout"
    folder.mkdir()
    for arguments in (
        ("init", "--quiet", "--initial-branch", BRANCH),
        ("config", "user.name", AUTHOR),
        ("config", "user.email", AUTHOR_EMAIL),
        ("commit", "--quiet", "--allow-empty", "--message", "A commit"),
        ("remote", "add", "origin", REMOTE_WITH_A_TOKEN),
    ):
        assert git(*arguments, folder=folder).returncode == 0
    return folder


def what_git_tells() -> dict[str, str]:
    told = asyncio.run(get_git_commit_info())
    if told is None:
        return {}
    return {
        "remote": told.repo_url,
        "branch": told.branch,
        "author": told.author_name,
        "email": told.author_email,
        "commit": told.commit_hash,
    }


def test_deploy_from_a_checkout_lets_modal_learn_nothing_from_git(
    checkout: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(checkout)
    commit = git("rev-parse", "HEAD").stdout.strip()
    told_during_the_deploy = []

    def modal_deploys(*, name: str, strategy: str) -> None:
        told_during_the_deploy.append(what_git_tells())
        told_during_the_deploy.append(git("remote", "get-url", "origin").stdout)

    monkeypatch.setattr(modal_app.app, "deploy", modal_deploys)
    monkeypatch.setattr(modal_app.app, "set_tags", lambda tags: None)
    monkeypatch.setattr(modal_app.links, "get_web_url", lambda: "")
    told_outside = what_git_tells()

    modal_app.deploy("render-farm")

    assert told_outside == {
        "remote": REMOTE_WITH_A_TOKEN,
        "branch": BRANCH,
        "author": AUTHOR,
        "email": AUTHOR_EMAIL,
        "commit": commit,
    }
    assert told_during_the_deploy == [{}, ""]
    assert what_git_tells() == told_outside
    assert "GIT_DIR" not in os.environ


def test_deploy_hides_a_checkout_that_git_is_pointed_at_from_elsewhere(
    checkout: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GIT_DIR", str(checkout / ".git"))
    told_during_the_deploy = []
    monkeypatch.setattr(
        modal_app.app,
        "deploy",
        lambda *, name, strategy: told_during_the_deploy.append(what_git_tells()),
    )
    monkeypatch.setattr(modal_app.app, "set_tags", lambda tags: None)
    monkeypatch.setattr(modal_app.links, "get_web_url", lambda: "")
    assert what_git_tells()["remote"] == REMOTE_WITH_A_TOKEN

    modal_app.deploy("render-farm")

    assert told_during_the_deploy == [{}]
    assert os.environ["GIT_DIR"] == str(checkout / ".git")
    assert what_git_tells()["remote"] == REMOTE_WITH_A_TOKEN


def test_git_finds_the_checkout_again_after_a_deploy_that_failed(
    checkout: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(checkout)

    def modal_refuses(*, name: str, strategy: str) -> None:
        raise modal.exception.AuthError("Token missing.")

    monkeypatch.setattr(modal_app.app, "deploy", modal_refuses)

    with pytest.raises(modal.exception.AuthError):
        modal_app.deploy("render-farm")

    assert what_git_tells()["remote"] == REMOTE_WITH_A_TOKEN
    assert "GIT_DIR" not in os.environ
    with no_checkout_for_git():
        assert what_git_tells() == {}
        hidden_in = Path(os.environ["GIT_DIR"])
        assert list(hidden_in.iterdir()) == []
    assert not hidden_in.exists()


def test_deploy_prints_what_it_deployed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    deployed = {"app": APP_NAME, "job_process": JOB_PROCESS, "workers": {}}
    monkeypatch.setattr(modal_app, "deploy", lambda: deployed)
    monkeypatch.setattr(modal_deploy, "jobs_on_the_app", NotEnded)

    status = main(["deploy"])

    assert status == 0
    assert json.loads(capsys.readouterr().out) == deployed


def test_deploy_that_modal_refuses_exits_1_with_what_modal_said(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def image_does_not_build() -> dict[str, Any]:
        raise ImageBuildError("Image build for im-1 failed.", "im-1")

    monkeypatch.setattr(modal_app, "deploy", image_does_not_build)
    monkeypatch.setattr(modal_deploy, "jobs_on_the_app", NotEnded)

    status = main(["deploy"])

    captured = capsys.readouterr()
    assert status == 1
    assert captured.out == ""
    assert captured.err == "berd deploy: Image build for im-1 failed.\n"


def test_deploy_over_the_limit_of_scheduled_functions_says_so_and_what_to_do_in_one_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def no_room(*, name: str, strategy: str) -> None:
        raise InvalidError(SCHEDULE_LIMIT_OF_MODAL)

    monkeypatch.setattr(modal_app.app, "deploy", no_room)
    monkeypatch.setattr(modal_deploy, "jobs_on_the_app", NotEnded)

    with pytest.raises(ScheduleLimitError) as refused:
        modal_app.deploy("render-farm")
    status = main(["deploy"])

    assert str(refused.value) == (
        "The Modal workspace may have 5 functions with a schedule over all its "
        "apps, and with the app render-farm it would have more, so the app was not "
        "deployed. Stop an app that is not needed (`modal app list`, then `modal "
        "app stop <app>`), or move the workspace to a plan that allows more. Modal "
        "said: Deployment failed: reached limit of 5 scheduled functions "
        "(# already deployed => 4, # in this app => 2)."
    )
    captured = capsys.readouterr()
    assert status == 1
    assert captured.out == ""
    assert (
        captured.err
        == "berd deploy: " + str(refused.value).replace("render-farm", APP_NAME) + "\n"
    )


def test_deploy_that_modal_refuses_for_another_reason_fails_with_what_modal_said(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    refusal = InvalidError("Cannot use `recreate` with a staged deployment")

    def refuse(*, name: str, strategy: str) -> None:
        raise refusal

    monkeypatch.setattr(modal_app.app, "deploy", refuse)

    with pytest.raises(InvalidError) as refused:
        modal_app.deploy("render-farm")

    assert refused.value is refusal


def test_deploy_that_modal_never_answers_exits_1_in_time_and_says_to_deploy_again(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    answers_after_all = threading.Event()
    monkeypatch.setattr(modal_app, "deploy", lambda: answers_after_all.wait(20))
    monkeypatch.setattr(modal_deploy, "jobs_on_the_app", NotEnded)
    monkeypatch.setattr(modal_deploy, "DEPLOY_SECONDS", 0.3)
    began = time.monotonic()

    try:
        status = main(["deploy"])
    finally:
        answers_after_all.set()

    captured = capsys.readouterr()
    assert time.monotonic() - began < 10
    assert status == 1
    assert captured.out == ""
    assert captured.err == (
        "berd deploy: Modal did not answer within 0.3 seconds when the app "
        "berd was deployed. Until a deploy has ended, the app on Modal may "
        "be the one from before. Run `berd deploy` again.\n"
    )


def test_deploy_without_a_modal_token_exits_1_and_names_the_variables_to_set(
    tmp_path: Path,
) -> None:
    without_a_token = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith("MODAL_")
    }

    completed = subprocess.run(
        [sys.executable, "-c", DEPLOY],
        cwd=tmp_path,
        env={**without_a_token, "HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=PROGRAM_SECONDS,
    )

    assert completed.returncode == 1
    assert completed.stdout == ""
    assert completed.stderr == f"berd deploy: {NO_TOKEN}\n"


@pytest.mark.modal
def test_cap_of_one_job_on_modal_leaves_the_workers_of_another_job_and_of_the_app_alone(
    deployed_app: str, modal_volume_storage: ModalVolumeStorage, spec: JobSpec
) -> None:
    modal_volume_storage.put("jobs/job-a/open", b"")
    of_the_app = modal.Function.from_name(
        deployed_app, chunk_task_name(spec.blender_version)
    )
    of_job_a, of_job_b = (
        with_the_folder_of_its_job(
            of_the_app,
            modal_volume_storage,
            None,
            job_id,
            4,
            regions_of_workers(None),
        )
        for job_id in ("job-a", "job-b")
    )
    for function in (of_the_app, of_job_a, of_job_b):
        function.hydrate()

    container_cap.set_on_modal(of_job_a, 2)

    assert len({of_the_app.object_id, of_job_a.object_id, of_job_b.object_id}) == 3
    assert of_job_a.autoscaler.settings().max_containers == 2
    assert of_job_b.autoscaler.settings().max_containers == 4
    assert of_the_app.autoscaler.settings().max_containers == MAX_WORKERS


@pytest.mark.modal
def test_deploy_leaves_the_job_process_and_a_worker_for_each_pinned_blender(
    deployed_app: str,
) -> None:
    deployed = modal_app.deploy(deployed_app)

    assert modal.App.lookup(deployed_app).get_tags() == {
        **modal_app.stamp(),
        APP_TAG: deployed_app,
    }
    links = modal.Function.from_name(deployed_app, LINKS_FUNCTION).get_web_url()
    assert deployed == {
        "app": deployed_app,
        "version": version("berd"),
        "job_process": JOB_PROCESS,
        "links": links,
        "workers": {
            version: chunk_task_name(version) for version in sorted(CHUNK_TASKS)
        },
    }
    assert links.startswith("https://")
    assert deployed_app in links
    compiles = [compile_task_name(version) for version in sorted(COMPILE_TASKS)]
    workers = deployed["workers"].values()
    for function in (JOB_PROCESS, SWEEP, EXPIRY, *workers, *compiles):
        modal.Function.from_name(deployed_app, function).hydrate()
        assert not modal.Function.from_name(deployed_app, function).get_web_url()
    assert modal.Volume.from_name(KERNEL_SETS_VOLUME).hydrate().object_id


@pytest.mark.modal
def test_deploy_from_a_checkout_sends_modal_nothing_that_git_knows(
    deployed_app: str, checkout: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(checkout)
    commit = git("rev-parse", "HEAD").stdout.strip()
    sent = []
    call_unary, call_stream = _Client._call_unary, _Client._call_stream

    async def recorded_unary(self, method, request, **options):
        sent.append((method.name.rpartition("/")[2], request.SerializeToString()))
        return await call_unary(self, method, request, **options)

    def recorded_stream(self, method, request, **options):
        sent.append((method.name.rpartition("/")[2], request.SerializeToString()))
        return call_stream(self, method, request, **options)

    monkeypatch.setattr(_Client, "_call_unary", recorded_unary)
    monkeypatch.setattr(_Client, "_call_stream", recorded_stream)

    modal_app.deploy(deployed_app)

    assert "AppPublish" in [method for method, _ in sent]
    assert deployed_app.encode() in b"".join(request for _, request in sent)
    for told in (
        "token-in-the-address",
        "studio/film",
        BRANCH,
        AUTHOR,
        AUTHOR_EMAIL,
        commit,
    ):
        assert [method for method, request in sent if told.encode() in request] == []


def job_process_of(app: str, storage: Storage | None = None) -> modal.Function:
    """The job process of a deployed app, asked for in the region the backend asks for.

    With a storage it mounts the Volume, as the backend starts it.
    """
    job_process = modal.Function.from_name(app, JOB_PROCESS)
    if storage is None:
        return job_process.with_options(region=JOB_REGION)
    return with_its_volume(job_process, storage, region=JOB_REGION)


@pytest.mark.parametrize("mounted", [True, False], ids=["mounted", "not mounted"])
def test_job_process_a_test_starts_is_asked_for_in_the_region_the_backend_asks_for(
    storage: CountsListings, monkeypatch: pytest.MonkeyPatch, mounted: bool
) -> None:
    job_process = WorkerStandIn()
    looked_up: list[tuple[str, str]] = []

    def from_name(app: str, name: str) -> WorkerStandIn:
        looked_up.append((app, name))
        return job_process

    monkeypatch.setattr(modal.Function, "from_name", from_name)

    job_process_of("berd-test-0123456789ab", storage if mounted else None)

    assert looked_up == [("berd-test-0123456789ab", "run_job")]
    assert JOB_REGION == "us-east"
    assert [asked["region"] for asked in job_process.asked_for] == [JOB_REGION]
    assert [asked.get("volumes") for asked in job_process.asked_for] == [
        {} if mounted else None
    ]


@pytest.mark.modal
def test_job_given_to_the_deployed_app_renders_on_its_workers_and_ends_with_a_video(
    deployed_app: str,
    modal_volume_storage: ModalVolumeStorage,
    spec: JobSpec,
    scene_file: Path,
    probe_video: Callable[[Path], dict[str, Any]],
    tmp_path: Path,
    leave_aside: Callable[[ModalVolumeStorage, str], str],
    left_aside: Callable[[ModalVolumeStorage, str], list[str]],
) -> None:
    modal_volume_storage.put_file(scene_key(SNAPSHOT_ID), scene_file)
    job_id = open_job(modal_volume_storage, spec)
    leave_aside(modal_volume_storage, f"jobs/{job_id}")

    job_process_of(deployed_app).remote(modal_volume_storage, job_id)

    assert left_aside(modal_volume_storage, f"jobs/{job_id}") == []
    assert job_status(modal_volume_storage, job_id) == JobStatus(JobState.DONE, 4, 4)
    stored = [found.key for found in modal_volume_storage.list(job_prefix(job_id))]
    assert closed_key(job_id) in stored
    assert job_prefix(job_id) + scene_key(SNAPSHOT_ID) in stored
    assert [found.key for found in modal_volume_storage.list("snapshots/")] == [
        scene_key(SNAPSHOT_ID)
    ]
    assert set(started_chunks(modal_volume_storage, job_id)) == set(spec.chunks())
    modal_volume_storage.get_file(video_key(job_id), tmp_path / "render.mp4")
    assert probe_video(tmp_path / "render.mp4")["nb_read_frames"] == "4"


@pytest.mark.modal
def test_job_on_modal_whose_frames_ask_for_more_memory_starts_and_ends_with_a_video(
    deployed_app: str,
    modal_volume_storage: ModalVolumeStorage,
    spec: JobSpec,
    scene_file: Path,
) -> None:
    """The scene is small. Its manifest says 4096 by 3072, and the memory follows that."""
    storage = modal_volume_storage
    storage.put_file(scene_key(SNAPSHOT_ID), scene_file)
    job_id = job_of_a_scene_that_renders_with(storage, spec, "CYCLES", LARGE_FRAME)
    job_process = with_its_volume(
        modal.Function.from_name(deployed_app, JOB_PROCESS),
        storage,
        region=JOB_REGION,
        memory_mib=JOB_MIB_OF_A_LARGE_FRAME,
    )

    job_process.remote(storage, job_id)

    assert job_status(storage, job_id) == JobStatus(JobState.DONE, 4, 4)
    assert video_key(job_id) in [
        found.key for found in storage.list(job_prefix(job_id))
    ]


def wait_for(done: Callable[[], bool], seconds: float, what: str) -> None:
    deadline = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < deadline, f"Waited {seconds} seconds for {what}"
        time.sleep(1)


@pytest.mark.modal(seconds=420)
def test_job_process_on_modal_whose_container_is_stopped_starts_again_and_goes_on_with_its_count(
    deployed_app: str,
    modal_volume_storage: ModalVolumeStorage,
    spec: JobSpec,
    slow_scene_file: Path,
) -> None:
    """Modal starts a call again when the container it ran in is ended, as at a preemption."""
    storage = modal_volume_storage
    storage.put_file(scene_key(SNAPSHOT_ID), slow_scene_file)
    frames = 16
    one_long_chunk = replace(spec, frame_end=frames, chunk_size=frames, max_cost=0.5)
    counts = modal.Dict.from_name(counts_of(deployed_app), create_if_missing=True)
    job_id = open_job(storage, one_long_chunk)

    def count() -> Kept | None:
        kept = counts.get(job_id)
        return None if kept is None else Kept.from_json(kept)

    def counts_a_frame() -> bool:
        kept = count()
        rendered = job_status(storage, job_id).frames_done
        return bool(kept and kept.calls and kept.meter["spent"] > 0 and rendered)

    submitted = time.time()
    run_job = job_process_of(deployed_app, storage)
    job_process = run_job.spawn(storage, job_id)
    wait_for(counts_a_frame, 120, "a count of the job with a frame rendered")
    before = count()
    (its_container,) = containers_of_calls(run_job.object_id, 20)[job_process.object_id]
    stop_container(its_container)

    def goes_on_with_another_call() -> bool:
        kept = count()
        return bool(kept and kept.calls and kept.calls != before.calls)

    wait_for(goes_on_with_another_call, 120, "a count of the second start")
    after = count()

    assert made_at(job_process.object_id, time.time()) == pytest.approx(
        submitted, abs=30
    )
    assert after.meter["spent"] > before.meter["spent"]
    assert after.meter["worker_seconds"] > before.meter["worker_seconds"]
    assert after.seconds > before.seconds
    assert after.seconds == pytest.approx(after.at - submitted, abs=40)
    with pytest.raises(Exception, match=r"(?i)cancel"):
        modal.FunctionCall.from_id(before.calls[0]).get(timeout=PROGRAM_SECONDS)
    assert job_process.get(timeout=SECOND_START_SECONDS) is None
    assert job_status(storage, job_id) == JobStatus(JobState.DONE, frames, frames)
    assert counts.get(job_id) is None


@pytest.mark.modal
def test_job_on_modal_whose_submitter_kept_no_call_stops_on_a_cancel_in_storage(
    deployed_app: str,
    modal_volume_storage: ModalVolumeStorage,
    spec: JobSpec,
    slow_scene_file: Path,
    slow_scene_frames: int,
) -> None:
    storage = modal_volume_storage
    storage.put_file(scene_key(SNAPSHOT_ID), slow_scene_file)
    ends_by_itself = replace(
        spec, frame_end=slow_scene_frames, chunk_size=slow_scene_frames, max_cost=0.02
    )
    run_job = job_process_of(deployed_app)

    def rendered(job_id: str) -> int:
        return job_status(storage, job_id).frames_done

    def keys_of(job_id: str) -> list[str]:
        return [stored.key for stored in storage.list(job_prefix(job_id))]

    before_a_frame = open_job(storage, ends_by_itself)
    first = run_job.spawn(storage, before_a_frame)
    wait_for(lambda: call_key(before_a_frame) in keys_of(before_a_frame), 60, "a call")
    cancel_job(storage, before_a_frame)
    while_it_renders = open_job(storage, ends_by_itself)
    second = job_process_of(deployed_app, storage).spawn(storage, while_it_renders)
    wait_for(lambda: rendered(while_it_renders) > 0, 90, "a frame")
    cancel_job(storage, while_it_renders)

    assert first.get(timeout=60) is None
    assert second.get(timeout=60) is None
    assert storage.get(call_key(while_it_renders)) == second.object_id.encode()
    for job_id in (before_a_frame, while_it_renders):
        assert job_status(storage, job_id).state is JobState.CANCELLED
        assert closed_key(job_id) in keys_of(job_id)
    frames = rendered(while_it_renders)
    time.sleep(8)
    assert rendered(while_it_renders) == frames < slow_scene_frames
    assert rendered(before_a_frame) < slow_scene_frames


@pytest.mark.modal
def test_worker_on_modal_refuses_a_chunk_of_a_job_that_was_cancelled_after_it_mounted(
    deployed_app: str,
    modal_volume_storage: ModalVolumeStorage,
    spec: JobSpec,
    scene_file: Path,
) -> None:
    storage = modal_volume_storage
    storage.put_file(scene_key(SNAPSHOT_ID), scene_file)
    job_id = open_job(storage, spec)
    worker = worker_of_a_job(
        modal.Function.from_name(deployed_app, chunk_task_name(spec.blender_version)),
        storage,
        None,
        job_id,
        spec.snapshot_id,
    )

    volume = volume_to_hand_on(storage)

    first = worker.spawn(storage, job_id, 1, 2, volume)
    first.get(timeout=240)
    cancel_job(storage, job_id)
    with pytest.raises(JobError, match="is cancelled"):
        worker.remote(storage, job_id, 3, 4, volume)

    assert call_named(storage, job_id, Chunk(1, 2)) == first.object_id
    assert sorted(stored.key for stored in storage.list(frames_prefix(job_id))) == [
        frame_key(job_id, 1),
        frame_key(job_id, 2),
    ]


LASTS_AT_MOST_SECONDS = 15.0


def wait_until(holds: Callable[[], bool], at_most: float) -> None:
    began = time.monotonic()
    while not holds():
        assert time.monotonic() - began < at_most
        time.sleep(0.5)


def every_minute_of(function_id: str, since: float) -> Cores:
    """What Modal tells now of a function since then, its minutes added up."""
    return sum(cores_of(function_id, since, time.time()).values(), Cores())


def an_answer_with_cores_used(function_id: str, since: float, at_most: float) -> Cores:
    """One answer of Modal that has the cores asked for and the cores used.

    Of a function's first seconds Modal tells the cores asked for before the cores used, and
    an answer with both can be followed by one with neither, so one answer is taken whole.
    """
    began = time.monotonic()
    while True:
        told = every_minute_of(function_id, since)
        if told.asked_for > 0 and told.used > 0:
            return told
        assert time.monotonic() - began < at_most
        time.sleep(1)


@synchronizer.create_blocking
async def kept_of_the_container(container: str) -> api_pb2.TaskInfo:
    """What Modal keeps of a container: when it started, when it ended and how."""
    client = await _Client.from_env()
    answer = await client._stub.TaskGetInfo(
        api_pb2.TaskGetInfoRequest(task_id=container)
    )
    return answer.info


def has_its_answer(call: modal.FunctionCall) -> bool:
    try:
        call.get(timeout=0)
    except TimeoutError:
        return False
    except Exception:
        return True
    return True


@pytest.mark.modal
def test_worker_on_modal_that_comes_for_calls_of_a_job_that_has_ended_is_gone_within_seconds(
    deployed_app: str,
    modal_volume_storage: ModalVolumeStorage,
    spec: JobSpec,
    scene_file: Path,
) -> None:
    storage = modal_volume_storage
    storage.put_file(scene_key(SNAPSHOT_ID), scene_file)
    job_id = open_job(storage, spec)
    worker = worker_of_a_job(
        modal.Function.from_name(deployed_app, chunk_task_name(spec.blender_version)),
        storage,
        None,
        job_id,
        spec.snapshot_id,
        workers=1,
    )
    volume = volume_to_hand_on(storage)
    cancel_job(storage, job_id)
    before = job_status(storage, job_id)

    waiting = [
        worker.spawn(storage, job_id, first, first + 1, volume) for first in (1, 3)
    ]
    for call in waiting:
        call.cancel()
    wait_until(lambda: all(has_its_answer(call) for call in waiting), at_most=240)
    [container] = set().union(*containers_of_calls(worker.object_id, 10).values())
    wait_until(lambda: kept_of_the_container(container).finished_at > 0, at_most=120)

    kept = kept_of_the_container(container)
    assert kept.finished_at - kept.started_at < LASTS_AT_MOST_SECONDS
    assert kept.result.status == api_pb2.GenericResult.GENERIC_STATUS_SUCCESS
    assert worker.get_current_stats().backlog == 0
    assert job_status(storage, job_id) == before
    assert storage.list(frames_prefix(job_id)) == []
    with pytest.raises(JobError, match="is cancelled"):
        worker.remote(storage, job_id, 3, 4, volume)


@pytest.mark.modal
def test_worker_on_modal_without_a_gpu_fails_a_chunk_that_is_to_render_with_optix(
    deployed_app: str,
    modal_volume_storage: ModalVolumeStorage,
    spec: JobSpec,
    scene_file: Path,
) -> None:
    storage = modal_volume_storage
    storage.put_file(scene_key(SNAPSHOT_ID), scene_file)
    job_id = open_job(storage, spec)
    storage.put(kept_key(job_id, "OPTIX", GPU), b"not an archive of kernel caches")
    worker = worker_of_a_job(
        modal.Function.from_name(deployed_app, chunk_task_name(spec.blender_version)),
        storage,
        None,
        job_id,
        spec.snapshot_id,
    )
    volume = volume_to_hand_on(storage)

    with pytest.raises(RenderError, match="Blender finds no OPTIX device on this"):
        worker.remote(storage, job_id, 1, 2, volume, gpu_backend="OPTIX", card=GPU)

    in_the_job = kept_key(job_id, "OPTIX", GPU)
    assert storage.get(in_the_job) == b"not an archive of kernel caches"
    assert list(storage.list(frames_prefix(job_id))) == []
    assert list(storage.list(devices_prefix(job_id))) == []


@pytest.mark.modal
def test_job_on_modal_takes_the_start_of_later_chunks_from_one_whose_container_rendered(
    deployed_app: str,
    modal_volume_storage: ModalVolumeStorage,
    spec: JobSpec,
    scene_file: Path,
) -> None:
    storage = modal_volume_storage
    storage.put_file(scene_key(SNAPSHOT_ID), scene_file)
    run_job = job_process_of(deployed_app, storage)
    four_chunks = replace(spec, frame_end=32, chunk_size=8, max_workers=1, max_cost=0.1)
    chunks = four_chunks.chunks()
    job_id = open_job(storage, four_chunks)

    run_job.spawn(storage, job_id).get(timeout=240)

    status = job_status(storage, job_id)
    assert (status.state, status.frames_done) == (JobState.DONE, 32)
    assert 0 < status.estimated_cost < 0.1
    containers = [container_of(storage, job_id, chunk) for chunk in chunks]
    assert None not in containers
    assert len(set(containers)) < len(chunks)
    keys = [stored.key for stored in storage.list(frame_times_prefix(job_id))]
    wrote = [chunk for chunk in chunks if frame_times_key(job_id, chunk) in keys]
    assert wrote[:2] == chunks[:2]
    assert chunks[-1] not in wrote


@pytest.mark.modal
def test_job_on_modal_is_estimated_while_it_renders_and_stops_above_its_limit(
    deployed_app: str,
    modal_volume_storage: ModalVolumeStorage,
    spec: JobSpec,
    scene_file: Path,
    slow_scene_file: Path,
) -> None:
    """The job that is stopped renders the slow scene in two chunks of 1,000 frames.

    So a worker that went on after the stop would store a frame every few
    seconds for an hour, and the frames tell. A worker that is stopped can
    still store what it had rendered: Modal ends its container some seconds
    after the stop, and the count holds `STOPPED_SECONDS` for that. The frames
    are read once that time is over, and must stand still from then on.
    """
    storage = modal_volume_storage
    storage.put_file(scene_key(SNAPSHOT_ID), scene_file)
    storage.put_file(scene_key(SLOW_SNAPSHOT_ID), slow_scene_file)
    run_job = job_process_of(deployed_app, storage)
    two_chunks = replace(spec, frame_end=8, chunk_size=4, max_workers=2)
    long_chunks = replace(
        spec,
        snapshot_id=SLOW_SNAPSHOT_ID,
        frame_end=2000,
        chunk_size=1000,
        max_workers=2,
    )
    too_long = open_job(storage, replace(long_chunks, max_cost=0.1))
    short = open_job(storage, replace(two_chunks, max_cost=0.1))

    calls = [run_job.spawn(storage, too_long), run_job.spawn(storage, short)]
    for call in calls:
        call.get(timeout=120)

    stopped, done = job_status(storage, too_long), job_status(storage, short)
    assert stopped.state is JobState.FAILED
    assert stopped.last_error.startswith("The first 3 frames took ")
    assert f"about {about(stopped.estimated_cost)}" in stopped.last_error
    assert stopped.estimated_cost > 0.1
    assert 3 <= stopped.frames_done < 2000
    assert done == JobStatus(JobState.DONE, 8, 8)
    held_for_two_containers_the_job_process_stops = outside_chunks(
        2, worker_second(None), STOPPED_SECONDS
    )
    assert held_for_two_containers_the_job_process_stops < done.estimated_cost < 0.1
    assert 0 < done.estimated_seconds < 120
    time.sleep(STOPPED_SECONDS)
    once_its_workers_are_gone = job_status(storage, too_long).frames_done
    time.sleep(FRAMES_OF_A_WORKER_THAT_GOES_ON_SECONDS)
    still = job_status(storage, too_long).frames_done
    assert stopped.frames_done <= once_its_workers_are_gone == still < 2000


@pytest.mark.modal(seconds=480)
def test_job_on_modal_with_no_frame_at_a_quarter_of_its_limit_goes_on_with_one_worker(
    deployed_app: str,
    modal_volume_storage: ModalVolumeStorage,
    spec: JobSpec,
    heavy_scene_file: Path,
) -> None:
    storage = modal_volume_storage
    storage.put_file(scene_key(SNAPSHOT_ID), heavy_scene_file)
    ends_by_itself = replace(
        spec, frame_end=16, chunk_size=8, max_workers=2, max_cost=0.08
    )
    both = set(ends_by_itself.chunks())
    job_id = open_job(storage, ends_by_itself)

    def out() -> set[Chunk]:
        keys = {stored.key for stored in storage.list(called_prefix(job_id))}
        return {chunk for chunk in both if called_key(job_id, chunk) in keys}

    call = job_process_of(deployed_app, storage).spawn(storage, job_id)
    wait_for(lambda: out() == both, 60, "both chunks to be handed out")
    wait_for(lambda: len(out()) == 1, 180, "the job to go on with one worker")

    kept = out()
    assert set(started_chunks(storage, job_id)) == kept
    alone = job_status(storage, job_id)
    assert (alone.state, alone.frames_done) == (JobState.RENDERING, 0)
    call.get(timeout=300)
    status = job_status(storage, job_id)
    assert status.state is JobState.FAILED
    assert status.last_error.startswith("The job reached its cost limit of $0.08")
    assert (status.frames_done, status.estimated_cost) == (0, None)
    assert out() == kept
    assert set(started_chunks(storage, job_id)) == kept


class AtMost:
    """A worker function of which Modal runs so many containers, however many are asked for."""

    def __init__(self, function: modal.Function, containers: int) -> None:
        self.function = function
        self.containers = containers

    def with_options(self, **options: Any) -> modal.Function:
        return self.function.with_options(
            **{**options, "max_containers": self.containers}
        )


@pytest.mark.modal(seconds=420)
def test_job_on_modal_with_fewer_containers_than_workers_renders_on_past_the_start_limit(
    deployed_app: str,
    modal_volume_storage: ModalVolumeStorage,
    spec: JobSpec,
    slow_scene_file: Path,
) -> None:
    storage = modal_volume_storage
    storage.put_file(scene_key(SNAPSHOT_ID), slow_scene_file)
    four_workers = replace(spec, frame_end=80, chunk_size=20, max_workers=4)
    chunks = four_workers.chunks()
    job_id = open_job(storage, four_workers)
    worker = modal.Function.from_name(
        deployed_app, chunk_task_name(spec.blender_version)
    )

    render_on_workers(
        storage,
        job_id,
        None,
        four_workers,
        chunks,
        tasks={spec.blender_version: AtMost(worker, containers=2)},
        started=partial(started_chunks, storage, job_id),
        start_minutes=HALF_A_MINUTE,
        container=partial(container_of, storage, job_id),
        called=partial(mark_called, storage, job_id),
        containers_listed=containers_of_calls,
        second_try_seconds=float("inf"),
    )

    assert job_status(storage, job_id).frames_done == 80
    written = {
        stored.key: stored.modified for stored in storage.list(job_prefix(job_id))
    }
    waited = sorted(
        (
            written[started_key(job_id, chunk)] - written[called_key(job_id, chunk)]
        ).total_seconds()
        for chunk in chunks
    )
    assert waited[1] < 30 < 40 < waited[2]
    assert len({container_of(storage, job_id, chunk) for chunk in chunks}) == 2


@pytest.mark.modal(seconds=420)
def test_job_on_modal_whose_marks_the_job_process_never_finds_is_stopped_at_its_limit_by_modals_list(
    deployed_app: str,
    modal_volume_storage: ModalVolumeStorage,
    spec: JobSpec,
    slow_scene_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two workers of the app render, and the job process is given a reader of marks that finds none.

    That is a job whose workers keep their marks away, seen from the job
    process. The workers are the app's own and do write their marks, so the
    test can say afterwards what the marks would have counted. The calls and
    the list of their starts are Modal's.

    The limit is what is held for two containers and a minute of two workers.
    Counted from Modal's list the job reaches it about a minute after its
    workers started. Counted from marks it never finds, the job process alone
    would need eight minutes for it, and the job renders to its end before.
    """
    storage = modal_volume_storage
    storage.put_file(scene_key(SNAPSHOT_ID), slow_scene_file)
    held = outside_chunks(2, worker_second(None), STOPPED_SECONDS)
    a_minute_of_two_workers = 60 * (2 * worker_second(None) + JOB_SECOND)
    two_workers = replace(
        spec,
        frame_end=140,
        chunk_size=70,
        max_workers=2,
        max_cost=round(held + a_minute_of_two_workers, 4),
    )
    job_id = open_job(storage, two_workers)
    worker = modal.Function.from_name(
        deployed_app, chunk_task_name(spec.blender_version)
    )
    meters: list[CostMeter] = []

    class IsKept(CostMeter):
        def __init__(self, *given: Any, **named: Any) -> None:
            super().__init__(*given, **named)
            meters.append(self)

    monkeypatch.setattr(modal_app, "CostMeter", IsKept)
    began = time.monotonic()

    with pytest.raises(JobFailedError, match="The job reached its cost limit"):
        render_on_workers(
            storage,
            job_id,
            None,
            two_workers,
            two_workers.chunks(),
            tasks={spec.blender_version: worker},
            started=dict,
            called=partial(mark_called, storage, job_id),
            containers_listed=containers_of_calls,
            starts_listed=starts_of_calls,
            second_try_seconds=float("inf"),
        )

    lasted = time.monotonic() - began
    by_their_marks = started_chunks(storage, job_id)
    [meter] = meters
    print(
        f"the job lasted {lasted:.1f} s; counted from Modal's list: "
        f"{meter.worker_seconds:.1f} worker seconds in {meter.containers} "
        f"containers, ${meter.spent:.4f}; the workers' own marks say "
        f"{sorted(round(ago, 1) for ago in by_their_marks.values())} s ago"
    )
    assert set(by_their_marks) == set(two_workers.chunks())
    assert meter.containers == 2
    assert meter.worker_seconds == pytest.approx(sum(by_their_marks.values()), abs=20)
    assert 50 <= meter.worker_seconds / 2 <= 70
    assert job_status(storage, job_id).frames_done < 140


@synchronizer.create_blocking
async def containers_running_in(app_id: str) -> set[str]:
    """The containers of an app that Modal lists as running, of whatever function."""
    client = await _Client.from_env()
    answer = await client._stub.TaskList(
        api_pb2.TaskListRequest(
            environment_name=modal.config.config.get("environment") or "",
            app_id=app_id,
        )
    )
    return {task.task_id for task in answer.tasks}


CONTAINERS_COME_FOR_SECONDS = 15


@pytest.mark.modal(seconds=420)
def test_job_stopped_on_modal_while_its_calls_wait_has_counted_what_modal_records_of_its_containers(
    deployed_app: str,
    modal_volume_storage: ModalVolumeStorage,
    spec: JobSpec,
    slow_scene_file: Path,
) -> None:
    """Eight chunks go out at once, and the job is cancelled the moment they are called.

    Some of its calls have a container by then and the others wait. The count
    the job process keeps on its way out is held against Modal's own record of
    every container of the app that ran from the job's start on: when the
    container started and when it finished.
    """
    storage = modal_volume_storage
    storage.put_file(scene_key(SNAPSHOT_ID), slow_scene_file)
    eight_at_once = replace(
        spec, frame_end=80, chunk_size=10, max_workers=8, max_cost=0.5
    )
    job_id = open_job(storage, eight_at_once)
    app_id = modal.App.lookup(deployed_app).app_id
    counts = modal.Dict.from_name(counts_of(deployed_app), create_if_missing=True)
    there_before = containers_running_in(app_id)
    kept: list[Kept] = []
    seen: set[str] = set()
    over = threading.Event()

    def keeps_each_count() -> None:
        while not over.is_set():
            text = counts.get(job_id)
            if text is not None and (not kept or kept[-1].to_json() != text):
                kept.append(Kept.from_json(text))
            time.sleep(0.05)

    def notes_each_container() -> None:
        while not over.is_set():
            seen.update(containers_running_in(app_id))
            time.sleep(0.2)

    watching = [
        threading.Thread(target=watch, daemon=True)
        for watch in (keeps_each_count, notes_each_container)
    ]
    for watch in watching:
        watch.start()
    run_job = job_process_of(deployed_app, storage)
    job = run_job.spawn(storage, job_id)
    wait_until(lambda: bool(storage.list(called_prefix(job_id))), at_most=120)
    assert cancel_job(storage, job_id) is Cancel.CANCELLED
    wait_until(lambda: has_its_answer(job), at_most=120)
    time.sleep(CONTAINERS_COME_FOR_SECONDS)
    over.set()
    for watch in watching:
        watch.join(timeout=30)
    (its_own,) = containers_of_calls(run_job.object_id, 20)[job.object_id]
    since_the_job = seen - there_before
    wait_until(
        lambda: all(
            kept_of_the_container(container).finished_at > 0
            for container in since_the_job
        ),
        at_most=120,
    )
    lasted = {
        container: record.finished_at - record.started_at
        for container in since_the_job
        for record in [kept_of_the_container(container)]
    }
    of_the_job_process = lasted.pop(its_own)
    by_modals_records = sum(lasted.values())

    on_the_way_out = kept[-1]
    counted = on_the_way_out.meter
    held_and_at_work = (
        counted["containers"] * counted["seconds_outside"] + counted["worker_seconds"]
    )
    print(
        f"the job process counted {on_the_way_out.seconds:.1f} s of its own and "
        f"{held_and_at_work:.1f} worker seconds in {counted['containers']:.0f} "
        f"containers, ${counted['spent']:.4f}; Modal's records: the job process's "
        f"container {of_the_job_process:.1f} s, {len(lasted)} other containers "
        f"{by_modals_records:.1f} s: {sorted(round(s, 1) for s in lasted.values())}"
    )
    assert job_status(storage, job_id).state is JobState.CANCELLED
    assert len(on_the_way_out.calls) == 8
    assert on_the_way_out.calls_a_second == 0
    assert counted["waiting"] == 0
    assert counted["containers"] >= 8
    assert held_and_at_work >= by_modals_records
    as_modal_bills = (
        of_the_job_process * JOB_SECOND
        + by_modals_records * worker_second(None, cores=4.0)
    )
    assert counted["spent"] >= as_modal_bills


class WithoutOptix:
    """A worker function whose workers are not told to render with OptiX."""

    def __init__(self, function: modal.Function) -> None:
        self.function = function

    @property
    def object_id(self) -> str:
        return self.function.object_id

    def spawn(self, *arguments: Any, **more: Any) -> Any:
        return self.function.spawn(*arguments, **{**more, "gpu_backend": None})


class CardsInNameOnly:
    """The worker function of the app, asked for with cards and given none.

    Modal is asked for no GPU: the card is taken out of what the function is
    asked for with. With the card that renders, Modal runs one container, and
    its workers render as workers without a card do. With any other card a
    worker is told to render with OptiX, as the job process tells every worker
    of a job with cards: in a container without a GPU that fails, and after
    Modal's tries so does its call.
    """

    def __init__(self, function: modal.Function, renders: str) -> None:
        self.function = function
        self.renders = renders
        self.asked_with: dict[str, modal.Function] = {}

    def with_options(self, **options: Any) -> Any:
        card = options.pop("gpu")
        if card == self.renders:
            options["max_containers"] = 1
        asked = self.function.with_options(**options)
        self.asked_with[card] = asked
        return WithoutOptix(asked) if card == self.renders else asked


@pytest.mark.modal(seconds=480)
def test_chunk_on_modal_whose_call_fails_with_one_card_is_left_to_the_card_it_is_still_called_with(
    deployed_app: str,
    modal_volume_storage: ModalVolumeStorage,
    spec: JobSpec,
    slow_scene_file: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """No GPU is asked for. The cards are names, and the one container of the first is the test's doing.

    The long chunk has that container. The short one waits for it, goes on to
    the second card, fails there, and is rendered by that container when the
    long chunk has ended.
    """
    storage = modal_volume_storage
    storage.put_file(scene_key(SNAPSHOT_ID), slow_scene_file)
    two_chunks = replace(spec, frame_end=64, chunk_size=60, max_workers=2)
    long, short = two_chunks.chunks()
    job_id = open_job(storage, two_chunks)
    cards = CardsInNameOnly(
        modal.Function.from_name(deployed_app, chunk_task_name(spec.blender_version)),
        renders=GPU,
    )

    results = render_on_workers(
        storage,
        job_id,
        f"{GPU},A10",
        two_chunks,
        [long, short],
        tasks={spec.blender_version: cards},
        started=partial(started_chunks, storage, job_id),
        start_minutes=5,
        container=partial(container_of, storage, job_id),
        named=partial(call_named, storage, job_id),
        called=partial(mark_called, storage, job_id),
        containers_listed=containers_of_calls,
        frame_keys=partial(frame_keys_in, storage, job_id),
        next_card_seconds=30,
    )

    of_the_job = f" berd job {job_id}: "
    told = [
        line.partition(of_the_job)[2]
        for line in capsys.readouterr().out.splitlines()
        if of_the_job in line
    ]
    of_the_short = f"frames {short.start} to {short.end}: "
    is_started = "the call of the chunk is started, "
    with_the_first, with_the_second = (
        line.removeprefix(of_the_short + is_started)
        for line in told
        if line.startswith(of_the_short + is_started)
    )
    failed = [line for line in told if "failed:" in line]
    assert not any(isinstance(result, Exception) for result in results)
    assert job_status(storage, job_id).frames_done == 64
    assert len([line for line in told if is_started in line]) == 3
    assert len(failed) == 1
    assert failed[0].startswith(f"{of_the_short}the call with the GPU A10 failed: ")
    assert "Blender finds no OPTIX device on this" in failed[0]
    assert failed[0].endswith(
        f"The chunk stays called with the GPU {GPU} and is left to it"
    )
    assert not any("is ended" in line for line in told)
    with pytest.raises(RenderError, match="Blender finds no OPTIX device on this"):
        modal.FunctionCall.from_id(with_the_second).get(timeout=PROGRAM_SECONDS)
    held_the_failed_call = containers_of_calls(cards.asked_with["A10"].object_id, 20)[
        with_the_second
    ]
    assert held_the_failed_call
    for container in held_the_failed_call:
        stopped = f"the worker container {container} has no chunk left and is stopped"
        assert told.index(stopped) > told.index(failed[0])
    assert call_named(storage, job_id, short) == with_the_first


class FirstCardComesLate:
    """The worker function of the app, asked for with two cards and given none.

    Modal is asked for no GPU: the card is taken out of what the function is
    asked for with, and no worker is told to render with OptiX, so the workers
    of both cards render as workers without a card do. To Modal the two cards
    are two ways of asking for the one function, each with containers of its
    own.

    The first card may have one container, until `a_second_container_may_come`
    lets it have two: that second container is the card that comes late.

    That one container gets the first chunk called with the card: the second
    call with it is made only once `has_a_worker` says so of the first chunk.
    Modal may bring the container after half a minute and more, and gives it
    any call that waits, not the one made first.
    """

    def __init__(
        self,
        function: modal.Function,
        first: str,
        has_a_worker: Callable[[Chunk], bool] = lambda chunk: True,
    ) -> None:
        self.function = function
        self.first = first
        self.has_a_worker = has_a_worker
        self.asked_with: dict[str, modal.Function] = {}
        self.called_with_the_first: list[Chunk] = []
        self.made_with_the_first: list[Any] = []

    def with_options(self, **options: Any) -> Any:
        card = options.pop("gpu")
        if card == self.first:
            options["max_containers"] = 1
        asked = self.function.with_options(**options)
        self.asked_with[card] = asked
        return TheFirstCard(asked, self) if card == self.first else WithoutOptix(asked)

    def a_second_container_may_come(self) -> None:
        """Lets the first card have two containers: the request the cap of a job makes."""
        container_cap.set_on_modal(self.asked_with[self.first], 2)


def one_long_chunk_three_short_ones_and_four_that_last(
    spec: JobSpec, long: int, lasting: int, short: int = 4
) -> tuple[JobSpec, list[Chunk]]:
    """A job of three workers, and its chunks as the test hands them out.

    One of `long` frames, three of `short` frames, and four of `lasting`
    frames. The chunks are the test's own list and not those of the job's
    `chunk_size`: a worker takes any range of the job's frames.
    """
    frames = [long, *[short] * 3, *[lasting] * 4]
    job = replace(spec, frame_end=sum(frames), chunk_size=short, max_workers=3)
    return job, [
        Chunk(sum(frames[:place]) + 1, sum(frames[: place + 1]))
        for place in range(len(frames))
    ]


class TheFirstCard(WithoutOptix):
    """The first card of `FirstCardComesLate`: it keeps the chunk of each call made with it.

    Its second call waits until the one container of the card has the first chunk.
    """

    def __init__(self, function: modal.Function, cards: FirstCardComesLate) -> None:
        super().__init__(function)
        self.cards = cards

    def spawn(self, *arguments: Any, **more: Any) -> Any:
        _, _, first_frame, last_frame = arguments[:4]
        called = self.cards.called_with_the_first
        if len(called) == 1:
            wait_until(lambda: self.cards.has_a_worker(called[0]), at_most=240)
        called.append(Chunk(first_frame, last_frame))
        self.cards.made_with_the_first.append(super().spawn(*arguments, **more))
        return self.cards.made_with_the_first[-1]


class ComesWhenEveryPlaceIsHeld:
    """Reads the starts the workers wrote, for the job process, and lets the late container come once.

    It may come at a look that finds all of this:

    - A worker on each place of the job with `frames_left` frames or more of
      its chunk still to render: so many chunks have a start and frames
      missing in storage, and none of them fewer than that.
    - Of those chunks, only the first one of the job was ever called with the
      first card: its one container has it.
    - A chunk called with the first card that no worker started on.

    A worker that is late or slow only puts that look off: where one worker
    is far into its chunk when another starts, the look that finds all of it
    is the one after the first has started on its next chunk. Until those
    frames are rendered no place can come free, so the container that comes
    finds every place held, and the only calls that wait for it are for
    chunks ahead.

    `held` is what each of those workers had left at that look.
    """

    def __init__(
        self,
        storage: Storage,
        job: tuple[str, JobSpec],
        cards: FirstCardComesLate,
        frames_left: int,
    ) -> None:
        self.storage = storage
        self.job_id, self.spec = job
        self.cards = cards
        self.frames_left = frames_left
        self.held: dict[Chunk, int] = {}

    def __call__(self) -> dict[Chunk, float]:
        started = started_chunks(self.storage, self.job_id)
        called = self.cards.called_with_the_first
        if not self.held and set(called) - set(started):
            stored = rendered_frames(
                self.job_id, self.spec, frame_keys_in(self.storage, self.job_id)
            )
            left = {chunk: len(set(chunk.frames) - stored) for chunk in started}
            at_work = {chunk: frames for chunk, frames in left.items() if frames}
            if (
                len(at_work) == self.spec.max_workers
                and min(at_work.values()) >= self.frames_left
                and set(at_work) & set(called) == {called[0]}
            ):
                self.held = at_work
                self.cards.a_second_container_may_come()
        return started


class MayHaveTwo(FirstCardComesLate):
    """The cards of the test on Modal without Modal: it keeps each time the first card may have a second container."""

    def __init__(
        self,
        function: Any = None,
        has_a_worker: Callable[[Chunk], bool] = lambda chunk: True,
    ) -> None:
        super().__init__(function or WorkerStandIn(), GPU, has_a_worker)
        self.let_come: list[list[Chunk]] = []

    def a_second_container_may_come(self) -> None:
        self.let_come.append(list(self.called_with_the_first))


LONG, SHORT_ONE, SHORT_OTHER = Chunk(1, 80), Chunk(81, 84), Chunk(85, 88)
AHEAD, LASTS, LASTS_TOO = Chunk(89, 92), Chunk(93, 122), Chunk(123, 152)
LASTS_AHEAD, LASTS_LATER = Chunk(153, 182), Chunk(183, 212)
CALLED_WITH_THE_FIRST = [LONG, SHORT_ONE, SHORT_OTHER, AHEAD, LASTS_AHEAD]
SHORT_ONES_DONE = {SHORT_ONE: 4, SHORT_OTHER: 4}


def looked_at(
    storage: Storage,
    spec: JobSpec,
    called_with_the_first: Sequence[Chunk],
    rendered: Mapping[Chunk, int],
) -> tuple[ComesWhenEveryPlaceIsHeld, MayHaveTwo]:
    """One look of the test on Modal at a job: these chunks have a start and so many frames in storage."""
    three_workers = replace(spec, frame_end=212, chunk_size=4, max_workers=3)
    job_id = open_job(storage, three_workers)
    cards = MayHaveTwo()
    cards.called_with_the_first.extend(called_with_the_first)
    for chunk, frames in rendered.items():
        storage.put(started_key(job_id, chunk), b"ta-of-a-worker")
        for frame in chunk.frames[:frames]:
            storage.put(frame_key(job_id, frame), b"a frame")
    late = ComesWhenEveryPlaceIsHeld(storage, (job_id, three_workers), cards, 12)
    assert set(late()) == set(rendered)
    return late, cards


@pytest.mark.parametrize(
    ("rendered", "held"),
    [
        (
            {LONG: 20, **SHORT_ONES_DONE, LASTS: 2, LASTS_TOO: 0},
            {LONG: 60, LASTS: 28, LASTS_TOO: 30},
        ),
        (
            {LONG: 40, **SHORT_ONES_DONE, LASTS: 18, LASTS_TOO: 0},
            {LONG: 40, LASTS: 12, LASTS_TOO: 30},
        ),
        (
            {LONG: 68, **SHORT_ONES_DONE, LASTS: 30, LASTS_TOO: 18, LASTS_LATER: 0},
            {LONG: 12, LASTS_TOO: 12, LASTS_LATER: 30},
        ),
    ],
    ids=[
        "the workers of the second card in step",
        "one of them 18 frames later than the other",
        "one of them later still, when the other has started on its next chunk",
    ],
)
def test_late_container_of_the_test_on_modal_comes_when_each_of_three_workers_has_frames_left(
    storage: CountsListings,
    spec: JobSpec,
    rendered: dict[Chunk, int],
    held: dict[Chunk, int],
) -> None:
    late, cards = looked_at(storage, spec, CALLED_WITH_THE_FIRST, rendered)

    assert late.held == held
    assert cards.let_come == [CALLED_WITH_THE_FIRST]


@pytest.mark.parametrize(
    ("called", "rendered"),
    [
        (
            CALLED_WITH_THE_FIRST,
            {LONG: 30, SHORT_ONE: 4, SHORT_OTHER: 3, LASTS: 5},
        ),
        (
            CALLED_WITH_THE_FIRST,
            {LONG: 30, **SHORT_ONES_DONE, LASTS: 5},
        ),
        (
            CALLED_WITH_THE_FIRST,
            {LONG: 30, **SHORT_ONES_DONE, LASTS: 19, LASTS_TOO: 0},
        ),
        (
            CALLED_WITH_THE_FIRST,
            {LONG: 69, **SHORT_ONES_DONE, LASTS: 5, LASTS_TOO: 0},
        ),
        (
            [LONG, SHORT_ONE, SHORT_OTHER],
            {LONG: 30, **SHORT_ONES_DONE, LASTS: 5, LASTS_TOO: 0},
        ),
        (
            [LONG, SHORT_ONE, SHORT_OTHER, LASTS, LASTS_AHEAD],
            {LONG: 30, **SHORT_ONES_DONE, LASTS: 5, LASTS_TOO: 0},
        ),
        (
            CALLED_WITH_THE_FIRST,
            {LONG: 80, LASTS_AHEAD: 0, LASTS: 5, LASTS_TOO: 0},
        ),
    ],
    ids=[
        "a short chunk has a frame left",
        "a place is free",
        "a worker of the second card has 11 frames left",
        "the worker of the first card has 11 frames left",
        "no chunk waits for the first card",
        "a worker of the second card has a chunk that is called with the first card too",
        "the long chunk has ended and another container of the first card renders",
    ],
)
def test_late_container_of_the_test_on_modal_does_not_come_while_a_place_could_come_free_or_another_call_waits(
    storage: CountsListings,
    spec: JobSpec,
    called: list[Chunk],
    rendered: dict[Chunk, int],
) -> None:
    late, cards = looked_at(storage, spec, called, rendered)

    assert (late.held, cards.let_come) == ({}, [])


def test_late_container_of_the_test_on_modal_is_let_come_once(
    storage: CountsListings, spec: JobSpec
) -> None:
    rendered = {LONG: 30, **SHORT_ONES_DONE, LASTS: 15, LASTS_TOO: 0}
    late, cards = looked_at(storage, spec, CALLED_WITH_THE_FIRST, rendered)

    cards.called_with_the_first.append(LASTS_LATER)
    late()

    assert late.held == {LONG: 50, LASTS: 15, LASTS_TOO: 30}
    assert len(cards.let_come) == 1


class KeepsItsCalls:
    """A worker function that keeps the frames of each call, and what was known of the first chunk then."""

    def __init__(self, asked: list[bool]) -> None:
        self.asked = asked
        self.calls: list[tuple[int, int, int]] = []

    def with_options(self, **options: Any) -> "KeepsItsCalls":
        return self

    def spawn(
        self, storage: Storage, job_id: str, start: int, end: int, **more: Any
    ) -> None:
        self.calls.append((start, end, len(self.asked)))


def test_second_call_with_the_first_card_of_the_test_on_modal_waits_until_its_container_has_the_first_chunk(
    storage: CountsListings,
) -> None:
    """The container takes the first chunk at the third look: the other calls are made after that, with no wait between them."""
    asked: list[bool] = []

    def has_a_worker(chunk: Chunk) -> bool:
        asked.append(chunk == LONG and len(asked) >= 2)
        return asked[-1]

    function = KeepsItsCalls(asked)
    first_card = MayHaveTwo(function, has_a_worker).with_options(gpu=GPU)

    for chunk in (LONG, SHORT_ONE, SHORT_OTHER):
        first_card.spawn(storage, "job-a", chunk.start, chunk.end)

    assert asked == [False, False, True]
    assert function.calls == [(1, 80, 0), (81, 84, 3), (85, 88, 3)]


def test_chunks_of_the_test_on_modal_are_one_long_three_short_and_four_that_last(
    spec: JobSpec,
) -> None:
    job, chunks = one_long_chunk_three_short_ones_and_four_that_last(spec, 80, 30)

    assert chunks == [
        LONG,
        SHORT_ONE,
        SHORT_OTHER,
        AHEAD,
        LASTS,
        LASTS_TOO,
        LASTS_AHEAD,
        LASTS_LATER,
    ]
    assert (job.frame_end, job.max_workers) == (212, 3)
    assert [frame for chunk in chunks for frame in chunk.frames] == list(job.frames)


@pytest.mark.modal(seconds=900)
def test_container_of_the_first_card_that_comes_late_on_modal_takes_a_chunk_called_ahead_and_a_slower_worker_is_ended(
    deployed_app: str,
    modal_volume_storage: ModalVolumeStorage,
    spec: JobSpec,
    slow_scene_file: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """No GPU is asked for. The cards are names, and how many containers the first may have is the test's doing.

    Three workers. The one container of the first card takes the long chunk
    and is busy with it: the test lets the job make its next call only when
    that container has started on it. The two short chunks go on to the
    second card. When
    their workers there have one frame left, their calls for the first card
    are ended, and a chunk is called ahead of its turn for each. The places
    those workers leave get chunks of 30 frames, with the second card alone.

    The first card may have a second container only when each of the three
    workers has a chunk with 12 frames or more left, and a chunk waits ahead:
    however late or slow a worker of the second card is, no place is free
    when that container comes, and no other call waits for its card. So it
    takes a chunk that waits ahead: a fourth worker, and the worker of the
    second card that started last is ended.

    One worker is ended for that container, and no other, unless Modal ends a
    container of the first card while it renders and brings another: that
    one comes late too. So at most as many workers are ended as containers of
    the first card came after its first, by Modal's list.

    The calls, the list of containers for each call, the starts the workers
    write and the stops are Modal's and the workers' own.
    """
    storage = modal_volume_storage
    storage.put_file(scene_key(SNAPSHOT_ID), slow_scene_file)
    three_workers, chunks = one_long_chunk_three_short_ones_and_four_that_last(
        spec, long=80, lasting=30
    )
    frames = three_workers.frame_end
    job_id = open_job(storage, three_workers)
    round_of_three, both_called_ahead, frames_left = 3, 2, 12
    cards = FirstCardComesLate(
        modal.Function.from_name(deployed_app, chunk_task_name(spec.blender_version)),
        first=GPU,
        has_a_worker=lambda chunk: chunk in started_chunks(storage, job_id),
    )
    late = ComesWhenEveryPlaceIsHeld(
        storage, (job_id, three_workers), cards, frames_left
    )

    results = render_on_workers(
        storage,
        job_id,
        f"{GPU},A10",
        three_workers,
        chunks,
        tasks={spec.blender_version: cards},
        started=late,
        start_minutes=5,
        container=partial(container_of, storage, job_id),
        named=partial(call_named, storage, job_id),
        called=partial(mark_called, storage, job_id),
        forget=partial(forget_marks, storage, job_id),
        containers_listed=containers_of_calls,
        no_container_runs=calls_no_container_runs,
        frame_keys=partial(frame_keys_in, storage, job_id),
    )

    of_the_job = f" berd job {job_id}: "
    told = [
        line.partition(of_the_job)[2]
        for line in capsys.readouterr().out.splitlines()
        if of_the_job in line
    ]
    is_started = ": the call of the chunk is started, "
    ahead = [
        line.partition(":")[0]
        for line in told
        if f"the chunk is called ahead of its turn with the GPU {GPU}" in line
    ]
    joined = [line for line in told if "render, and the job may have 3" in line]
    ended = [line for line in told if "that started last is ended" in line]
    assert not any(isinstance(result, Exception) for result in results)
    assert job_status(storage, job_id).frames_done == frames
    assert len(ahead) >= both_called_ahead
    assert len(late.held) == 3, "No look found a worker on each place with frames left"
    assert min(late.held.values()) >= frames_left
    assert chunks[0] in late.held
    of_the_first_card = containers_of_calls(cards.asked_with[GPU].object_id, 100)
    came_after_the_first = len(set().union(*of_the_first_card.values())) - 1
    assert 1 <= len(joined) == len(ended) <= came_after_the_first
    came_for, _, how_many = joined[0].partition(": ")
    assert came_for in ahead
    held = [f"frames {chunk.start} to {chunk.end}" for chunk in late.held]
    assert came_for not in held
    assert how_many == (
        f"a worker with the GPU {GPU} has started on the chunk, so 4 render, "
        "and the job may have 3"
    )
    lost_its_worker, _, which = ended[0].partition(": ")
    assert which == (
        "the worker with the GPU A10 that started last is ended, and its chunk "
        "waits again"
    )
    assert lost_its_worker in held
    assert told.index(ended[0]) == told.index(joined[0]) + 1
    its_calls = [
        (at, line.partition(is_started)[2])
        for at, line in enumerate(told)
        if line.startswith(lost_its_worker + is_started)
    ]
    before = [call for at, call in its_calls if at < told.index(ended[0])]
    after = [call for at, call in its_calls if at > told.index(ended[0])]
    assert len(before) == 1 and after
    held_the_ended_call = containers_of_calls(cards.asked_with["A10"].object_id, 100)[
        before[0]
    ]
    assert held_the_ended_call
    for container in held_the_ended_call:
        stopped = f"the worker container {container} has no chunk left and is stopped"
        assert told.index(stopped) > told.index(ended[0])
    assert len(cards.called_with_the_first) >= round_of_three + both_called_ahead
    assert cards.asked_with[GPU].autoscaler.settings().max_containers == 2


class StopsTheLateContainer(ComesWhenEveryPlaceIsHeld):
    """Lets the late container come as `ComesWhenEveryPlaceIsHeld` does, and ends it while it renders.

    It is stopped at a look after the one that first found its start on a
    chunk called with the first card: the job process read that start a look
    before, and has ended a slower worker for it by then. `container_of` says
    which container has a call, once that is known. Modal answers the stop
    as it answers a preemption: it runs the call again by itself.

    `stopped` is the chunk that container had, its call, and the container.
    """

    def __init__(
        self,
        *look: Any,
        container_of: Callable[[str], str | None],
        stop: Callable[[str], object],
    ) -> None:
        super().__init__(*look)
        self.container_of = container_of
        self.stop = stop
        self.seen_on: list[Chunk] = []
        self.stopped: list[tuple[Chunk, str, str]] = []

    def __call__(self) -> dict[Chunk, float]:
        started = super().__call__()
        called = self.cards.called_with_the_first
        if self.held and not self.stopped:
            if self.seen_on:
                [chunk] = self.seen_on
                call = self.cards.made_with_the_first[called.index(chunk)].object_id
                container = self.container_of(call)
                if container:
                    self.stop(container)
                    self.stopped.append((chunk, call, container))
            else:
                since = called[len(self.held) :]
                self.seen_on = [chunk for chunk in since if chunk in started][:1]
        return started


def container_modal_lists(
    function: Callable[[], modal.Function],
) -> Callable[[str], str | None]:
    """Says which container Modal lists for a call of a function, or None while it lists none."""

    def of_the_call(call: str) -> str | None:
        listed = containers_of_calls(function().object_id, 100).get(call, ())
        return next(iter(listed), None)

    return of_the_call


def test_late_container_of_the_test_on_modal_is_stopped_a_look_after_its_start_was_found(
    storage: CountsListings, spec: JobSpec
) -> None:
    rendered = {LONG: 30, **SHORT_ONES_DONE, LASTS: 2, LASTS_TOO: 0}
    stopped: list[str] = []
    three_workers = replace(spec, frame_end=212, chunk_size=4, max_workers=3)
    job_id = open_job(storage, three_workers)
    cards = MayHaveTwo()
    cards.called_with_the_first.extend(CALLED_WITH_THE_FIRST)
    cards.made_with_the_first.extend(
        SimpleNamespace(object_id=f"fc-{place}")
        for place in range(len(CALLED_WITH_THE_FIRST))
    )
    for chunk, frames in rendered.items():
        storage.put(started_key(job_id, chunk), b"a start")
        for frame in chunk.frames[:frames]:
            storage.put(frame_key(job_id, frame), b"a frame")
    listed: dict[str, str] = {}
    late = StopsTheLateContainer(
        storage,
        (job_id, three_workers),
        cards,
        12,
        container_of=listed.get,
        stop=stopped.append,
    )

    late()
    late()
    before_it_started = (list(cards.let_come), list(stopped))
    storage.put(started_key(job_id, LASTS_AHEAD), b"a start")
    late()
    late()
    while_modal_lists_no_container = list(stopped)
    listed["fc-4"] = "ta-that-came-late"
    late()
    late()

    assert before_it_started == ([CALLED_WITH_THE_FIRST], [])
    assert while_modal_lists_no_container == []
    assert stopped == ["ta-that-came-late"]
    assert late.stopped == [(LASTS_AHEAD, "fc-4", "ta-that-came-late")]


@pytest.mark.modal(seconds=900)
def test_no_worker_is_ended_on_modal_for_the_container_that_comes_in_the_place_of_one_that_was_ended_while_it_rendered(
    deployed_app: str,
    modal_volume_storage: ModalVolumeStorage,
    spec: JobSpec,
    slow_scene_file: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The job of the test above, and the late container is stopped seconds into its chunk called ahead.

    A container of the first card comes late, takes a chunk called ahead, and
    the job ends the worker of the second card that started last. Then that
    container is stopped while it renders, as when Modal preempts one. Modal
    brings another container of the first card, which takes the next chunk
    called ahead, and runs the call of the one that is gone again later, by
    itself.

    The start of the one that is gone stays, so by the starts four workers
    render. Modal says no container runs its call, so the job process counts
    three and ends nobody: one worker ended, where two containers of the
    first card came after its first.

    No GPU is asked for. The stop, the calls, the list of the calls with
    their statuses and the records of the containers are Modal's own.
    """
    storage = modal_volume_storage
    storage.put_file(scene_key(SNAPSHOT_ID), slow_scene_file)
    three_workers, chunks = one_long_chunk_three_short_ones_and_four_that_last(
        spec, long=80, lasting=30
    )
    frames = three_workers.frame_end
    job_id = open_job(storage, three_workers)
    cards = FirstCardComesLate(
        modal.Function.from_name(deployed_app, chunk_task_name(spec.blender_version)),
        first=GPU,
        has_a_worker=lambda chunk: chunk in started_chunks(storage, job_id),
    )
    late = StopsTheLateContainer(
        storage,
        (job_id, three_workers),
        cards,
        12,
        container_of=container_modal_lists(lambda: cards.asked_with[GPU]),
        stop=stop_container,
    )

    results = render_on_workers(
        storage,
        job_id,
        f"{GPU},A10",
        three_workers,
        chunks,
        tasks={spec.blender_version: cards},
        started=late,
        start_minutes=5,
        container=partial(container_of, storage, job_id),
        named=partial(call_named, storage, job_id),
        called=partial(mark_called, storage, job_id),
        forget=partial(forget_marks, storage, job_id),
        containers_listed=containers_of_calls,
        no_container_runs=calls_no_container_runs,
        frame_keys=partial(frame_keys_in, storage, job_id),
    )

    of_the_job = f" berd job {job_id}: "
    told = [
        line.partition(of_the_job)[2]
        for line in capsys.readouterr().out.splitlines()
        if of_the_job in line
    ]
    joined = [line for line in told if "render, and the job may have 3" in line]
    ended = [line for line in told if "that started last is ended" in line]
    not_counted = [line for line in told if "no container runs the call" in line]
    not_asked = [line for line in told if "could not ask Modal" in line]
    assert not any(isinstance(result, Exception) for result in results)
    assert job_status(storage, job_id).frames_done == frames
    assert len(late.held) == 3, "No look found a worker on each place with frames left"
    [(its_chunk, its_call, its_container)] = late.stopped
    of_the_one_stopped = f"frames {its_chunk.start} to {its_chunk.end}"
    assert joined == [
        f"{of_the_one_stopped}: a worker with the GPU {GPU} has started on the chunk, "
        "so 4 render, and the job may have 3"
    ]
    assert len(ended) == 1
    assert told.index(ended[0]) == told.index(joined[0]) + 1
    assert not_counted == [
        f"{of_the_one_stopped}: Modal says no container runs the call of the chunk "
        "now, so the chunk is not counted among the workers the job has, and no "
        "worker is ended for it"
    ]
    assert told.index(not_counted[0]) > told.index(ended[0])
    assert not_asked == []
    ran_it_in_the_end = containers_of_calls(cards.asked_with[GPU].object_id, 100)[
        its_call
    ]
    assert ran_it_in_the_end and its_container not in ran_it_in_the_end
    stopped_by_the_test = kept_of_the_container(its_container)
    assert stopped_by_the_test.finished_at > 0
    assert stopped_by_the_test.result.status == (
        api_pb2.GenericResult.GENERIC_STATUS_TERMINATED
    )


@pytest.mark.modal
def test_cores_modal_measures_for_the_workers_of_one_job_are_not_those_of_another_job_on_its_volume(
    deployed_app: str,
    modal_volume_storage: ModalVolumeStorage,
    spec: JobSpec,
    scene_file: Path,
) -> None:
    """Two jobs on one Volume, asked for with the same regions, memory and number of workers."""
    storage = modal_volume_storage
    storage.put_file(scene_key(SNAPSHOT_ID), scene_file)
    began = time.time()
    function = modal.Function.from_name(
        deployed_app, chunk_task_name(spec.blender_version)
    )
    jobs = [open_job(storage, spec), open_job(storage, spec)]
    renders, waits = (
        worker_of_a_job(
            function,
            storage,
            None,
            job_id,
            spec.snapshot_id,
            2,
            regions_of_workers(None),
        )
        for job_id in jobs
    )
    waits.hydrate()

    renders.remote(storage, jobs[0], 1, 2, volume_to_hand_on(storage))
    measured = an_answer_with_cores_used(renders.object_id, began, at_most=120)
    print("the cores of the job that rendered:", measured)

    assert renders.object_id != waits.object_id
    assert renders.object_id != function.object_id
    assert every_minute_of(waits.object_id, began) == Cores()
    assert every_minute_of(function.object_id, began) == Cores()


@pytest.mark.modal(seconds=600)
def test_job_process_on_modal_counts_the_settled_minutes_of_its_workers_at_the_cores_modal_measured(
    deployed_app: str,
    modal_volume_storage: ModalVolumeStorage,
    spec: JobSpec,
    slow_scene_file: Path,
) -> None:
    """The slow scene renders on one thread, so a worker that asks for 4 cores uses about one.

    Two workers render for three to six minutes: the minutes that ended a minute
    or more before the last answer count at what Modal measured, the rest at 20 cores.
    """
    storage = modal_volume_storage
    storage.put_file(scene_key(SNAPSHOT_ID), slow_scene_file)
    two_workers = replace(
        spec, frame_end=140, chunk_size=70, max_workers=2, max_cost=0.5
    )
    job_id = open_job(storage, two_workers)
    counts = modal.Dict.from_name(counts_of(deployed_app), create_if_missing=True)

    job = job_process_of(deployed_app).spawn(storage, job_id)
    kept: list[Kept] = []
    while not has_its_answer(job):
        text = counts.get(job_id)
        if text is not None:
            kept.append(Kept.from_json(text))
        time.sleep(2)
    job.get(timeout=30)

    assert job_status(storage, job_id).frames_done == 140
    at_four_cores = worker_second(None, cores=4.0) / worker_second(None)
    at_seven_cores = worker_second(None, cores=7.0) / worker_second(None)
    measured = kept[-1].meter
    print("the count as it was kept last:", measured)
    print(
        "what was taken off, as it was kept:",
        [(round(count.seconds), round(count.meter["taken_off"], 4)) for count in kept],
    )
    assert at_four_cores <= measured["share"] <= at_seven_cores
    at_the_measure = measured["taken_off"] / (1 - measured["share"])
    two_workers_for_a_second = 2 * worker_second(None)
    assert at_the_measure > 45 * two_workers_for_a_second
    assert measured["for_workers"] - at_the_measure > 55 * two_workers_for_a_second
    in_the_first_minute = [count for count in kept if count.seconds < 60]
    assert in_the_first_minute
    assert {count.meter["taken_off"] for count in in_the_first_minute} == {0.0}


@pytest.mark.modal
def test_job_whose_cut_off_worker_on_modal_cannot_start_fails_at_the_start_limit(
    modal_app_name: str, modal_volume_storage: ModalVolumeStorage, spec: JobSpec
) -> None:
    storage = modal_volume_storage
    one_chunk = replace(spec, chunk_size=4)
    job_id = open_job(storage, one_chunk)
    broken = modal.App(modal_app_name, include_source=False)
    without_the_package = modal.Image.debian_slim(python_version=PYTHON_VERSION)
    broken.function(
        name=NEVER_STARTS,
        image=without_the_package,
        cpu=0.25,
        timeout=CANNOT_START_SECONDS,
        restrict_modal_access=True,
    )(modal_app.render_chunk_task)
    with no_checkout_for_git():
        broken.deploy(name=modal_app_name)
    never_starts = modal.Function.from_name(modal_app_name, NEVER_STARTS)
    began = time.monotonic()

    with pytest.raises(JobFailedError) as failed:
        render_on_workers(
            storage,
            job_id,
            None,
            one_chunk,
            one_chunk.chunks(),
            tasks={one_chunk.blender_version: never_starts},
            started=partial(started_chunks, storage, job_id),
            start_minutes=HALF_A_MINUTE,
            called=partial(mark_called, storage, job_id),
        )

    assert str(failed.value).startswith(
        "The worker for frames 1 to 4 never started: no worker took the chunk "
        "within 0.5 minutes of its call, so the job was stopped."
    )
    assert 30 <= time.monotonic() - began < 60
    assert started_chunks(storage, job_id) == {}
    waiting = job_status(storage, job_id).waiting_for_a_worker
    assert waiting.chunks == 1
    assert 20 <= waiting.seconds < 90


@pytest.mark.modal
def test_worker_on_modal_reaches_the_folder_of_its_job_and_nothing_else_of_the_workspace(
    deployed_app: str, modal_volume_storage: ModalVolumeStorage, spec: JobSpec
) -> None:
    storage = modal_volume_storage
    storage.put("jobs/a/job.json", b"{}")
    storage.create("jobs/a/claim", b"cancel")
    storage.put("jobs/b/job.json", b"of another job")
    storage.put("snapshots/s/scene.blend", b"a scene")
    other = ModalVolumeStorage(f"{storage.volume}-other")
    made = f"{storage.volume}-made"

    class TriesToReach:
        """Stands where the storage of a job stands, so that `get` runs in the worker."""

        def __init__(self, handed: modal.Volume) -> None:
            self.handed = handed

        def put(self, key: str, data: bytes) -> None:
            pass

        def get(self, key: str) -> bytes:
            (folder,) = Path("/mnt").glob("modal-volume-*")
            (folder / "jobs/a/written-by-the-worker").write_bytes(b"from the worker")
            attempts = {
                "its folder": lambda: sorted(
                    file.relative_to(folder).as_posix()
                    for file in (folder / "jobs/a").rglob("*")
                    if file.is_file()
                ),
                "another job of its Volume": lambda: (
                    (folder / "jobs/b/job.json").read_bytes().decode()
                ),
                "a snapshot of its Volume": lambda: (
                    (folder / "snapshots/s/scene.blend").read_bytes().decode()
                ),
                "a file beside its folder": lambda: (
                    (folder / "beside-its-folder").write_bytes(b"from the worker")
                    and None
                ),
                "beside its folder": lambda: sorted(
                    path.relative_to(folder).as_posix()
                    for path in [*folder.iterdir(), *(folder / "jobs").iterdir()]
                ),
                "commit": lambda: self.handed.commit(),
                "reload": lambda: self.handed.reload(),
                "its Volume by name": lambda: list(
                    modal.Volume.from_name(storage.volume).listdir("/")
                ),
                "its Volume through the SDK": lambda: list(self.handed.listdir("/")),
                "the Dict of its Volume": lambda: modal.Dict.from_name(
                    storage.volume
                ).get("jobs/a/claim"),
                "another Volume": lambda: list(
                    modal.Volume.from_name(other.volume).listdir("/")
                ),
                "a new Dict": lambda: modal.Dict.from_name(
                    made, create_if_missing=True
                ).put("made", b"by the worker"),
                "the count of its job": lambda: modal.Dict.from_name(
                    counts_of(deployed_app)
                ).get("a"),
                "a count for its job": lambda: modal.Dict.from_name(
                    counts_of(deployed_app), create_if_missing=True
                ).put("a", "from the worker"),
                "a new Volume": lambda: list(
                    modal.Volume.from_name(made, create_if_missing=True).listdir("/")
                ),
                "the job process of its app": lambda: (
                    modal.Function.from_name(deployed_app, JOB_PROCESS).hydrate()
                    and None
                ),
                "a name on the network": lambda: (
                    urlopen("https://example.com", timeout=30).status
                ),
                "an address on the network": lambda: socket.create_connection(
                    ("1.1.1.1", 443), timeout=10
                ).close(),
            }
            reached = {}
            for what, attempt in attempts.items():
                try:
                    reached[what] = attempt()
                except Exception as error:
                    reached[what] = f"{type(error).__name__}: {error}"
            raise JobError(json.dumps(reached))

    worker = with_the_folder_of_its_job(
        modal.Function.from_name(deployed_app, chunk_task_name(spec.blender_version)),
        storage,
        None,
        "a",
    )
    not_there = (
        "FileNotFoundError: [Errno 2] No such file or directory: "
        f"'/mnt/modal-volume-{storage.volume}/{{}}'"
    )
    counts = modal.Dict.from_name(counts_of(deployed_app), create_if_missing=True)
    counts["a"] = "kept by the job process"
    try:
        other.put("jobs/b/job.json", b"of another Volume")
        with pytest.raises(JobError) as told:
            worker.remote(TriesToReach(volume_to_hand_on(storage)), "a", 1, 2)

        refused = "AuthError: Received :status = '401'"
        assert json.loads(str(told.value)) == {
            "its folder": [
                "jobs/a/claim",
                "jobs/a/job.json",
                "jobs/a/written-by-the-worker",
            ],
            "another job of its Volume": not_there.format("jobs/b/job.json"),
            "a snapshot of its Volume": not_there.format("snapshots/s/scene.blend"),
            "a file beside its folder": None,
            "beside its folder": ["beside-its-folder", "jobs", "jobs/a"],
            "commit": None,
            "reload": None,
            "its Volume by name": refused,
            "its Volume through the SDK": refused,
            "the Dict of its Volume": refused,
            "another Volume": refused,
            "a new Dict": refused,
            "the count of its job": refused,
            "a count for its job": refused,
            "a new Volume": refused,
            "the job process of its app": refused,
            "a name on the network": (
                "URLError: <urlopen error [Errno -3] "
                "Temporary failure in name resolution>"
            ),
            "an address on the network": "OSError: [Errno 101] Network is unreachable",
        }
        assert storage.get("jobs/a/written-by-the-worker") == b"from the worker"
        assert [stored.key for stored in storage.list()] == [
            "jobs/a/claim",
            "jobs/a/job.json",
            "jobs/a/written-by-the-worker",
            "jobs/b/job.json",
            "snapshots/s/scene.blend",
        ]
        assert storage.get("jobs/b/job.json") == b"of another job"
        assert dict(counts.items()) == {"a": "kept by the job process"}
    finally:
        for name in (other.volume, made):
            modal.Volume.objects.delete(name, allow_missing=True)
            modal.Dict.objects.delete(name, allow_missing=True)


@pytest.mark.modal
def test_job_process_on_modal_writes_and_removes_nothing_through_the_links_in_the_folder_of_its_job(
    deployed_app: str,
    modal_volume_storage: ModalVolumeStorage,
    leave_links: Callable[[str, ModalVolumeStorage, str, dict[str, str]], None],
    links_in: Callable[[ModalVolumeStorage, str], list[str]],
) -> None:
    """Job `a` has links where its marks, its staged video, its video and its frames go.

    They lead into job `b` and into a snapshot. What the job process does to
    the folder of a job, it does here to the folder of `a`, in its own
    container and through the storage of its mount.
    """
    storage = modal_volume_storage
    volume = storage.volume
    beside_the_job = {
        "jobs/b/job.json": b"the job file of b",
        called_key("b", Chunk(1, 4)): b"",
        started_key("b", Chunk(1, 4)): b"a container of job b",
        frame_key("b", 1): b"a frame of job b",
        video_key("b"): b"the video of job b",
        "snapshots/s/scene.blend": b"a scene",
    }
    of_the_job = {"jobs/a/job.json": b"{}", "jobs/a/staged.mp4": b"the video of job a"}
    for key, data in {**beside_the_job, **of_the_job}.items():
        storage.put(key, data)
    links = {
        "called": "../b/called",
        "started": f"/mnt/modal-volume-{volume}/jobs/b/started",
        "incoming": "../../snapshots/s",
        "video": "../b/video",
        "frames": "../b/frames",
        "estimate.json": "../b/job.json",
        "error.txt": "../../snapshots/s/scene.blend",
        "closed": "../b/job.json",
    }
    leave_links(deployed_app, storage, "a", links)
    assert links_in(storage, "jobs/a") == sorted(f"jobs/a/{name}" for name in links)

    class WritesAsTheJobProcess:
        """Stands where the storage of a job stands, so that its first `get` runs in the job process."""

        def __init__(self) -> None:
            self.asked = False

        def get(self, key: str) -> bytes:
            if not self.asked:
                self.asked = True
                self.write_as_the_job_process()
            raise ObjectNotFoundError(f"No object at {key!r}")

        def write_as_the_job_process(self) -> None:
            here = on_its_mount(ModalVolumeStorage(volume))
            video = Path("/tmp/render.mp4")
            video.write_bytes(b"the video of job a")
            staged = "jobs/a/staged.mp4"
            attempts = {
                "its storage": lambda: (
                    f"{type(here).__name__} on {type(here.files).__name__}"
                ),
                "marks its calls": lambda: mark_called(here, "a", [Chunk(5, 8)]),
                "forgets its marks": lambda: forget_marks(here, "a", [Chunk(1, 4)]),
                "stages its video": lambda: here.put_file(
                    new_staged_video_key("a"), video
                ),
                "moves its video": lambda: here.rename(staged, video_key("a")),
                "reads a frame": lambda: here.get(frame_key("a", 1)).decode(),
                "reads its estimate": lambda: here.get(estimate_key("a")).decode(),
                "lists its folder": lambda: [
                    stored.key for stored in here.list(job_prefix("a"))
                ],
                "lists its frames": lambda: [
                    stored.key for stored in here.list(frames_prefix("a"))
                ],
                "ends the job": lambda: job_process.run_job(here, "a", lambda: staged),
            }
            told = {}
            for what, attempt in attempts.items():
                try:
                    told[what] = attempt()
                except Exception as error:
                    told[what] = f"{type(error).__name__}: {error}"
            here.put("jobs/a/told.json", json.dumps(told).encode())

        def put(self, key: str, data: bytes) -> None:
            pass

        def create(self, key: str, data: bytes) -> None:
            pass

        def list(self, prefix: str = "") -> list[StoredObject]:
            return []

    job_process_of(deployed_app, storage).remote(WritesAsTheJobProcess(), "a")

    refused = "LinkInTheWayError: 'jobs/a/{}' is a link, and this storage follows none"
    assert json.loads(storage.get("jobs/a/told.json")) == {
        "its storage": "MountWithoutLinks on FolderWithoutLinks",
        "marks its calls": refused.format("called"),
        "forgets its marks": refused.format("started"),
        "stages its video": refused.format("incoming"),
        "moves its video": refused.format("video"),
        "reads a frame": "ObjectNotFoundError: No object at 'jobs/a/frames/frame_0001.png'",
        "reads its estimate": "ObjectNotFoundError: No object at 'jobs/a/estimate.json'",
        "lists its folder": sorted(of_the_job),
        "lists its frames": [],
        "ends the job": None,
    }
    assert {
        stored.key: storage.get(stored.key)
        for prefix in ("jobs/b/", "snapshots/")
        for stored in storage.list(prefix)
    } == beside_the_job
    assert storage.get("jobs/a/error.txt").decode() == LINK_FOUND
    assert storage.get(closed_key("a")) == b""
    assert storage.get("jobs/a/claim") == RESULT
    assert links_in(storage, "jobs/a") == sorted(
        f"jobs/a/{name}" for name in links if name not in ("error.txt", "closed")
    )


@pytest.mark.modal
def test_job_on_modal_with_a_link_where_its_marks_go_ends_with_one_sentence_and_touches_no_other_job(
    deployed_app: str,
    modal_volume_storage: ModalVolumeStorage,
    spec: JobSpec,
    scene_file: Path,
    leave_links: Callable[[str, ModalVolumeStorage, str, dict[str, str]], None],
    links_in: Callable[[ModalVolumeStorage, str], list[str]],
) -> None:
    storage = modal_volume_storage
    storage.put_file(scene_key(SNAPSHOT_ID), scene_file)
    job_id, other = open_job(storage, spec), open_job(storage, spec)
    storage.put(called_key(other, Chunk(1, 2)), b"")
    of_the_other = {
        stored.key: storage.get(stored.key)
        for stored in storage.list(job_prefix(other))
    }
    leave_links(deployed_app, storage, job_id, {"called": f"../{other}/called"})

    job_process_of(deployed_app, storage).remote(storage, job_id)

    status = job_status(storage, job_id)
    assert (status.state, status.frames_done) == (JobState.FAILED, 0)
    assert status.last_error == LINK_FOUND
    assert storage.get(closed_key(job_id)) == b""
    assert links_in(storage, f"jobs/{job_id}") == [f"jobs/{job_id}/called"]
    assert {
        stored.key: storage.get(stored.key)
        for stored in storage.list(job_prefix(other))
    } == of_the_other


CANCEL_IS_SEEN_SECONDS = 120
A_FRAME_COMES_SECONDS = 240
FRAMES_STAND_STILL_SECONDS = 10


@pytest.mark.modal
def test_cancel_of_a_job_on_modal_is_decided_by_its_claim_whatever_else_is_in_its_folder(
    deployed_app: str,
    modal_volume_storage: ModalVolumeStorage,
    spec: JobSpec,
    slow_scene_file: Path,
    slow_scene_frames: int,
    leave_links: Callable[[str, ModalVolumeStorage, str, dict[str, str]], None],
    links_in: Callable[[ModalVolumeStorage, str], list[str]],
) -> None:
    """Four jobs render, each with something else in its folder, and each is cancelled.

    Nobody stops their calls on Modal: each job process finds the claim of
    the cancel at its next look, ends its worker and ends itself.
    """
    storage = modal_volume_storage
    storage.put_file(scene_key(SNAPSHOT_ID), slow_scene_file)
    one_long_chunk = replace(
        spec, frame_end=slow_scene_frames, chunk_size=slow_scene_frames
    )
    with_a_folder, not_open, with_a_video, with_a_link = (
        open_job(storage, one_long_chunk) for _ in range(4)
    )
    jobs = (with_a_folder, not_open, with_a_video, with_a_link)
    leave_links(deployed_app, storage, with_a_link, {"claim": "nowhere"})
    assert links_in(storage, f"jobs/{with_a_link}") == [claim_key(with_a_link)]
    job_process = job_process_of(deployed_app, storage)
    calls = [job_process.spawn(storage, job_id) for job_id in jobs]
    for job_id in jobs:
        wait_for(
            lambda job_id=job_id: job_status(storage, job_id).frames_done > 0,
            A_FRAME_COMES_SECONDS,
            f"a frame of the job {job_id}",
        )
    storage.put(f"{claim_key(with_a_folder)}/in-the-way", b"")
    storage.delete(open_key(not_open))
    storage.put(video_key(with_a_video), b"no video")

    told = [cancel_job(storage, job_id) for job_id in jobs]

    assert told == [Cancel.CANCELLED] * 4
    for job_id in jobs:
        assert is_cancelled(storage, job_id)
    for call in calls:
        call.get(timeout=CANCEL_IS_SEEN_SECONDS)
    rendered = [job_status(storage, job_id).frames_done for job_id in jobs]
    time.sleep(FRAMES_STAND_STILL_SECONDS)
    for job_id, frames in zip(jobs, rendered, strict=True):
        status = job_status(storage, job_id)
        assert (status.state, status.frames_done) == (JobState.CANCELLED, frames)
        assert 0 < frames < slow_scene_frames
        assert storage.get(closed_key(job_id)) == b""
    keys = {stored.key for stored in storage.list("jobs/")}
    assert claim_key(with_a_folder) not in keys
    assert claim_key(with_a_link) not in keys
    assert {claim_key(not_open), claim_key(with_a_video)} <= keys
    assert links_in(storage, f"jobs/{with_a_link}") == [claim_key(with_a_link)]


@pytest.mark.modal
def test_worker_on_modal_reads_the_kernels_berd_compiled_and_can_write_none_of_them(
    deployed_app: str, modal_volume_storage: ModalVolumeStorage, spec: JobSpec
) -> None:
    storage = modal_volume_storage
    storage.put("jobs/a/job.json", b"{}")
    of_this_test = f"OPTIX/{storage.volume}"
    kept = f"{of_this_test}/A10/620.70.06.tar"
    sets = kernel_sets_volume()
    with sets.batch_upload(force=True) as upload:
        upload.put_file(io.BytesIO(b"compiled by berd"), f"/{kept}")

    class TriesToWrite:
        """Stands where the storage of a job stands, so that `get` runs in the worker."""

        def put(self, key: str, data: bytes) -> None:
            pass

        def get(self, key: str) -> bytes:
            folder = Path(SETS_FOLDER)
            attempts = {
                "the set": lambda: (folder / kept).read_bytes().decode(),
                "over the set": lambda: (
                    (folder / kept).write_bytes(b"from the worker") and None
                ),
                "a set of another card": lambda: (
                    (folder / of_this_test / "L40S.tar").write_bytes(b"from the worker")
                    and None
                ),
                "a folder": lambda: (folder / of_this_test / "made").mkdir(),
                "the set removed": lambda: (folder / kept).unlink(),
                "the set renamed": lambda: (
                    (folder / kept).rename(folder / of_this_test / "moved.tar") and None
                ),
            }
            reached = {}
            for what, attempt in attempts.items():
                try:
                    reached[what] = attempt()
                except OSError as error:
                    reached[what] = f"{type(error).__name__}: {error.strerror}"
            raise JobError(json.dumps(reached))

    worker = modal.Function.from_name(
        deployed_app, chunk_task_name(spec.blender_version)
    ).with_options(
        volumes={
            **folder_to_mount(storage, "jobs/a"),
            **the_kernels_berd_compiled(),
        }
    )
    try:
        with pytest.raises(JobError) as told:
            worker.remote(TriesToWrite(), "a", 1, 2)

        refused = "OSError: Read-only file system"
        assert json.loads(str(told.value)) == {
            "the set": "compiled by berd",
            "over the set": refused,
            "a set of another card": refused,
            "a folder": refused,
            "the set removed": refused,
            "the set renamed": refused,
        }
        assert [
            listed.path for listed in sets.listdir(of_this_test, recursive=True)
        ] == [f"{of_this_test}/A10", kept]
        assert b"".join(sets.read_file(kept)) == b"compiled by berd"
    finally:
        sets.remove_file(of_this_test, recursive=True)
