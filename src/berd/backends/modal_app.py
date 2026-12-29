import hashlib
import json
import os
import re
import shlex
import subprocess
import threading
import time
from collections import Counter
from collections.abc import (
    Callable,
    Collection,
    Iterable,
    Iterator,
    Mapping,
    MutableMapping,
    Sequence,
)
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import timedelta
from functools import partial
from importlib.metadata import version
from operator import attrgetter
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import modal
from modal.exception import InputCancellation, InvalidError, RemoteError

from berd.backends import job_process
from berd.backends.chunk_calls import (
    Answer,
    ChunkCall,
    Together,
    one_after_another,
    results_of,
    started_in_turn,
    stop,
)
from berd.backends.chunk_start import (
    DEFAULT_START_MINUTES,
    Started,
    StartWatch,
    call_named,
    container_of,
    forget_marks,
    mark_called,
    mark_started,
    started_chunks,
)
from berd.backends.container_cap import CapOfAJob
from berd.backends.container_cap import set_on_modal as cap_on_modal
from berd.backends.cost_limit import (
    LEFT_ALONE_SECONDS,
    STOPPED_SECONDS,
    CostMeter,
    count_lost,
    dollars,
    of_its_own_container,
)
from berd.backends.frame_prefetch import frames_fetched_as_they_come
from berd.backends.job_count import (
    KEEP_SECONDS,
    CountOfAJob,
    Kept,
    KeptCost,
    cost_key,
    made_at,
)
from berd.backends.job_estimate import (
    SECONDS_WITH_ALL_WORKERS,
    SHARE_WITH_ALL_WORKERS,
    Renders,
    above_the_limit,
    above_the_limit_by_card,
    as_told_from_a_first_frame,
    cost_by_card,
    estimate_from,
    first_frame_times,
    first_frame_to_keep,
    first_frames_of_chunks,
    frame_times_of_chunks,
    frame_times_to_keep,
    frames_to_tell,
    has_a_frame,
    longest_write,
    seconds_until_the_end,
    share_with_all_workers,
    start_of_a_later_chunk,
    tells_when_it_ends,
    the_whole_costs,
    what_a_frame_took_by_card,
    what_the_frames_took,
)
from berd.backends.job_gpus import (
    NEXT_CARD_SECONDS,
    NEXT_CARD_SOONER_SECONDS,
    cards_of,
)
from berd.backends.job_gpus import in_words as gpus_in_words
from berd.backends.job_places import (
    FIRST_WAY,
    ChunksOut,
    GoesOut,
    HasAChunk,
    PlacesOfAJob,
)
from berd.backends.job_process import (
    JobCancelledError,
    JobFailedError,
    chunk_failed,
    claim_key,
    found_a_link,
    is_cancelled,
    new_staged_video_key,
    stitch_failed,
    stitch_staged,
)
from berd.backends.modal_build import JOB_VARIABLE, other_build
from berd.backends.modal_call import (
    WATCH_SECONDS,
    EndWatch,
    call_key,
    has_ended,
)
from berd.backends.modal_containers import (
    GONE_LOOK_SECONDS,
    Beside,
    Containers,
    TakenLate,
    WorkersOfAJob,
    at_once,
    calls_no_container_runs,
    calls_to_list,
    containers_of_calls,
    stop_container,
)
from berd.backends.modal_expiry import (
    expire_storages,
    start_expiry_if_due,
    storages_named,
)
from berd.backends.modal_left_aside import remove_what_workers_left_aside
from berd.backends.modal_links import WsgiApplication, serve_links
from berd.backends.modal_log import of_chunk, region_of_this_container, say
from berd.backends.modal_memory import (
    CHUNK_MEMORY_MIB,
    JOB_MEMORY_MIB,
    Resolution,
    chunk_memory_mib,
    job_memory_mib,
)
from berd.backends.modal_prices import (
    NOT_PREEMPTIBLE_TIMES,
    container_second,
    times_for_regions,
)
from berd.backends.modal_rate_limit import trying_again_when_made_too_fast
from berd.backends.modal_regions import (
    JOB_REGION,
    SECOND_TRY_SECONDS,
    regions_of_workers,
)
from berd.backends.modal_registers import (
    APP_TAG,
    counts_of,
    named_by,
    registers_for,
    registers_of,
)
from berd.backends.modal_schedule import sweep_then_expiry
from berd.backends.modal_starts import (
    ByModal,
    ListedStart,
    StartsByModal,
    calls_to_ask_for,
    starts_of_calls,
)
from berd.backends.modal_sweep import (
    STOPPED_ON_MODAL,
    register_named,
)
from berd.backends.modal_sweep import sweep as sweep_jobs
from berd.backends.second_try import CallOut, ChunkOut, SecondTry
from berd.backends.worker_cores import Cores, MeasuredCores, Minute, cores_of
from berd.backends.worker_leaves import LeavesAfterItsJob
from berd.core.blender_lock import PinnedBlender, pinned_blenders
from berd.core.job import (
    Chunk,
    Estimate,
    JobSpec,
    estimate_key,
    frames_prefix,
    job_prefix,
    rendered_frames,
    spec_key,
)
from berd.core.modal_storage import (
    LINKS_APP,
    LINKS_FUNCTION,
    ModalVolumeStorage,
    MountedVolume,
    folder_to_mount,
    volume_to_hand_on,
    volumes_to_mount,
)
from berd.core.snapshot import SNAPSHOTS_FOLDER, read_manifest, snapshot_prefix
from berd.core.storage import LinkInTheWayError, Storage
from berd.core.storage_setting import on_its_mount, on_its_mount_alone
from berd.worker.kernel_caches import (
    Folders,
    KernelCaches,
    kept_key,
    megabytes,
)
from berd.worker.kernel_sets import (
    SETS,
    SETS_FOLDER,
    CompiledByBerd,
    KernelSet,
    NoKernelsError,
    compiled_sets,
    driver_version,
    folder_of_the_card,
    keep_the_set,
)
from berd.worker.render_chunk import JobEndedError, render_chunk
from berd.worker.render_chunk import has_ended as job_has_ended
from berd.worker.stitch import FetchedFrames

PACKAGE = "berd"
APP_NAME = LINKS_APP
VERSION_TAG = "berd-version"
BLENDERS_TAG = "blender-versions"
SOURCE_TAG = "berd-source"
DEPLOY_STRATEGY = "recreate"
SCHEDULE_LIMIT = re.compile(r"reached limit of (\d+) scheduled functions")
PACKAGE_FOLDER = Path(__file__).resolve().parent.parent
SOURCE_SUFFIXES = (".py", ".toml")
FINGERPRINT_LENGTH = 16
JOB_PROCESS = "run_job"
SWEEP = "sweep"
EXPIRY = "expire"
GIT_FOLDER = "GIT_DIR"
WORKER_PLATFORM = "linux-x86_64"
PYTHON_VERSION = "3.13"
BLENDER_FOLDER = "/opt/blender"
BLENDER = f"{BLENDER_FOLDER}/blender"
FFMPEG = "ffmpeg"
# Where the NVIDIA driver is told to keep the kernels it compiles for OptiX.
KERNEL_CACHE = "/var/cache/berd/kernels"
OPTIX_CACHE = f"{KERNEL_CACHE}/optix"
KERNEL_SETS_VOLUME = "berd-kernel-sets"
COMPILE_SCRIPT = Path(__file__).parent.parent / "blender_scripts" / "compile_kernels.py"
COMPILE_TIMEOUT = timedelta(minutes=10)
BLENDER_LIBRARIES = (
    "libegl1",
    "libgl1",
    "libgl1-mesa-dri",
    "libglx0",
    "libice6",
    "libsm6",
    "libvulkan1",
    "libx11-6",
    "libxext6",
    "libxfixes3",
    "libxi6",
    "libxkbcommon0",
    "libxrender1",
    "libxxf86vm1",
)
DOWNLOAD_TOOLS = ("ca-certificates", "curl", "xz-utils")
# What the worker and the job process import besides the package and the Modal client.
REQUIREMENTS = ("zstandard",)
ATTEMPTS = 3
MAX_WORKERS = 50
GPU_BACKEND = "OPTIX"
CHUNK_CPU_CORES = 4.0
CHUNK_CPU_LIMIT = CHUNK_CPU_CORES + 16
CHUNK_TIMEOUT = timedelta(hours=2)
JOB_CPU_CORES = 1.0
JOB_TIMEOUT = timedelta(hours=24)
IDLE_SECONDS = 2
LINKS_CPU_CORES = 0.25
LINKS_MEMORY_MIB = 512
LINKS_TIMEOUT = timedelta(hours=1)
# A browser that plays a video asks several times. The container stays that long
# after a request, so only the first one waits for a container to start.
LINKS_IDLE_SECONDS = 60
LINKS_AT_ONCE = 4
MAX_LINK_CONTAINERS = 2
SWEEP_CPU_CORES = 0.125
SWEEP_MEMORY_MIB = 256
SWEEP_TIMEOUT = timedelta(minutes=4)
SWEEP_MINUTES = 5
FRAME_TIMES_LOOK_SECONDS = 2.0
FRAMES_LOOK_SECONDS = 2.0
EXPIRY_TIMEOUT = timedelta(hours=6)

RenderChunks = Callable[[JobSpec, Sequence[Chunk]], Sequence[object]]


class FailedOnItsCardsError(Exception):
    """A chunk failed with each card it was called with. Its words name each card and why."""


class ChunkTimedOutError(Exception):
    pass


CHUNK_RECEIVED = "the chunk is received"
WORKER_IN = "the worker is in"
JOB_HAS_ENDED = "the job has ended, so the chunk stops"
FIRST_LOOK = "the first look for the end of the job took"
VOLUME_MOUNTED = "the Volume is mounted"
NO_VOLUME_MOUNTED = "no Volume is mounted, storage goes through requests"
START_WRITTEN = "the start of the chunk is written to storage"
SNAPSHOT_COPIED = "the snapshot is copied into the folder of the job"
KERNELS_NOT_REMOVED = "the kernel caches the workers of the job kept were not removed:"
CARD_NOT_NAMED = (
    "the worker was not told its card, so it fetches and keeps no kernel caches"
)
KERNELS_ARE_COMPILED = "berd compiles the kernels of the"
KERNELS_NOT_ASKED_FOR = "berd was not asked to compile the kernels of the"
SET_IS_THERE = "the kernels are compiled already for"
SET_IS_KEPT = "the kernels are compiled and kept for"
SETS_NOT_LISTED = "the kernels berd compiled were not listed:"
MARK_NOT_LOOKED_FOR = (
    "the mark of a worker whose card had no kernels was not looked for:"
)
ENGINE_WITH_KERNELS = "CYCLES"
ENGINE_NOT_READ = (
    "the render engine of the scene was not read, so the job goes on as for Cycles:"
)
FRAME_SIZE_NOT_READ = (
    "the size of the frames was not read, so the job goes on with the memory of a "
    "small frame:"
)
MEMORY_ASKED_FOR = "for frames of"
CALL_STARTS = "the job process starts the call of the chunk"
CALL_STARTED = "the call of the chunk is started,"
GOES_ON_ALONE = (
    "of the cost limit is spent and no worker has stored a frame, so this chunk "
    "renders on and the other workers are stopped until the job has its estimate"
)
FRAMES_NOT_LOOKED_FOR = "the job process could not look for the first frame:"
MARKS_NOT_REMOVED = "the marks of the chunks that wait again were not removed:"
NOT_ESTIMATED_AT_A_FIRST_FRAME = (
    "the job process could not make an estimate from a first frame:"
)
NOT_KEPT_AT_THE_LIMIT = (
    "the estimate made when the job reached its cost limit could not be kept:"
)
SECONDS_NOT_MADE_AGAIN = (
    "the job process could not make the seconds of the estimate again:"
)
NO_ESTIMATE_AT_THE_END = (
    "the job has no estimate, and none was made when its chunks had ended:"
)
CALLS_NOT_MARKED = (
    "the chunks that were handed out were not marked for the status of the job:"
)
NO_WORKER_TOOK_IT = "no worker took the chunk within"
CORES_MEASURED = "Modal measured a worker container of the job at"
COUNTS_AT_THAT = "so a worker counts at that and not at"
FOR_SETTLED_MINUTES = "for the minutes that ended a minute ago or more"
ALL_IT_MAY_USE = "which is all it may use, so a worker counts at"
CHUNKS_WAIT = "chunks wait for a worker"
HAVE_COME = "such workers have come"
TAKEN_MEANWHILE = "a worker has started on the chunk by now"
CAME_LATE = "a container came for a call after it was ended,"
IS_STOPPED = "is stopped,"
IS_LEFT = "is left for a chunk that waits for its card,"
COUNTED_LATE = "and is counted as one that rendered nothing:"
STAYS_CALLED = "and it stays called"
FASTER_HAS_IT = "has started on the chunk, so its call"
ONE_FRAME_LEFT = "has one frame of the chunk left, so its call"
IS_ENDED = "is ended"
CALLED_AHEAD = "the chunk is called ahead of its turn"
FOR_ONE_THAT_COMES = "for a container with that card that comes"
TOOK_ONE_AHEAD = "has started on the chunk, so"
ONE_MORE_THAN_MAY = "render, and the job may have"
STARTED_LAST = "that started last is ended, and its chunk waits again"
NO_CONTAINER_RUNS_IT = (
    "Modal says no container runs the call of the chunk now, so the chunk is not "
    "counted among the workers the job has, and no worker is ended for it"
)
NOT_ASKED_WHAT_RUNS = (
    "the job process could not ask Modal which calls with the first card a "
    "container runs, so it counts the workers by their starts alone:"
)
NO_CHUNK_LEFT = "no chunk is left to hand out, so the chunk that waited ahead is called"
PLACE_WAS_FREE = "a place of the job was free for"
SO_CALLED = "seconds, so the chunk that waited ahead is called"
AS_WELL = "as well"
CALL_FAILED = "failed:"
LEFT_TO = "The chunk stays called"
AND_IS_LEFT_TO_IT = "and is left to it"
FRAMES_NOT_READ = (
    "the job process could not read which frames are stored, so it leaves the calls "
    "of the chunks as they are for now:"
)
STARTS_NOT_READ = (
    "the job process could not read which chunks have started, so it calls none "
    "again for now:"
)
JOB_PROCESS_RUNS = "the job process runs, its call is"
STARTED_AGAIN = "Modal started the job process again."
COUNT_NOT_READ = (
    "Modal started the job process again, and what the job had cost could not be read:"
)
COUNTED_AT_THE_MOST = (
    "So the job counts as if all its workers had rendered since it was submitted,"
)
COUNT_LOST_WITHOUT_A_LIMIT = (
    "Modal started the job process again, and neither what the job had cost nor "
    "when it was submitted could be read. The job has no cost limit, so it goes on:"
)
COUNT_NOT_KEPT = "what the job has cost so far was not kept for a later start:"
CALL_BEFORE_NOT_CANCELLED = "a call of the start before was not cancelled,"
COST_NOT_KEPT = "what the job cost in the end was not kept in the storage:"
COUNT_NOT_FORGOTTEN = (
    "what the job had cost was not removed from the counts of the app:"
)
COUNTS_NOT_OPENED = (
    "what the job costs is not kept for a later start, because the counts of "
    "this app could not be opened:"
)
JOB_PROCESS_IN = "the job process is in"
CALL_ID_WRITTEN = "the id of the call is written to storage"


def id_of(call: object) -> str:
    return getattr(call, "object_id", "without an id")


app = modal.App(APP_NAME, include_source=False)


def fetch_blender(blender: PinnedBlender, folder: str = BLENDER_FOLDER) -> str:
    archive = shlex.quote(f"/tmp/{blender.archive}")
    checksum = shlex.quote(f"{blender.sha256}  /tmp/{blender.archive}")
    fetched = " || ".join(
        f"(curl -fsSL --retry 3 -o {archive} {shlex.quote(url)}"
        f" && echo {checksum} | sha256sum -c -)"
        for url in blender.urls
    )
    folder = shlex.quote(folder)
    return (
        f"set -eu; {fetched}; mkdir -p {folder}; "
        f"tar -xf {archive} --strip-components=1 -C {folder}; "
        f"rm {archive}; {folder}/blender --version"
    )


def with_the_package(image: modal.Image) -> modal.Image:
    pinned = [f"{name}=={version(name)}" for name in REQUIREMENTS]
    return image.pip_install(*pinned).add_local_python_source(
        "berd", ignore=["**/__pycache__"]
    )


def blender_image(blender: PinnedBlender) -> modal.Image:
    return (
        modal.Image.debian_slim(python_version=PYTHON_VERSION)
        .apt_install(*DOWNLOAD_TOOLS, *BLENDER_LIBRARIES)
        .run_commands(fetch_blender(blender), f"mkdir -p {KERNEL_CACHE}")
        .env({"OPTIX_CACHE_PATH": OPTIX_CACHE})
    )


def worker_image(blender: PinnedBlender) -> modal.Image:
    return with_the_package(blender_image(blender))


def job_image() -> modal.Image:
    return with_the_package(
        modal.Image.debian_slim(python_version=PYTHON_VERSION).apt_install(FFMPEG)
    )


def links_image() -> modal.Image:
    return with_the_package(modal.Image.debian_slim(python_version=PYTHON_VERSION))


def folders_of_the_driver() -> Folders:
    return {
        "optix": Path(OPTIX_CACHE),
        "compute": Path.home() / ".nv" / "ComputeCache",
    }


def kernel_sets_volume() -> modal.Volume:
    return modal.Volume.from_name(KERNEL_SETS_VOLUME, create_if_missing=True)


def the_kernels_berd_compiled() -> dict[str, modal.Volume]:
    """The place of the sets as a render worker mounts it: to read, never to write."""
    return {SETS_FOLDER: kernel_sets_volume().read_only()}


def kernel_set_missing_key(job_id: str) -> str:
    return f"{job_prefix(job_id)}kernel-set-missing"


def compiled_by_berd(
    root: Path,
    backend: str,
    blender_version: str | None,
    card: str | None,
    tell: Callable[[str], object],
) -> CompiledByBerd | None:
    """What this worker may take of the kernels berd compiled, if their place is mounted."""
    if not (card and blender_version and root.is_dir()):
        return None
    return CompiledByBerd(root, backend, blender_version, card, tell)


def tell_the_job_of_the_missing_set(
    storage: Storage, job_id: str, tell: Callable[[str], object]
) -> None:
    """Leaves a mark in the folder of the job: its card and driver have no set yet.

    The mark says nothing else. The job process reads that it is there and has
    the set compiled by the function that opens no file of a user.
    """
    try:
        storage.put(kernel_set_missing_key(job_id), b"")
    except Exception as error:
        tell(f"the job was not told that its card has no kernels yet: {error!r}")


def chunk_task_name(blender_version: str) -> str:
    return f"render_chunk_blender_{blender_version.replace('.', '_')}"


LEAVES_AFTER_ITS_JOB = LeavesAfterItsJob()


def leaves_after_its_job(volume: MountedVolume | None) -> LeavesAfterItsJob | None:
    """What ends this container after its job, for a worker of the job's own function on Modal."""
    if volume is None or modal.is_local():
        return None
    return LEAVES_AFTER_ITS_JOB


def render_chunk_task(
    storage: Storage,
    job_id: str,
    start: int,
    end: int,
    volume: MountedVolume | None = None,
    frame_times: bool = False,
    gpu_backend: str | None = None,
    card: str | None = None,
    blender_version: str | None = None,
    first_frame: bool = False,
) -> list[int]:
    return rendered_chunk(
        storage,
        job_id,
        Chunk(start, end),
        volume=volume,
        frame_times=frame_times,
        first_frame=first_frame,
        gpu_backend=gpu_backend,
        card=card,
        blender_version=blender_version,
        leaves=leaves_after_its_job(volume),
    )


def rendered_chunk(
    storage: Storage,
    job_id: str,
    chunk: Chunk,
    render: Callable[..., list[int]] = render_chunk,
    volume: MountedVolume | None = None,
    frame_times: bool = False,
    first_frame: bool = False,
    clock: Callable[[], float] = time.monotonic,
    every: float = WATCH_SECONDS,
    gpu_backend: str | None = None,
    kernel_folders: Folders | None = None,
    card: str | None = None,
    blender_version: str | None = None,
    kernel_sets: Path | None = None,
    own_call: Callable[[], str | None] = modal.current_function_call_id,
    leaves: LeavesAfterItsJob | None = None,
) -> list[int]:
    def tell(what: str) -> None:
        say(job_id, of_chunk(chunk, what))

    def its_job_has_ended() -> bool:
        on_the_mount = on_its_mount_alone(
            storage, volume, folder_of(job_prefix(job_id)), [SNAPSHOTS_FOLDER]
        )
        return has_ended(on_the_mount, job_id)

    if leaves:
        leaves.call_came()
    tell(CHUNK_RECEIVED)
    tell(f"{WORKER_IN} {region_of_this_container()}")
    began = clock()
    stored: list[int] = []
    stored_after: list[float] = []
    try:
        here = on_its_mount_alone(
            storage,
            volume,
            folder_of(job_prefix(job_id)),
            [SNAPSHOTS_FOLDER],
        )
        tell(VOLUME_MOUNTED if here is not storage else NO_VOLUME_MOUNTED)
        refusal = other_build("this worker", here, job_id, source_fingerprint())
        if refusal:
            raise refusal
        mark_started(here, job_id, chunk, call=own_call())
        tell(START_WRITTEN)
        looks: list[float] = []

        waited: list[float] = []
        to_store: dict[str, bytes] = {}

        def on_frame(frame: int, rendered_at: float) -> None:
            stored.append(frame)
            stored_after.append(rendered_at - began)
            waited.append(clock() - rendered_at)
            if first_frame and len(stored_after) == 1 < frames_to_tell(chunk):
                to_store.update(
                    first_frame_to_keep(job_id, chunk, stored_after[0], own_call())
                )
            if frame_times and len(stored_after) == frames_to_tell(chunk):
                to_store.update(
                    frame_times_to_keep(
                        job_id, chunk, stored_after, max(waited), own_call()
                    )
                )

        def beside_the_frames() -> dict[str, bytes]:
            taken = dict(to_store)
            to_store.clear()
            return taken

        def look_for_the_end() -> None:
            looking = clock()
            ended = has_ended(here, job_id)
            looks.append(clock() - looking)
            if len(looks) == 1:
                tell(f"{FIRST_LOOK} {looks[0]:.2f} seconds")
            if ended:
                raise job_has_ended(job_id)

        kernels = None
        if gpu_backend and not card:
            tell(CARD_NOT_NAMED)
        if gpu_backend and card and renders_with_kernels(here, job_id, tell):
            folders = kernel_folders or folders_of_the_driver()
            from_berd = compiled_by_berd(
                kernel_sets or Path(SETS_FOLDER),
                gpu_backend,
                blender_version,
                card,
                tell,
            )
            kernels = KernelCaches(
                here,
                job_id,
                gpu_backend,
                card,
                folders,
                tell,
                compiled_by_berd=from_berd,
            )
            kernels.fetch()
            if from_berd and from_berd.missing:
                tell_the_job_of_the_missing_set(here, job_id, tell)
        frames = render(
            here,
            job_id,
            chunk,
            blender=BLENDER,
            on_frame=on_frame,
            tell=tell,
            ended_by=[claim_key(job_id)],
            on_clock=look_for_the_end,
            every=every,
            gpu_backend=gpu_backend,
            clock=clock,
            beside_the_frames=beside_the_frames,
        )
        if kernels:
            kernels.keep()
    except JobEndedError:
        tell(f"{JOB_HAS_ENDED} after {len(stored)} frames")
        return stored
    except TimeoutError as error:
        raise ChunkTimedOutError(reason_of(error)) from error
    finally:
        if leaves:
            leaves.call_ended(its_job_has_ended, tell)
    tell(f"{len(stored_after)} frames are stored, the chunk is done")
    return frames


CHUNK_TASKS: dict[str, modal.Function] = {
    blender.version: app.function(
        name=chunk_task_name(blender.version),
        image=worker_image(blender),
        cpu=(CHUNK_CPU_CORES, CHUNK_CPU_LIMIT),
        memory=CHUNK_MEMORY_MIB,
        timeout=int(CHUNK_TIMEOUT.total_seconds()),
        retries=modal.Retries(
            max_retries=ATTEMPTS - 1, initial_delay=0.0, backoff_coefficient=1.0
        ),
        max_containers=MAX_WORKERS,
        scaledown_window=IDLE_SECONDS,
        restrict_modal_access=True,
        block_network=True,
    )(render_chunk_task)
    for blender in pinned_blenders(WORKER_PLATFORM)
}


def compile_task_name(blender_version: str) -> str:
    return f"compile_kernels_blender_{blender_version.replace('.', '_')}"


def told_of_the_kernels(line: str) -> None:
    print(f"berd kernels: {line}", flush=True)


def compiled_kernels(
    card: str,
    blender_version: str,
    volume: MountedVolume | None = None,
    blender: Path | str = BLENDER,
    root: Path | None = None,
    folders: Folders | None = None,
    driver: Callable[[], str] = driver_version,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    tell: Callable[[str], object] = told_of_the_kernels,
) -> dict[str, object]:
    """Has the card of this container compile the kernels of `SETS`, and keeps them.

    It starts Blender with its factory settings and its own start scene: no
    file of a user is opened here, so what it keeps is what the driver made of
    Blender's own kernels. The set is named by the card and by the driver this
    container has. One that is there already is left as it is.
    """
    kernels = KernelSet(GPU_BACKEND, blender_version, card, driver())
    root = root or Path(SETS_FOLDER)
    if kernels.below(root).is_file():
        tell(f"{SET_IS_THERE} {kernels}")
        return {"card": card, "driver": kernels.driver, "compiled": []}
    done = run(
        [
            str(blender),
            "--background",
            "--factory-startup",
            "--python-exit-code",
            "1",
            "--python",
            str(COMPILE_SCRIPT),
            "--",
            "--backend",
            GPU_BACKEND,
            "--sets",
            json.dumps(SETS),
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=COMPILE_TIMEOUT.total_seconds() - 60,
    )
    if done.returncode != 0:
        said = "\n".join((done.stdout + done.stderr).strip().splitlines()[-8:])
        raise NoKernelsError(
            f"Blender compiled no kernels for {kernels}, it exited with status "
            f"{done.returncode}:\n{said}"
        )
    sets = compiled_sets(done.stdout.splitlines())
    archive = keep_the_set(kernels, root, folders or folders_of_the_driver())
    if volume is not None:
        volume.commit()
    seconds = sum(float(each["seconds"]) for each in sets)
    tell(
        f"{SET_IS_KEPT} {kernels}: {len(sets)} sets in {seconds:.0f} seconds, "
        f"{megabytes(archive)}"
    )
    return {"card": card, "driver": kernels.driver, "compiled": sets}


def compile_kernels_task(
    card: str, blender_version: str, volume: MountedVolume | None = None
) -> dict[str, object]:
    return compiled_kernels(card, blender_version, volume)


COMPILE_TASKS: dict[str, modal.Function] = {
    blender.version: app.function(
        name=compile_task_name(blender.version),
        image=worker_image(blender),
        cpu=CHUNK_CPU_CORES,
        memory=CHUNK_MEMORY_MIB,
        timeout=int(COMPILE_TIMEOUT.total_seconds()),
        max_containers=1,
        scaledown_window=IDLE_SECONDS,
        single_use_containers=True,
        restrict_modal_access=True,
        block_network=True,
        volumes={SETS_FOLDER: kernel_sets_volume()},
    )(compile_kernels_task)
    for blender in pinned_blenders(WORKER_PLATFORM)
}


def card_has_a_set(
    card: str,
    blender_version: str,
    listed: Callable[[str], Collection[object]] | None = None,
) -> bool:
    """Whether berd holds kernels it compiled for a card, with whatever driver."""
    folder = folder_of_the_card(Path("/"), GPU_BACKEND, blender_version, card)
    try:
        entries = (listed or kernel_sets_volume().listdir)(folder.as_posix())
    except (FileNotFoundError, modal.exception.NotFoundError):
        return False
    return any(str(getattr(entry, "path", entry)).endswith(".tar") for entry in entries)


def compile_kernels_beside(
    job_id: str,
    card: str,
    blender_version: str,
    tasks: Mapping[str, modal.Function] | None = None,
) -> None:
    """Asks for the function that compiles the kernels of a card, and does not wait.

    The job goes on meanwhile and its workers compile as before. The set is
    for the jobs after it.
    """
    try:
        compiles = (tasks or COMPILE_TASKS)[blender_version].with_options(gpu=card)
        call = compiles.spawn(card, blender_version, kernel_sets_volume().hydrate())
    except Exception as error:
        say(job_id, f"{KERNELS_NOT_ASKED_FOR} {card}: {error!r}")
        return
    say(
        job_id,
        f"{KERNELS_ARE_COMPILED} {card} beside this job, for the jobs after it: "
        f"{id_of(call)}",
    )


def a_worker_left_its_mark(storage: Storage, job_id: str) -> bool:
    """Whether a worker of the job said that its card and driver had no set.

    Only that the mark is there is taken. What it holds is never read: a worker
    wrote it, and a worker runs a scene that may be hostile.
    """
    key = kernel_set_missing_key(job_id)
    try:
        return any(stored.key == key for stored in storage.list(key))
    except Exception as error:
        say(job_id, f"{MARK_NOT_LOOKED_FOR} {error!r}")
        return False


@dataclass
class KernelsForLaterJobs:
    """Has the kernels of a job's cards compiled for the jobs after it: once a card at the most.

    The cards and the Blender are those the job process asked its workers
    with, which it read before a worker ran. A job that names several cards
    asks with the first, and with a later one once a chunk went on to it.
    Nothing in the folder of the job names them afterwards: a worker can
    write every file there, also `job.json`. Of what a worker wrote, only
    whether its mark is there is taken.

    So a worker can bring about one call of the function that compiles for
    each card its own job asked with, and no more. That function names the set
    by the driver of its own machine and ends at once when that set is there.
    """

    job_id: str
    has_a_set: Callable[[str, str], bool] = card_has_a_set
    compiles: Callable[[str, str, str], object] = compile_kernels_beside
    asked_with: list[tuple[str, str]] = field(default_factory=list)
    called: set[str] = field(default_factory=set)

    def at_the_start(self, card: str, blender_version: str) -> None:
        """A card the job asks with gets its kernels compiled when berd holds none for it."""
        self.asked_with.append((card, blender_version))
        try:
            there = self.has_a_set(card, blender_version)
        except Exception as error:
            say(self.job_id, f"{SETS_NOT_LISTED} {error!r}")
            return
        if not there:
            self.compile(card, blender_version)

    def at_the_end(self, storage: Storage) -> None:
        """A worker found no set for its driver, so one is compiled.

        The card may have a set of an older driver. Only a worker knows the
        driver of its machine. The mark names no card, so every card the job
        asked with is compiled for: the function ends at once for a card
        whose set is there.
        """
        if self.asked_with and a_worker_left_its_mark(storage, self.job_id):
            for card, blender_version in self.asked_with:
                self.compile(card, blender_version)

    def compile(self, card: str, blender_version: str) -> None:
        if card in self.called:
            return
        self.called.add(card)
        self.compiles(self.job_id, card, blender_version)


def worker_second(
    gpu: str | None, memory_mib: int = CHUNK_MEMORY_MIB, cores: float | None = None
) -> float:
    """What a worker counts at for a second: without a GPU with every core it may use.

    `cores` are the cores it is counted at where Modal has measured them.
    """
    if cores is None:
        cores = CHUNK_CPU_CORES if gpu else CHUNK_CPU_LIMIT
    in_regions = times_for_regions(regions_of_workers(gpu))
    return container_second(cores, memory_mib, gpu, in_regions)


def measured_share(measured: Cores, memory_mib: int = CHUNK_MEMORY_MIB) -> float | None:
    """The share of the price a worker without a GPU is counted at that Modal's measure comes to.

    None when Modal has told of no container yet.
    """
    cores = measured.of_a_container(CHUNK_CPU_CORES, CHUNK_CPU_LIMIT)
    if cores is None:
        return None
    return worker_second(None, memory_mib, cores) / worker_second(None, memory_mib)


def job_second(memory_mib: int = JOB_MEMORY_MIB) -> float:
    """What the job process costs for a second.

    Modal multiplies the price of its cores and its memory twice: for the one
    region it is asked for in, and for not being preempted.
    """
    times = times_for_regions([JOB_REGION]) * NOT_PREEMPTIBLE_TIMES
    return container_second(JOB_CPU_CORES, memory_mib, region_times=times)


JOB_SECOND = job_second()


def reason_of(error: BaseException) -> str:
    return str(error) or type(error).__name__


def in_a_line(error: BaseException) -> str:
    return " ".join(reason_of(error).split())


def ended_on_modal(chunk: Chunk, error: RemoteError) -> JobFailedError:
    said = " ".join(str(error).split()).rstrip(".")
    return JobFailedError(
        f"Modal ended the worker for frames {chunk.start} to {chunk.end} before it "
        "had rendered them. That happens when the app is stopped while a job "
        "renders, or the call is cancelled there."
        f"{f' Modal said: {said}.' if said else ''} Submit the snapshot again."
    )


def no_worker_for(blender_version: str, pinned: Sequence[str]) -> JobFailedError:
    return JobFailedError(
        f"The job needs Blender {blender_version}, and this app has workers for "
        f"Blender {', '.join(sorted(pinned))} only."
    )


def frame_keys_in(storage: Storage, job_id: str) -> list[str]:
    """The keys storage holds under the frames of a job."""
    return [stored.key for stored in storage.list(frames_prefix(job_id))]


def render_and_stitch(
    storage: Storage,
    job_id: str,
    render_chunks: RenderChunks,
    ffmpeg: Path | str = FFMPEG,
    frames_from: Storage | None = None,
) -> str:
    spec = JobSpec.from_json(storage.get(spec_key(job_id)))
    chunks = spec.chunks()
    with TemporaryDirectory() as folder:
        fetched = FetchedFrames(Path(folder))
        with frames_fetched_as_they_come(frames_from or storage, job_id, spec, fetched):
            results = render_chunks(spec, chunks)
        for chunk, result in zip(chunks, results, strict=True):
            if isinstance(result, RemoteError):
                raise ended_on_modal(chunk, result)
            if isinstance(result, Exception):
                raise chunk_failed(chunk, ATTEMPTS, reason_of(result))
        staged_video_key = new_staged_video_key(job_id)
        for _ in range(ATTEMPTS):
            try:
                stitch_staged(
                    storage,
                    job_id,
                    ffmpeg,
                    staged_video_key,
                    partial(say, job_id),
                    frames_from,
                    fetched,
                )
            except LinkInTheWayError as found:
                raise found_a_link() from found
            except Exception as error:
                failure = reason_of(error)
            else:
                return staged_video_key
    raise stitch_failed(ATTEMPTS, failure)


def with_its_volume(
    function: modal.Function,
    storage: Storage,
    gpu: str | None = None,
    region: str | None = None,
    memory_mib: int = JOB_MEMORY_MIB,
    job_id: str | None = None,
) -> modal.Function:
    """The function with the Volume of the storage mounted, in the region named.

    `memory_mib` is asked for when it is more than the job process has by itself.

    With a `job_id` the function is asked for with the job in a variable of
    its environment, so with options no call before it had. Modal makes the
    function for such options from the app as it is deployed then. For options
    it has seen before it can start a container of the build deployed before,
    in the seconds after a deploy.
    """
    volumes = volumes_to_mount(storage)
    options: dict[str, Any] = {"gpu": gpu, "volumes": volumes, "region": region}
    if job_id:
        options["env"] = {JOB_VARIABLE: job_id}
    if memory_mib > JOB_MEMORY_MIB:
        options["memory"] = memory_mib
    if gpu or volumes or region or "memory" in options:
        return function.with_options(**options)
    return function


def folder_of(prefix: str) -> str:
    return prefix.rstrip("/")


def with_the_folder_of_its_job(
    function: modal.Function,
    storage: Storage,
    gpu: str | None,
    job_id: str,
    workers: int | None = None,
    regions: Sequence[str] = (),
    memory_mib: int = CHUNK_MEMORY_MIB,
) -> modal.Function:
    volumes = folder_to_mount(storage, folder_of(job_prefix(job_id)))
    if volumes and gpu:
        volumes = {**volumes, **the_kernels_berd_compiled()}
    options: dict[str, Any] = {"gpu": gpu, "volumes": volumes}
    if volumes:
        options["max_containers"] = workers
    if regions:
        options["region"] = list(regions)
    if memory_mib > CHUNK_MEMORY_MIB:
        options["memory"] = memory_mib
    if volumes or gpu or regions or "memory" in options:
        return function.with_options(**options)
    return function


def copy_the_snapshot_into_the_job(
    storage: Storage, job_id: str, snapshot_id: str
) -> None:
    """Puts a copy of the snapshot below the folder of the job, inside the Volume.

    A worker mounts the folder of its job and nothing else, so its snapshot has
    to be there. Modal makes the copy.
    """
    if not isinstance(storage, ModalVolumeStorage):
        return
    for stored in storage.list(snapshot_prefix(snapshot_id)):
        storage.copy(stored.key, job_prefix(job_id) + stored.key)
    say(job_id, SNAPSHOT_COPIED)


def remove_the_kernels_of_the_job(
    storage: Storage, job_id: str, backend: str, cards: Iterable[str]
) -> None:
    """Removes what the workers of a closed job kept of their kernels.

    It served the workers of that job alone, one archive for each card. No
    later job reads it: a render worker wrote it, and a render worker opens a
    scene a user gave.

    `cards` are those the job process asked its workers with. It makes the
    name of each archive from them and looks for that name alone, so it takes
    no name from what a worker wrote and opens no archive. The job stays
    closed when this fails, and its expiry removes what is left.
    """
    try:
        for card in dict.fromkeys(cards):
            kept = kept_key(job_id, backend, card)
            if kept in [stored.key for stored in storage.list(kept)]:
                storage.delete(kept)
    except Exception as error:
        say(job_id, f"{KERNELS_NOT_REMOVED} {error!r}")


def renders_with_kernels(
    storage: Storage, job_id: str, tell: Callable[[str], object]
) -> bool:
    """Whether the scene of a job renders with the engine the kernel caches are for.

    Only Cycles compiles kernels. A scene Blender draws, with EEVEE or
    Workbench, leaves the caches of the driver as they are.
    """
    try:
        spec = JobSpec.from_json(storage.get(spec_key(job_id)))
        return read_manifest(storage, spec.snapshot_id).engine == ENGINE_WITH_KERNELS
    except Exception as error:
        tell(f"{ENGINE_NOT_READ} {error!r}")
        return True


def frame_size_of(
    storage: Storage, job_id: str, tell: Callable[[str], object]
) -> Resolution | None:
    """The size of the frames of a job, which its memory follows.

    It is the resolution the job names, or else the one of its scene. A job
    whose size cannot be read goes on with the memory of a small frame.
    """
    try:
        spec = JobSpec.from_json(storage.get(spec_key(job_id)))
        resolution = spec.resolution
        return resolution or read_manifest(storage, spec.snapshot_id).resolution
    except Exception as error:
        tell(f"{FRAME_SIZE_NOT_READ} {error!r}")
        return None


def worker_of_a_job(
    function: modal.Function,
    storage: Storage,
    gpu: str | None,
    job_id: str,
    snapshot_id: str,
    workers: int | None = None,
    regions: Sequence[str] = (),
    memory_mib: int = CHUNK_MEMORY_MIB,
) -> modal.Function:
    copy_the_snapshot_into_the_job(storage, job_id, snapshot_id)
    return with_the_folder_of_its_job(
        function, storage, gpu, job_id, workers, regions, memory_mib
    )


def in_words_of(share: float) -> str:
    return "a quarter" if share == SHARE_WITH_ALL_WORKERS else f"{share:.0%}"


def in_words(regions: Sequence[str]) -> str:
    return " or ".join(regions)


@dataclass(frozen=True)
class Ask:
    """What a worker is asked for with: a GPU or none, and regions or none.

    `words` says it in the log, as "in us or eu" does. `second` is what a
    worker that is asked for so costs for a second.
    """

    words: str
    gpu: str | None
    regions: tuple[str, ...]
    second: float


def asks_of_a_job(gpu: str | None, memory_mib: int = CHUNK_MEMORY_MIB) -> list[Ask]:
    """What the workers of a job are asked for with, in the order it is tried.

    A chunk is called with the first. One that no worker takes is called again
    with the next, where there is one.
    """
    cards = cards_of(gpu)
    if cards:
        return [
            Ask(
                f"with {gpus_in_words([card])}",
                card,
                (),
                worker_second(card, memory_mib),
            )
            for card in cards
        ]
    second = worker_second(gpu, memory_mib)
    regions = regions_of_workers(gpu)
    return [
        Ask(f"in {in_words(regions)}", gpu, regions, second),
        Ask("with no region", gpu, (), second),
    ]


@dataclass
class Way:
    """One way the job process asks Modal for the worker of a chunk.

    `asked` and `second` are the words and the price of what it asks with. Its
    function is made when the first chunk is called this way.
    """

    asked: str
    second: float
    make: Callable[[], modal.Function]
    made: list[modal.Function] = field(default_factory=list)

    @property
    def function(self) -> modal.Function:
        if not self.made:
            self.made.append(self.make())
        return self.made[0]


def together(prices: Sequence[float]) -> float:
    """What workers at these prices cost together for a second."""
    return sum(count * price for price, count in Counter(prices).items())


def of_one_among(prices: Sequence[float], otherwise: float) -> float:
    """The mean of these prices, or `otherwise` where there is none."""
    if not prices:
        return otherwise
    if len(set(prices)) == 1:
        return prices[0]
    return together(prices) / len(prices)


def render_on_workers(
    storage: Storage,
    job_id: str,
    gpu: str | None,
    spec: JobSpec,
    chunks: Sequence[Chunk],
    tasks: Mapping[str, modal.Function] = CHUNK_TASKS,
    clock: Callable[[], float] = time.monotonic,
    look_for_the_end: Callable[[], object] = lambda: None,
    frame_times: Callable[[], Sequence[float] | None] = lambda: None,
    keep: Callable[[Estimate], object] = lambda estimate: None,
    started: Callable[[], Mapping[Chunk, float]] | None = None,
    start_minutes: float | None = None,
    container: Callable[[Chunk], str | None] = lambda chunk: None,
    named: Callable[[Chunk], str | None] = lambda chunk: None,
    later_start: Callable[
        [Collection[Chunk], Sequence[float]], float | None
    ] = lambda later, first: None,
    write_seconds: Callable[[], float] = lambda: 0.0,
    frame_times_by_chunk: Callable[
        [Collection[Chunk]], Mapping[Chunk, tuple[Sequence[float], str | None]]
    ] = lambda chunks: {},
    first_frames_by_chunk: Callable[
        [Collection[Chunk]], Mapping[Chunk, tuple[float, str | None]]
    ] = lambda chunks: {},
    containers_listed: Callable[[str, int], Containers] | None = None,
    starts_listed: Callable[[str, int], Mapping[str, ListedStart]] | None = None,
    no_container_runs: Callable[[str, int, Collection[str]], Collection[str]]
    | None = None,
    stop_worker: Callable[[str], object] = stop_container,
    beside: Callable[[Callable[[], object]], object] = at_once,
    kernels_of_use: Callable[[], bool] = lambda: True,
    called: Callable[[Collection[Chunk]], object] = lambda chunks: None,
    second_try_seconds: float = SECOND_TRY_SECONDS,
    forget: Callable[[Collection[Chunk]], object] = lambda chunks: None,
    with_a_frame: Callable[[Collection[Chunk]], bool] = lambda chunks: False,
    frame_size: Callable[[], Resolution | None] = lambda: None,
    next_card_seconds: float = NEXT_CARD_SECONDS,
    next_card_sooner_seconds: float = NEXT_CARD_SOONER_SECONDS,
    asked: Callable[[Sequence[ChunkCall]], Iterable[Answer]] = one_after_another,
    calls_started: Callable[
        [Callable[[Chunk], ChunkCall], Sequence[Chunk]], Sequence[ChunkCall]
    ] = started_in_turn,
    kernels_for_later: Callable[[str, str], object] = lambda card, blender: None,
    set_cap: Callable[[modal.Function, int], object] | None = None,
    frame_keys: Callable[[], Iterable[str]] = lambda: (),
    cores_measured: Callable[[str, float, float], dict[Minute, Cores]] | None = None,
    count: CountOfAJob | None = None,
    own_call: Callable[[], str | None] = lambda: None,
    cancel_call: Callable[[str], object] = lambda call_id: None,
) -> list[object]:
    if spec.blender_version not in tasks:
        raise no_worker_for(spec.blender_version, list(tasks))
    gpu = gpu or spec.gpu
    workers = min(spec.max_workers, MAX_WORKERS)
    size = frame_size()
    worker_memory, job_memory = chunk_memory_mib(size), job_memory_mib(size)
    if size:
        say(
            job_id,
            f"{MEMORY_ASKED_FOR} {size[0]} by {size[1]} a worker asks for "
            f"{worker_memory} MiB, and the job process is counted at {job_memory} MiB",
        )
    asks = asks_of_a_job(gpu, worker_memory)
    of_a_worker = max(ask.second for ask in asks)
    of_the_job_process = job_second(job_memory)
    meter = CostMeter(
        spec.max_cost,
        of_the_job_process,
        of_a_worker,
        clock,
        spent=of_its_own_container(of_the_job_process),
        seconds_outside=STOPPED_SECONDS if containers_listed else LEFT_ALONE_SECONDS,
    )
    meter.must_hold(min(workers, len(chunks)))

    def cancel_the_calls_before(call_ids: Sequence[str]) -> None:
        for call_id in call_ids:
            try:
                cancel_call(call_id)
            except Exception as error:
                say(job_id, f"{CALL_BEFORE_NOT_CANCELLED} {call_id}: {error!r}")

    def go_on_with_the_count() -> float:
        """Takes up what an earlier start of this job process counted. Gives its seconds.

        With no count kept, this is the first start. With one, the calls that
        were out then are cancelled, and the time since is counted for the job
        process and for the workers of those calls. A count that cannot be read
        is replaced by the most the job can have cost since it was submitted.
        """
        if count is None:
            return 0.0
        try:
            before = count.read()
        except Exception as error:
            submitted = made_at(own_call(), count.now())
            if submitted is None:
                if spec.max_cost is None:
                    say(job_id, f"{COUNT_LOST_WITHOUT_A_LIMIT} {error!r}")
                    return 0.0
                raise count_lost(spec.max_cost) from error
            seconds = count.now() - submitted
            say(
                job_id,
                f"{COUNT_NOT_READ} {error!r}. {COUNTED_AT_THE_MOST} {seconds:.0f} "
                "seconds ago",
            )
            meter.at_the_most(seconds, min(workers, len(chunks)))
            return seconds
        if before is None:
            return 0.0
        since = max(0.0, count.now() - before.at)
        more = since * (of_the_job_process + before.calls_a_second)
        say(
            job_id,
            f"{STARTED_AGAIN} {dollars(before.meter['spent'])} was counted "
            f"{since:.0f} seconds ago, and the count goes on at "
            f"{dollars(before.meter['spent'] + more)}. {len(before.calls)} calls "
            "were out then: they are cancelled, and their chunks are called again",
        )
        cancel_the_calls_before(before.calls)
        meter.go_on_from(before.meter, more, since * before.calls_a_second)
        return before.seconds + since

    ran_before = go_on_with_the_count()
    function = tasks[spec.blender_version]
    with_kernels = bool(gpu) and kernels_of_use()
    asked_first = worker_of_a_job(
        function,
        storage,
        asks[0].gpu,
        job_id,
        spec.snapshot_id,
        workers,
        regions=asks[0].regions,
        memory_mib=worker_memory,
    )
    if asks[0].gpu and with_kernels:
        kernels_for_later(asks[0].gpu, spec.blender_version)

    def asked_with(ask: Ask) -> modal.Function:
        """The worker function of a later way, made when the first chunk goes on to it."""
        if ask.gpu and with_kernels:
            kernels_for_later(ask.gpu, spec.blender_version)
        return with_the_folder_of_its_job(
            function, storage, ask.gpu, job_id, workers, ask.regions, worker_memory
        )

    ways = [Way(asks[0].words, asks[0].second, lambda: asked_first, [asked_first])]
    for ask in asks[1:]:
        ways.append(Way(ask.words, ask.second, partial(asked_with, ask)))
    places = PlacesOfAJob(workers)
    had_a_worker_on: set[int] = set()
    ended_on: set[int] = set()
    out: dict[Chunk, ChunkOut] = {}
    made: dict[Chunk, list[CallOut]] = {}
    volume = volume_to_hand_on(storage)
    cap = (
        CapOfAJob(workers, set_cap, beside, partial(say, job_id))
        if set_cap and volume
        else None
    )
    handed_out: set[Chunk] = set()
    began = clock()
    began_at = count.now() if count else time.time()
    cores = (
        MeasuredCores(
            cores_measured,
            began_at - ran_before,
            clock,
            beside,
            partial(say, job_id),
            lambda: began_at + clock() - began,
        )
        if cores_measured and volume and not gpu
        else None
    )
    cores_told: list[int] = []

    kept_at: list[float] = []

    def ran() -> float:
        """How long the job process has run, over all its starts."""
        return clock() - began + ran_before

    estimates: list[Estimate] = []
    first: list[Callable[..., Estimate]] = []
    told: list[Sequence[float]] = []
    looked: list[float] = []
    later_starts: list[float] = []
    writes: list[float] = []
    told_by_card: dict[str | None, Sequence[float]] = {}
    at_its_first_frame: dict[str | None, Sequence[float]] = {}
    at_a_first_frame: list[float] = []
    not_made_at_a_first_frame: list[str] = []
    cards_started: dict[Chunk, set[str | None]] = {}
    most_at_work = [0]
    looked_again: list[float] = []
    kept_last: list[Estimate] = []
    standing: list[tuple[Estimate, bool]] = []
    not_made_again: list[str] = []
    several_cards = len({ask.gpu for ask in asks}) > 1
    starts = (
        StartWatch(start_minutes, started, clock, container, named) if started else None
    )
    later_chunks = starts is not None and len(chunks) > workers

    def settled() -> bool:
        return len(estimates) > (1 if later_chunks else 0)

    def listed(on: modal.Function) -> Containers:
        return containers_listed(id_of(on), calls_to_list(workers))

    def starts_modal_lists(asked_about: Collection[str]) -> dict[str, ListedStart]:
        """What Modal lists of the calls of every way the job has asked for a worker.

        Each way's list goes back to the oldest of its calls that is asked about.
        """
        found: dict[str, ListedStart] = {}
        for place, way in enumerate(ways):
            if way.made:
                with noting:
                    on_this_way = list(calls_made_on.get(place, ()))
                back = calls_to_ask_for(
                    on_this_way, asked_about, calls_to_list(workers)
                )
                found.update(starts_listed(id_of(way.function), back))
        return found

    by_modal = (
        StartsByModal(starts_modal_lists, clock, beside, partial(say, job_id))
        if starts_listed and starts
        else None
    )
    way_of_a_call: dict[str, int] = {}
    calls_made_on: dict[int, list[str]] = {}
    counted_from: dict[str, float] = {}
    at_work_by_modal: set[str] = set()
    containers_by_modal: set[str] = set()
    new_by_its_mark: dict[str, bool] = {}
    container_by_modal: set[str] = set()

    def listed_for(some: Sequence[Way]) -> Containers:
        found: dict[str, Any] = {}
        for way in some:
            if way.made:
                found.update(listed(way.function))
        return found

    free = (
        WorkersOfAJob(
            len(chunks),
            lambda: listed_for(ways),
            stop_worker,
            partial(say, job_id),
            clock,
            beside,
        )
        if containers_listed
        else None
    )
    next_way_seconds = next_card_seconds if gpu else second_try_seconds
    next_card_beside = len(cards_of(gpu)) > 1
    second = (
        SecondTry(
            next_way_seconds,
            lambda: listed_for(ways[:-1]),
            clock,
            beside,
            came=lambda: starts.came_at if starts and not next_card_beside else None,
            sooner=next_card_sooner_seconds if next_card_beside else None,
        )
        if containers_listed and len(ways) > 1
        else None
    )

    to_tell_as_called: list[Chunk] = []
    asked_what_runs: list[tuple[float, frozenset[str]]] = []
    not_asked_what_runs: list[str] = []
    told_no_container_runs: set[str] = set()
    cancelled_calls: list[str] = []
    looked_for_a_frame: list[float] = []
    alone: list[Chunk] = []
    taken_back: list[float] = []
    taken_from_a_worker: list[Chunk] = []
    had_a_worker: set[str] = set()
    came_late: set[str] = set()
    chunks_wait_ahead = next_card_beside and starts is not None
    to_go_out: list[GoesOut] = []
    ahead: set[Chunk] = set()
    free_since: list[float] = []
    ended_beside_another: set[str] = set()

    noting = threading.Lock()

    def call_of(chunk: Chunk, way: int, beside_the_others: bool = False) -> CallOut:
        """Starts a call of a chunk. Modal is asked outside the lock, so calls start side by side."""
        with noting:
            on = ways[way].function
        say(job_id, of_chunk(chunk, CALL_STARTS))
        called_at = clock()
        call = on.spawn(
            storage,
            job_id,
            chunk.start,
            chunk.end,
            volume,
            frame_times=not settled() or its_card_has_not_told(way),
            gpu_backend=GPU_BACKEND if gpu else None,
            card=asks[way].gpu,
            blender_version=spec.blender_version,
            **(
                {"first_frame": True}
                if is_asked_for_its_first_frame(chunk, way)
                else {}
            ),
        )
        say(job_id, of_chunk(chunk, f"{CALL_STARTED} {id_of(call)}"))
        with noting:
            if starts:
                starts.went(chunk, id_of(call), beside=beside_the_others)
            way_of_a_call[id_of(call)] = way
            if by_modal:
                calls_made_on.setdefault(way, []).append(id_of(call))
                by_modal.called(id_of(call), called_at)
            watched = free.watched(id_of(call), call, way) if free else call
            return CallOut(id_of(call), way, watched)

    def mark_as_called(handed_out: Sequence[Chunk]) -> None:
        try:
            called(handed_out)
        except LinkInTheWayError as found:
            raise found_a_link() from found
        except Exception as error:
            say(job_id, f"{CALLS_NOT_MARKED} {error!r}")

    def goes_out(
        chunk: Chunk,
        way: int,
        held: ChunkOut | None = None,
        beside_the_others: bool = False,
        ahead_of_its_turn: bool = False,
    ) -> ChunkOut:
        """Calls a chunk on one of the ways, for the first time or again.

        `out` has the calls each chunk is out with, and `made` every call the
        job process made for a chunk, in the order it made them. A chunk that
        is called again has the new call in the place of the one before, or
        beside the others it is out with. One that is called ahead of its
        turn is not watched for the next way: it has no place to go on with.
        """
        call = call_of(chunk, way, beside_the_others)
        with noting:
            made.setdefault(chunk, []).append(call)
            if held is None:
                held = ChunkOut(
                    [],
                    partial(ended, chunk),
                    partial(left_to_its_other_calls, chunk),
                    partial(failed_with_each, chunk),
                )
            held.calls = [*held.calls, call] if beside_the_others else [call]
            out[chunk] = held
            if second and way + 1 < len(ways) and not ahead_of_its_turn:
                second.went(call.id, way)
            return held

    def start(chunk: Chunk) -> ChunkCall:
        """Hands a chunk out: into a place, or ahead of its turn where the places say so.

        A chunk that goes out ahead is called with the first card alone and
        is not told as called: no worker is asked for it, and the status does
        not count it among the chunks that wait for one.
        """
        with noting:
            as_said = to_go_out.pop(0) if to_go_out else None
            if as_said:
                places.is_taken(as_said)
            way = as_said.way if as_said else places.way_of_the_next_chunk()
            is_ahead = bool(as_said and as_said.ahead)
        if is_ahead:
            say(
                job_id,
                of_chunk(
                    chunk, f"{CALLED_AHEAD} {ways[way].asked}, {FOR_ONE_THAT_COMES}"
                ),
            )
        held = goes_out(chunk, way, ahead_of_its_turn=is_ahead)
        with noting:
            if is_ahead:
                ahead.add(chunk)
            else:
                to_tell_as_called.append(chunk)
            handed_out.add(chunk)
        return held

    def is_watched_no_longer(call: CallOut) -> None:
        if second:
            second.ended(call.id)

    def out_with(call_id: str) -> tuple[Chunk, ChunkOut] | None:
        """The chunk that is out with this call, and the calls it is out with."""
        for chunk, held in out.items():
            if any(call.id == call_id for call in held.calls):
                return chunk, held
        return None

    def taken_from_its_worker(chunk: Chunk, call: CallOut) -> None:
        """Ends a call: one that a worker has is stopped with its container, the other withdrawn.

        Which it is, is what the job process saw of the call's start. The
        container is the one Modal lists for the call, and is looked for
        again where the call was withdrawn and a container takes it late.
        """
        stop([call.call])
        is_out_no_longer(chunk, call)

    def is_out_no_longer(chunk: Chunk, call: CallOut) -> None:
        """A call of a chunk is out no longer, and the containers that held it are stopped."""
        is_watched_no_longer(call)
        ended_beside_another.add(call.id)
        with noting:
            if not starts or starts.has_started(chunk, call.id):
                cancelled_calls.append(call.id)
                had_a_worker.add(call.id)
            elif free:
                free.withdrawn(call.id)
        if starts:
            starts.is_out_no_longer(chunk, call.id)

    def left_to_its_other_calls(
        chunk: Chunk, call: CallOut, failure: Exception
    ) -> None:
        """A call of a chunk failed while the chunk is out with others: it is left to those.

        That a call failed is what Modal answers for a call the job process
        made, after Modal tried it as often as the worker function says. The
        chunk is not called with that card again. Unless a worker has started
        on another of its calls, it waits for a worker again.
        """
        with noting:
            others = [ways[other.way].asked for other in out[chunk].calls]
        say(
            job_id,
            of_chunk(
                chunk,
                f"the call {ways[call.way].asked} {CALL_FAILED} {in_a_line(failure)}. "
                f"{LEFT_TO} {' and '.join(others)} {AND_IS_LEFT_TO_IT}",
            ),
        )
        is_out_no_longer(chunk, call)
        if starts:
            starts.has_no_worker(chunk)

    def failed_with_each(
        chunk: Chunk, gone: Sequence[tuple[CallOut, Exception]]
    ) -> Exception:
        """The failure of a chunk whose last call failed: of several calls, each with its card."""
        if len(gone) == 1:
            return gone[0][1]
        return FailedOnItsCardsError(
            "; then ".join(
                f"{ways[call.way].asked}: {in_a_line(failure)}"
                for call, failure in gone
            )
        )

    def failed_before_the_wait() -> str:
        """What a chunk that is out had failed with, for the failure of a job that stood still."""
        for chunk, held in out.items():
            for call, failure in held.gone:
                return (
                    f" Before the wait, frames {chunk.start} to {chunk.end} had failed "
                    f"{ways[call.way].asked}: {in_a_line(failure)}"
                )
        return ""

    def ended(chunk: Chunk, call: CallOut) -> None:
        """A chunk is out no longer: this call of it gave its result.

        The other calls the chunk was out with are ended.
        """
        places.is_left(call.way)
        ended_on.add(call.way)
        held = out.pop(chunk, None)
        ahead.discard(chunk)
        is_watched_no_longer(call)
        for other in held.calls if held else ():
            if other is not call:
                taken_from_its_worker(chunk, other)

    def call_of_the_start(began: Started) -> CallOut:
        """The call a worker started on, among the calls made for its chunk."""
        of_the_chunk = made[began.chunk]
        named = [call for call in of_the_chunk if call.id == began.call]
        return (named or of_the_chunk)[-1]

    def way_of(began: Started) -> int:
        """The way of the call a worker started on."""
        return call_of_the_start(began).way

    def counts_from(call: str, started: float, until: float, price: float) -> None:
        """Counts a call as at work from then, or from sooner than it was counted.

        What was counted for a call is never taken back: a later word of a
        sooner start adds the seconds between, and one of a later start adds
        nothing.
        """
        before = counted_from.get(call)
        if before is None or started < before:
            meter.add((until if before is None else before) - started, price)
            counted_from[call] = started

    def counts_the_start_a_mark_tells(began: Started) -> None:
        """Counts a worker from the start its mark tells, where Modal's list has not told a sooner one.

        A mark is what a worker wrote. Its time can raise the count, by the
        seconds it puts the start before what was counted, and never lowers it.
        Whether the container is a new one is the mark's word too, until
        Modal's list has named the containers of the call.
        """
        its_call = call_of_the_start(began)
        price = ways[its_call.way].second
        if by_modal:
            now = clock()
            counts_from(its_call.id, now - began.seconds, now, price)
            if its_call.id in container_by_modal:
                return
            new_by_its_mark[its_call.id] = began.in_a_new_container
        else:
            meter.add(began.seconds, price)
        if began.in_a_new_container:
            meter.add_containers(1, price)

    def counts_the_start_modal_lists(told: ByModal) -> None:
        """Counts a call from the start Modal's list gives it, whatever its worker wrote.

        A call that is out and has no mark is at work from here on, for the
        count. One that is out no longer is counted up to when it left. A
        container Modal names that it named for no call before is a new one,
        also where a mark said otherwise.
        """
        way = way_of_a_call.get(told.call)
        if way is None:
            return
        price = ways[way].second
        until = clock() if told.left is None else told.left
        counts_from(told.call, min(told.started, until), until, price)
        if told.left is None:
            at_work_by_modal.add(told.call)
        new = told.containers - containers_by_modal
        containers_by_modal.update(told.containers)
        container_by_modal.add(told.call)
        counted_by_its_mark = 1 if new_by_its_mark.get(told.call) else 0
        if len(new) > counted_by_its_mark:
            meter.add_containers(len(new) - counted_by_its_mark, price)

    def holds_for_the_calls_that_wait() -> None:
        """Holds a container's start and stay of the limit for each call that is out and has none.

        A call has a container once Modal's list names one for it, or once the
        mark of its worker has put a new container into the count: its hold is
        that counted container then. A mark that names a container counted
        already counts nothing, so the hold of its call stays. What is counted
        and held together so never falls by what a worker wrote.

        Where Modal does not answer, the calls it has not named go on holding.
        """
        if not by_modal:
            return
        with noting:
            waiting = [
                call.way
                for held in out.values()
                for call in held.calls
                if call.id not in container_by_modal
                and not new_by_its_mark.get(call.id)
            ]
        meter.holds_for(len(waiting), together([ways[way].second for way in waiting]))

    def ways_counted() -> list[int]:
        """The way of each call that is out and at work, by its worker's mark or by Modal's list."""
        return [
            call.way
            for chunk, held in out.items()
            for call in held.calls
            if not starts
            or starts.has_started(chunk, call.id)
            or call.id in at_work_by_modal
        ]

    def started_by_now() -> Collection[Chunk] | None:
        """The chunks a worker wrote that it started on, read now. None when that cannot be read."""
        if not started:
            return ()
        try:
            return {
                chunk
                for chunk in started()
                if not starts or starts.is_of_its_call(chunk)
            }
        except Exception as error:
            say(job_id, f"{STARTS_NOT_READ} {error!r}")
            return None

    told_more_wait: set[int] = set()

    def no_place_to_go_on_with(call_ids: Sequence[str]) -> Collection[str]:
        """Of the calls of chunks that wait for the first card alone, those no place is free for.

        Such a chunk takes a place when it goes on to the next card: a
        container is asked for it. Where the job calls chunks ahead of their
        turn, more can wait for the first card than it has places.
        """
        if not chunks_wait_ahead:
            return ()
        return places.with_room(chunks_out(), call_ids)[1]

    def call_again_the_next_way(call_ids: Sequence[str]) -> None:
        """Calls again the chunks that no worker took, and leaves the others where they are.

        Modal's list is some seconds behind, so right before the calls are
        withdrawn the job process reads which chunks a worker wrote that it
        started on. Such a chunk stays with its worker. A worker that writes
        this of a chunk it does not have keeps that chunk waiting for a worker
        the way it was asked for, in its own job, and does nothing else.

        All the calls are withdrawn first and then made again, so that a
        worker has as little time as can be to take one in between.
        """
        waiting = [
            (call_id, *found)
            for call_id in call_ids
            if (found := out_with(call_id))
            and not found[1].has_ended()
            and out_with(call_id)
        ]
        if not waiting:
            return
        have_started = started_by_now()
        if have_started is None:
            for call_id, _, _ in waiting:
                second.waits_again(call_id)
            return
        again: list[tuple[Chunk, int, ChunkOut]] = []
        no_place_for = no_place_to_go_on_with(
            [
                call_id
                for call_id, chunk, held in waiting
                if chunk not in have_started
                and all(call.way == FIRST_WAY for call in held.calls)
            ]
        )
        for call_id, chunk, held in waiting:
            way = held.calls[-1].way
            if call_id in no_place_for:
                second.waits_again(call_id)
                continue
            more_wait = second.waited_sooner(call_id)
            if more_wait and way not in told_more_wait:
                told_more_wait.add(way)
                say(
                    job_id,
                    f"{more_wait.waiting} {CHUNKS_WAIT} {ways[way].asked} and "
                    f"{more_wait.came} {HAVE_COME}, so each is called "
                    f"{ways[way + 1].asked} after {next_card_sooner_seconds:g} "
                    f"seconds and not {next_way_seconds:g}",
                )
            if chunk in have_started:
                say(
                    job_id,
                    of_chunk(
                        chunk,
                        f"{TAKEN_MEANWHILE}, so it is not called again "
                        f"{ways[way + 1].asked}",
                    ),
                )
                continue
            stays = f", {STAYS_CALLED} {ways[way].asked}" if next_card_beside else ""
            say(
                job_id,
                of_chunk(
                    chunk,
                    f"{NO_WORKER_TOOK_IT} "
                    f"{next_card_sooner_seconds if more_wait else next_way_seconds:g} "
                    "seconds "
                    f"{ways[way].asked}, so it is called again "
                    f"{ways[way + 1].asked}{stays}",
                ),
            )
            if not next_card_beside:
                held.cancel()
                if free:
                    free.withdrawn(call_id)
            again.append((chunk, way + 1, held))
        for chunk, way, held in again:
            goes_out(chunk, way, held, beside_the_others=next_card_beside)

    frames_looked: list[float] = []
    frames_found: list[Collection[int]] = []

    def one_frame_left(chunk: Chunk) -> bool:
        """Whether storage has every frame of a chunk but one, or all, read every two seconds."""
        if not frames_looked or clock() - frames_looked[-1] >= FRAMES_LOOK_SECONDS:
            frames_looked.append(clock())
            frames_found.clear()
            try:
                frames_found.append(rendered_frames(job_id, spec, frame_keys()))
            except Exception as error:
                say(job_id, f"{FRAMES_NOT_READ} {error!r}")
        if not frames_found:
            return False
        left = [frame for frame in chunk.frames if frame not in frames_found[0]]
        return len(left) <= 1

    def ends_a_call(chunk: Chunk, held: ChunkOut, call: CallOut, why: str) -> None:
        """Ends one call of a chunk that stays out with another."""
        with noting:
            held.calls = [other for other in held.calls if other is not call]
        say(job_id, of_chunk(chunk, f"{why} {ways[call.way].asked} {IS_ENDED}"))
        taken_from_its_worker(chunk, call)

    def one_worker_for_a_chunk() -> None:
        """Leaves a chunk that is out with several cards to the fastest card that has it.

        A chunk that went on to the next card stays called with the card
        before, so a worker with that card that comes, or one that is free,
        takes it. The job process knows the card of each call, since it made
        the call, and which call a worker has from the start the worker wrote,
        which names its call. A start that names no call ends nothing.

        - The call of a slower card is ended once a faster card has started
          on the chunk. That call leaves its place on its way: where the
          faster worker had a place of its own, that place is free now and
          gets a chunk with the slower card alone, which is not taken over in
          its turn. Where the faster worker is new, no place is free, and
          the places forget it.
        - The call of a faster card is ended while it waits, once the worker
          with the slower card has one frame of the chunk left: that worker
          ends the chunk sooner than another would that has to start.

        Each ends a call of the same chunk, and the chunk stays out with the
        call of the worker that has it.
        """
        if not starts or not next_card_beside:
            return
        for chunk, held in list(out.items()):
            has_it = [
                call for call in held.calls if starts.named_its_start(chunk, call.id)
            ]
            if len(held.calls) < 2 or not has_it:
                continue
            fastest = min(has_it, key=attrgetter("way"))
            with_its_card = f"a worker {ways[fastest.way].asked}"
            for call in held.calls:
                if call.way > fastest.way:
                    ends_a_call(chunk, held, call, f"{with_its_card} {FASTER_HAS_IT}")
                    places.is_left(call.way)
            if any(call.way < fastest.way for call in held.calls) and one_frame_left(
                chunk
            ):
                for call in held.calls:
                    if call.way < fastest.way:
                        ends_a_call(
                            chunk, held, call, f"{with_its_card} {ONE_FRAME_LEFT}"
                        )

    def gives_free_places_to_chunks_that_wait_ahead() -> None:
        """Calls a chunk that waits ahead of its turn with a later card, where a place is free.

        Such a chunk is not watched for the next way, so nothing else gives it one.

        - When no chunk is left to hand out, a place that a worker on a later
          card left goes to the chunk that waits longest: that worker takes it.
        - A place that stays free for the seconds a chunk waits for its card
          goes to the chunk that waits longest, with the next card: the worker
          of the first card it was kept for did not come back.
        """
        if not chunks_wait_ahead or not second:
            return
        waiting = [chunk for chunk in waits_for_the_first_alone() if chunk in ahead]
        places_free = places.free(chunks_out())
        if not waiting or not places_free or to_go_out:
            free_since.clear()
            return
        if not free_since:
            free_since.append(clock())
        line_is_empty = len(handed_out) == len(chunks)
        left_on_a_later = [way for way in places.left if way != FIRST_WAY]
        if line_is_empty and left_on_a_later:
            for chunk, way in zip(waiting, left_on_a_later[:places_free], strict=False):
                places.left.remove(way)
                goes_on_from_ahead(chunk, way, NO_CHUNK_LEFT)
            free_since.clear()
        elif clock() - free_since[0] >= next_way_seconds and len(ways) > 1:
            goes_on_from_ahead(
                waiting[0],
                FIRST_WAY + 1,
                f"{PLACE_WAS_FREE} {next_way_seconds:g} {SO_CALLED}",
            )
            free_since.clear()

    def goes_on_from_ahead(chunk: Chunk, way: int, why: str) -> None:
        """A chunk that waited for the first card alone takes a place: it is called with a later card as well."""
        say(job_id, of_chunk(chunk, f"{why} {ways[way].asked} {AS_WELL}"))
        with noting:
            if chunk in ahead:
                ahead.discard(chunk)
                to_tell_as_called.append(chunk)
        goes_out(chunk, way, out[chunk], beside_the_others=True)

    def ways_out() -> list[int]:
        """The way of each call that is out."""
        return [call.way for held in out.values() for call in held.calls]

    def first_ways_out() -> list[int]:
        """For each chunk that is out, the first of the ways it is out on."""
        return [min(call.way for call in held.calls) for held in out.values()]

    def first_ways_of_the_places() -> list[int]:
        """The first way of each chunk that is out, for as many chunks as the job has places.

        The chunks that wait ahead of their turn are out beyond the places. A
        container that comes for one takes the place of a slower worker, so
        the functions of the job need no more containers for them: the first
        ways are counted first, and no more than the job has workers.
        """
        return sorted(first_ways_out())[: places.workers]

    def ways_at_work() -> list[int]:
        """The way of each chunk that is out and that a worker has started on."""
        return [
            call.way
            for chunk, held in out.items()
            for call in held.calls
            if not starts or starts.has_started(chunk, call.id)
        ]

    def renders_now() -> list[Renders]:
        """The chunks that are out, each with the workers whose start names a call made for it."""
        if not starts:
            return []
        return [
            Renders(
                chunk,
                [
                    (since, asks[call.way].gpu)
                    for call in held.calls
                    if (since := starts.seconds_since_named(chunk, call.id)) is not None
                ],
            )
            for chunk, held in out.items()
        ]

    def start_again_now() -> list[Chunk]:
        """The chunks that were taken from a worker and have not gone out again."""
        return [chunk for chunk in taken_from_a_worker if chunk not in out]

    def wait_now(rendering: Sequence[Renders]) -> list[Chunk]:
        """The chunks no worker has: those that are out with none, and those to go out."""
        with_a_worker = {renders.chunk for renders in rendering if renders.workers}
        with_a_worker.update(start_again_now())
        return [
            chunk
            for chunk in chunks
            if chunk not in with_a_worker and (chunk in out or chunk not in handed_out)
        ]

    def gpus_of_the_workers() -> list[str]:
        """The cards workers of the job have had, in the order the job asks for them.

        Those are the cards of the chunks a worker was seen to start on. Where
        none was seen, they are the cards of the chunks that are out or done.
        """
        had = had_a_worker_on or {*ways_out(), *ended_on}
        return [asks[way].gpu for way in sorted(had) if asks[way].gpu]

    def tells_what_later_chunks_take() -> bool:
        """Whether the estimate can say what the chunks to come take.

        One made from a chunk of one frame cannot: that frame had the start of
        a new container in it. It can once a later chunk has told its time.
        """
        return bool(estimates) and (estimates[-1].frames > 1 or len(estimates) > 1)

    def chunks_out() -> ChunksOut:
        """What the chunks that are out are doing, by the calls made for them and the starts seen."""
        on_the_first = on_a_later = for_a_later = for_the_first_alone = first_waits = 0
        for chunk, held in out.items():
            taken = [
                call.way for call in held.calls if starts.has_started(chunk, call.id)
            ]
            first_waits += any(
                call.way == FIRST_WAY and not starts.has_started(chunk, call.id)
                for call in held.calls
            )
            if taken:
                on_the_first += min(taken) == FIRST_WAY
                on_a_later += min(taken) != FIRST_WAY
            elif any(call.way != FIRST_WAY for call in held.calls):
                for_a_later += 1
            else:
                for_the_first_alone += 1
        return ChunksOut(
            on_the_first, on_a_later, for_a_later, for_the_first_alone, first_waits
        )

    def waits_for_the_first_alone() -> list[Chunk]:
        """The chunks no worker has that are called with the first card alone, the one called first first."""
        return [
            chunk
            for chunk, held in out.items()
            if all(call.way == FIRST_WAY for call in held.calls)
            and not any(starts.has_started(chunk, call.id) for call in held.calls)
        ]

    def may_be_out() -> int:
        """How many chunks may be out now.

        A job that calls a chunk with several cards asks its places which
        chunks go out next: `start` hands them out as the places said.
        """
        one_alone = bool(alone) and not tells_what_later_chunks_take()
        with noting:
            to_go_out.clear()
            if not chunks_wait_ahead or one_alone:
                return places.for_chunks(one_alone=one_alone)
            to_go_out.extend(places.next_chunks(chunks_out()))
            return len(out) + len(to_go_out)

    def at_work(rendering: Sequence[Chunk]) -> int:
        if starts:
            return sum(chunk in starts.started_at for chunk in rendering)
        return len(rendering)

    def longest_at_work(rendering: Sequence[Chunk]) -> tuple[Chunk, float] | None:
        if starts:
            return starts.longest_at_work(rendering)
        return rendering[0], clock() - began

    def has_stored_a_frame(rendering: Sequence[Chunk]) -> bool:
        try:
            return with_a_frame(rendering)
        except Exception as error:
            say(job_id, f"{FRAMES_NOT_LOOKED_FOR} {error!r}")
            return False

    def to_wait_for_the_estimate(rendering: Sequence[Chunk]) -> Sequence[Chunk]:
        """The chunks to take from their workers when the job is too heavy for all of them.

        The job process looks once: when its share of the limit is spent, a
        quarter for up to four workers and more for more, and the worker that
        started first has been at work for a minute. A job on four workers
        that has a frame by then has its three within the limit. One that has
        none goes on with that worker alone, so that what is left of the limit
        goes to the three frames of one chunk.
        """
        share = share_with_all_workers(at_work(rendering))
        if (
            looked_for_a_frame
            or estimates
            or len(rendering) < 2
            or not meter.has_spent(share)
        ):
            return ()
        first = longest_at_work(rendering)
        if first is None or first[1] < SECONDS_WITH_ALL_WORKERS:
            return ()
        looked_for_a_frame.append(clock())
        if has_stored_a_frame(rendering):
            return ()
        kept = first[0]
        others = [chunk for chunk in rendering if chunk != kept]
        alone.append(kept)
        say(job_id, of_chunk(kept, f"{in_words_of(share)} {GOES_ON_ALONE}"))
        for chunk in others:
            was_at_work = starts.longest_at_work([chunk]) if starts else None
            taken_back.append(was_at_work[1] if was_at_work else 0.0)
            if was_at_work:
                taken_from_a_worker.append(chunk)
            places.is_left(out[chunk].calls[-1].way)
            comes_back(chunk)
        forget_the_marks_of(others)
        return others

    def comes_back(chunk: Chunk) -> None:
        """A chunk is taken from its worker and waits to be handed out again.

        Its calls are told as cancelled, so that the containers Modal lists
        for them are stopped, and its start is forgotten.
        """
        held = out.pop(chunk)
        ahead.discard(chunk)
        ended_on.add(held.calls[-1].way)
        for call in held.calls:
            is_watched_no_longer(call)
            cancelled_calls.append(call.id)
            if not starts or starts.has_started(chunk, call.id):
                had_a_worker.add(call.id)
        if starts:
            starts.came_back(chunk)
        handed_out.discard(chunk)

    def forget_the_marks_of(came_back: Sequence[Chunk]) -> None:
        try:
            forget(came_back)
        except LinkInTheWayError as found:
            raise found_a_link() from found
        except Exception as error:
            say(job_id, f"{MARKS_NOT_REMOVED} {error!r}")

    def with_no_container(of_the_first_card: Mapping[str, Chunk]) -> Collection[Chunk]:
        """Of the chunks a worker of the first card started on, those whose call no container runs now.

        Modal ends a container now and then and runs its call again by
        itself, when a container is free. The start its worker wrote stays,
        so the chunk would go on counting as one a worker has, and a
        container of the first card that comes in its place would be one
        worker too many: a slower worker would be ended for a worker that is
        not there.

        Asked of Modal alone, for calls the job process made, at most every
        `GONE_LOOK_SECONDS`, and only when the starts say one worker too
        many. The answer can only keep a worker from being ended. When Modal
        does not answer, the workers count by their starts, as before.
        """
        if not no_container_runs or not of_the_first_card:
            return ()
        if asked_what_runs and clock() - asked_what_runs[-1][0] < GONE_LOOK_SECONDS:
            none_runs = asked_what_runs[-1][1]
        else:
            try:
                first_card = id_of(ways[FIRST_WAY].function)
                listed = calls_to_list(workers)
                none_runs = frozenset(
                    no_container_runs(first_card, listed, set(of_the_first_card))
                )
            except Exception as error:
                if not_asked_what_runs[-1:] != [repr(error)]:
                    say(job_id, f"{NOT_ASKED_WHAT_RUNS} {error!r}")
                not_asked_what_runs.append(repr(error))
                return ()
            asked_what_runs[:] = [(clock(), none_runs)]
        gone = {
            call: chunk
            for call, chunk in of_the_first_card.items()
            if call in none_runs
        }
        for call in sorted(gone.keys() - told_no_container_runs):
            told_no_container_runs.add(call)
            say(job_id, of_chunk(gone[call], NO_CONTAINER_RUNS_IT))
        return list(gone.values())

    def to_make_room_for_the_first_card() -> Sequence[Chunk]:
        """The chunks to take from their workers when the job has more workers than it may.

        A container of the first card that comes takes a chunk that waited
        ahead of its turn. Unless it had a place before, the job then has one
        worker more than it may, and the places say which is ended: the one
        on the slowest card that started last. Its chunk waits to be handed
        out again, with the frames it stored.

        Who has a chunk is taken from the starts that name a call the job
        process made for that chunk, and from nothing else a worker wrote.
        Before a worker is ended, a chunk of the first card whose call Modal
        says no container runs is taken out of that count.
        """
        one_alone = bool(alone) and not tells_what_later_chunks_take()
        if not chunks_wait_ahead or one_alone:
            return ()
        has: list[HasAChunk] = []
        of_the_first_card: dict[str, Chunk] = {}
        for chunk, held in out.items():
            named = [
                (call.way, since, call.id)
                for call in held.calls
                if (since := starts.seconds_since_named(chunk, call.id)) is not None
            ]
            if named:
                way, since, call_id = min(named)
                has.append(HasAChunk(chunk, way, since))
                if way == FIRST_WAY:
                    of_the_first_card[call_id] = chunk
        if not places.to_end(has):
            return ()
        gone = with_no_container(of_the_first_card)
        has = [worker for worker in has if worker.chunk not in gone]
        to_end = places.to_end(has)
        if not to_end:
            return ()
        came = min(has, key=attrgetter("way", "seconds"))
        say(
            job_id,
            of_chunk(
                came.chunk,
                f"a worker {ways[came.way].asked} {TOOK_ONE_AHEAD} {len(has)} "
                f"{ONE_MORE_THAN_MAY} {places.workers}",
            ),
        )
        ended = [worker.chunk for worker in to_end]
        for worker in to_end:
            say(
                job_id,
                of_chunk(
                    worker.chunk, f"the worker {ways[worker.way].asked} {STARTED_LAST}"
                ),
            )
            comes_back(worker.chunk)
        forget_the_marks_of(ended)
        return ended

    def to_wait_again(rendering: Sequence[Chunk]) -> Sequence[Chunk]:
        """The chunks to take from their workers: for the estimate, or for a card that came."""
        for_the_estimate = to_wait_for_the_estimate(rendering)
        return [*for_the_estimate, *to_make_room_for_the_first_card()]

    def with_what_is_left(estimate: Estimate) -> Estimate:
        left = max(0.0, estimate.seconds - ran())
        return replace(estimate, left=round(left, 1))

    def keep_once(estimate: Estimate) -> None:
        """Keeps an estimate, unless it is the one that was kept last."""
        if kept_last and kept_last[-1] == estimate:
            return
        keep(estimate)
        kept_last.append(estimate)

    def is_asked_for_its_first_frame(chunk: Chunk, way: int) -> bool:
        """Whether the worker of a call is to tell when its first frame was written.

        It is where its card has told nothing, and where the job has no
        estimate and the chunk would tell its frame times only when it ends.
        """
        before_the_estimate = not estimates and not at_a_first_frame
        return its_card_has_not_told(way) or (
            before_the_estimate and tells_when_it_ends(chunk)
        )

    def shown_at_a_first_frame() -> None:
        """Makes an estimate from the first frame of a worker, for the status, until a chunk has told.

        A job whose chunks have two or three frames has no frame times until
        a chunk ends. The first frame of a worker comes sooner. Its time is
        taken for a frame, start and all, as the one frame of a chunk of one
        is, so the estimate is too high by the start of a worker for every
        further frame of a chunk. It is kept as one made from a first frame,
        once, and stops no job: the stop is for the estimate from a chunk
        that has told.
        """
        if at_a_first_frame:
            return
        may_tell = [chunk for chunk in chunks if tells_when_it_ends(chunk)]
        if not may_tell:
            return
        try:
            times = [
                written_after
                for chunk, (written_after, named) in first_frames_by_chunk(
                    may_tell
                ).items()
                if any(call.id == named for call in made.get(chunk, ()))
            ]
            if not times:
                return
            at_a_first_frame.append(min(times))
            rendering = renders_now()
            estimate = estimate_now([at_a_first_frame[0]], rendering)()
            keep_once(replace(with_what_is_left(estimate), first_frame=True))
        except Exception as error:
            if not_made_at_a_first_frame[-1:] != [repr(error)]:
                say(job_id, f"{NOT_ESTIMATED_AT_A_FIRST_FRAME} {error!r}")
            not_made_at_a_first_frame.append(repr(error))

    def estimate_now(
        stored_after: Sequence[float], rendering: Sequence[Renders]
    ) -> Callable[..., Estimate]:
        """The estimate of the whole job from these frame times, as the job stands now."""
        return partial(
            estimate_from,
            spec,
            stored_after,
            ran(),
            workers,
            of_one_among([ways[way].second for way in ways_at_work()], of_a_worker),
            of_the_job_process,
            meter.spent,
            meter.containers,
            seconds_outside=meter.seconds_outside,
            at_work=meter.worker_seconds - sum(taken_back) if starts else None,
            to_start_again=len(taken_back),
            rendering=rendering,
            again=start_again_now(),
            waiting=wait_now(rendering),
        )

    def its_card_has_not_told(way: int) -> bool:
        """Whether a call this way is for a card none of whose chunks has told its frame times."""
        return several_cards and asks[way].gpu not in told_by_card

    def what_cards_told() -> bool:
        """Takes what a chunk told of its frames for its card, once for each card. True for a new card.

        The card is the card of the call the worker named with its frame
        times, where the job process made that call for that chunk. Frame
        times that name no such call tell no card. Only chunks on which a
        worker with a card that has not told has started are read.
        """
        if not several_cards:
            return False
        may_tell = {
            chunk
            for chunk, cards in cards_started.items()
            if not cards <= told_by_card.keys()
        }
        if not may_tell:
            return False
        new = False
        for chunk, (times, named) in frame_times_by_chunk(may_tell).items():
            its_calls = made.get(chunk, ())
            cards = {asks[call.way].gpu for call in its_calls if call.id == named}
            if cards and cards.isdisjoint(told_by_card):
                told_by_card.update(dict.fromkeys(cards, times))
                new = True
        return new

    def what_first_frames_tell() -> bool:
        """Takes the first frame of a worker for its card, until a chunk on that card has told. True for a new card.

        A chunk tells its frame times after three frames, or when it ends
        where it has fewer. Until then the first frame of a worker says what
        its card takes for a frame: the time it was written after, less the
        start the first chunk measured. That is for the seconds alone. The
        cost of an estimate is made from the times a chunk has told, never
        from these.
        """
        if not several_cards:
            return False
        known = told_by_card.keys() | at_its_first_frame.keys()
        may_tell = {
            chunk for chunk, cards in cards_started.items() if not cards <= known
        }
        if not may_tell:
            return False
        new = False
        for chunk, (written_after, named) in first_frames_by_chunk(may_tell).items():
            its_calls = made.get(chunk, ())
            cards = {asks[call.way].gpu for call in its_calls if call.id == named}
            times = as_told_from_a_first_frame(written_after, told[0])
            if cards and times and cards.isdisjoint(known):
                at_its_first_frame.update(dict.fromkeys(cards, times))
                known = told_by_card.keys() | at_its_first_frame.keys()
                new = True
        return new

    def say_not_made_again(error: Exception) -> None:
        if not_made_again[-1:] != [repr(error)]:
            say(job_id, f"{SECONDS_NOT_MADE_AGAIN} {error!r}")
        not_made_again.append(repr(error))

    def told_at_a_first_frame() -> bool:
        """Whether a first frame told a new card. One that cannot be read tells none, and holds nothing up."""
        try:
            return what_first_frames_tell()
        except Exception as error:
            say_not_made_again(error)
            return False

    def with_the_seconds_now(estimate: Estimate) -> Estimate:
        """The estimate with its seconds for the workers the job has now. Its cost stays."""
        rendering = renders_now()
        left = seconds_until_the_end(
            len(spec.frames),
            told[0],
            rendering,
            start_again_now(),
            wait_now(rendering),
            later_starts[-1] if later_starts else 0.0,
            writes[-1],
            {**at_its_first_frame, **told_by_card},
        )
        if left is None:
            return estimate
        at_work = sum(len(renders.workers) for renders in rendering)
        most_at_work[0] = max(most_at_work[0], at_work)
        return replace(estimate, seconds=round(ran() + left), left=round(left, 1))

    def stands(estimate: Estimate) -> None:
        """Takes an estimate as the one that stands, with its cost by card where a second card has told.

        The cost by card is each worker at the time and the price of its own
        card. It is worked out when a card other than the first has told, and
        for the estimate a job makes after that.
        """
        cost = cost_by_card_now()
        if cost is None:
            standing.append((estimate, False))
        else:
            standing.append((replace(estimate, cost=round(cost, 4)), True))

    def cost_by_card_now() -> float | None:
        """The cost of the whole job by card, as the job stands now. None until a second card has told."""
        return cost_as_laid_out(told[0]) if len(told_by_card) > 1 else None

    def cost_as_laid_out(stored_after: Sequence[float]) -> float | None:
        """What the job has cost and what its chunks still cost, as the seconds lay them out. None where no chunk renders.

        `stored_after` is what a card that has told nothing is taken at.
        Everything in it is the job process's own: what it has counted, the
        calls it made, and the seconds on its own clock since it found the
        start of each worker.
        """
        rendering = renders_now()
        return cost_by_card(
            spec,
            stored_after,
            rendering,
            told_by_card,
            {ask.gpu: ask.second for ask in asks},
            of_one_among([ways[way].second for way in ways_at_work()], of_a_worker),
            of_the_job_process,
            workers,
            meter.spent,
            meter.containers,
            start_again_now(),
            wait_now(rendering),
            later_starts[-1] if later_starts else 0.0,
            writes[-1] if writes else 0.0,
            meter.seconds_outside,
        )

    def what_the_whole_costs() -> str:
        """What the whole job costs at the rate known when its cost limit stops it, for its failure to say.

        The rate is what a frame took on each card where a second card has
        told, else what the frames of the first chunk took, else the first
        frame of a worker, which has its start in it and so is too high. Until
        a frame has told there is none, and the failure says none.

        The figure is what the job process has counted, and what its chunks
        still take at that rate as the seconds lay them out, by its own clock.
        Nothing a worker wrote is read for it beyond those frame times: not
        the frames in storage. The estimate that is kept for the status is
        that figure, marked as from a first frame where it is.
        """
        if not told and not at_a_first_frame:
            return ""
        from_a_first_frame = not told
        stored_after = told[0] if told else [at_a_first_frame[0]]
        estimate = estimate_now(stored_after, renders_now())()
        laid_out = cost_as_laid_out(stored_after)
        if laid_out is not None:
            estimate = replace(estimate, cost=round(laid_out, 4))
        if from_a_first_frame:
            estimate = replace(estimate, first_frame=True)
        keeps_at_the_limit(estimate)
        took = (
            what_a_frame_took_by_card(told_by_card)
            if len(told_by_card) > 1
            else what_the_frames_took(estimate, gpus_of_the_workers())
        )
        return the_whole_costs(took, estimate.cost, at_most=from_a_first_frame)

    def keeps_at_the_limit(estimate: Estimate) -> None:
        """Keeps the estimate made when the cost limit stops the job. One that cannot be kept changes nothing."""
        try:
            keep_once(with_what_is_left(estimate))
        except Exception as error:
            say(job_id, f"{NOT_KEPT_AT_THE_LIMIT} {error!r}")

    meter.the_whole_costs = what_the_whole_costs

    def stop_above_the_limit() -> None:
        """Fails a job whose estimate that stands is above its cost limit, once it may be stopped by one."""
        may_stop = not later_chunks or tells_what_later_chunks_take()
        estimate, by_card = standing[-1]
        if not may_stop or spec.max_cost is None or estimate.cost <= spec.max_cost:
            return
        if by_card:
            raise above_the_limit_by_card(estimate.cost, spec.max_cost, told_by_card)
        raise above_the_limit(estimate, spec.max_cost, gpus_of_the_workers())

    def seconds_again() -> None:
        """Makes the seconds of the estimate again when more workers render or a card has told.

        When a card other than the first has told, the cost is made again as
        well, by card, and a job whose cost is then above its limit is
        stopped. In every other case the cost stays and no job is stopped.
        """
        if not estimates or not starts:
            return
        if looked_again and clock() - looked_again[-1] < FRAME_TIMES_LOOK_SECONDS:
            return
        looked_again.append(clock())
        a_card_told = False
        try:
            a_card_told = what_cards_told()
            if a_card_told:
                stands(estimates[-1])
            a_first_frame_told = told_at_a_first_frame()
            at_work = sum(len(renders.workers) for renders in renders_now())
            if a_card_told or a_first_frame_told or at_work > most_at_work[0]:
                keep_once(with_the_seconds_now(standing[-1][0]))
        except Exception as error:
            say_not_made_again(error)
            return
        if a_card_told:
            stop_above_the_limit()

    def estimate() -> None:
        if looked and clock() - looked[-1] < FRAME_TIMES_LOOK_SECONDS:
            return
        looked.append(clock())
        if first:
            start = later_start(starts.later, told[0])
            if start is None:
                return
            later_starts.append(start)
            writes.append(write_seconds())
            estimates.append(
                with_what_is_left(first[0](later_start=start, write=writes[-1]))
            )
        else:
            stored_after = frame_times()
            if stored_after is None:
                shown_at_a_first_frame()
                return
            told.append(stored_after)
            first.append(estimate_now(stored_after, renders_now()))
            writes.append(write_seconds())
            estimates.append(with_what_is_left(first[0](write=writes[-1])))
        stands(estimates[-1])
        keep_once(with_the_seconds_now(standing[-1][0]))
        stop_above_the_limit()

    def estimate_once_the_chunks_have_ended() -> None:
        """Gives a job that has no estimate one, when its last chunk has ended.

        The chunks of a short job can all end between two looks for frame
        times. Nothing is left to render then, so the estimate is what the job
        has cost and the video, and it stops nothing.
        """
        try:
            stored_after = frame_times()
            if stored_after is None:
                return
            rendered = estimate_from(
                spec,
                stored_after,
                ran(),
                workers,
                of_a_worker,
                of_the_job_process,
                meter.spent,
                meter.containers,
                seconds_outside=meter.seconds_outside,
                frames_left=0,
            )
            keep(with_what_is_left(rendered))
        except Exception as error:
            say(job_id, f"{NO_ESTIMATE_AT_THE_END} {error!r}")

    def count_what_modal_measured() -> None:
        """Takes the workers at the cores Modal measured, for the seconds of containers it has told of."""
        measured = cores.look([id_of(way.made[0]) for way in ways if way.made])
        share = measured_share(measured, worker_memory) if measured else None
        if share is None:
            return
        meter.measured(share, measured.asked_for / CHUNK_CPU_CORES * of_a_worker)
        of_a_container = measured.of_a_container(CHUNK_CPU_CORES, CHUNK_CPU_LIMIT)
        if cores_told != [round(of_a_container)]:
            cores_told[:] = [round(of_a_container)]
            every_core = of_a_container >= CHUNK_CPU_LIMIT
            say(
                job_id,
                f"{CORES_MEASURED} {of_a_container:.1f} cores, the "
                f"{CHUNK_CPU_CORES:g} it asks for and what its containers used, "
                + (
                    f"{ALL_IT_MAY_USE} {CHUNK_CPU_LIMIT:g} cores"
                    if every_core
                    else f"{COUNTS_AT_THAT} {CHUNK_CPU_LIMIT:g} cores, {FOR_SETTLED_MINUTES}"
                ),
            )

    def made_so_far() -> dict[int, modal.Function]:
        """The function of each way a chunk was called on, by the place of the way."""
        return {index: way.made[0] for index, way in enumerate(ways) if way.made}

    def stop_what_was_taken_from_its_worker() -> None:
        with noting:
            taken, cancelled_calls[:] = list(cancelled_calls), []
        if taken:
            free.taken_back(taken)

    def count_those_that_came_late(late: TakenLate) -> None:
        """Counts each container that came for ended calls alone, once, whatever calls it took."""
        for container in sorted(late.containers - came_late):
            came_late.add(container)
            what_is_done = IS_LEFT if late.left else IS_STOPPED
            say(job_id, f"{CAME_LATE} {what_is_done} {COUNTED_LATE} {container}")
            meter.took_a_cancelled_call(1)

    def keep_the_count(leaving: bool = False) -> None:
        """Keeps the count for a start that may follow, every few seconds and on the way out.

        With it go the calls that are out and what their workers cost a second.
        On the way out those calls were stopped, so they cost nothing more.
        """
        if count is None:
            return
        if not leaving and kept_at and clock() - kept_at[-1] < KEEP_SECONDS:
            return
        kept_at.append(clock())
        with noting:
            out_now = [call for held in out.values() for call in held.calls]
        a_second = 0.0 if leaving else sum(ways[call.way].second for call in out_now)
        try:
            count.keep(
                Kept(
                    count.now(),
                    ran(),
                    meter.kept(),
                    tuple(call.id for call in out_now),
                    a_second,
                )
            )
        except Exception as error:
            say(job_id, f"{COUNT_NOT_KEPT} {error!r}")

    def each_round(running: int) -> None:
        keep_the_count()
        if to_tell_as_called:
            mark_as_called(list(to_tell_as_called))
            to_tell_as_called.clear()
        if cap:
            cap.look(
                len(chunks) - len(handed_out),
                first_ways_of_the_places(),
                made_so_far(),
            )
        if starts:
            try:
                starts.look(running)
            except JobFailedError as stands_still:
                before = failed_before_the_wait()
                if not before:
                    raise
                raise JobFailedError(f"{stands_still}{before}") from stands_still
            for began in starts.newly_started():
                had_a_worker_on.add(way_of(began))
                card = asks[way_of(began)].gpu
                cards_started.setdefault(began.chunk, set()).add(card)
                counts_the_start_a_mark_tells(began)
        if by_modal:
            with noting:
                out_now = {call.id for held in out.values() for call in held.calls}
            by_modal.look(out_now)
            for told in by_modal.newly_told():
                counts_the_start_modal_lists(told)
        holds_for_the_calls_that_wait()
        at_work = [ways[way].second for way in ways_counted()]
        meter.count(len(at_work), together(at_work))
        if cores:
            count_what_modal_measured()
        look_for_the_end()
        if not settled():
            estimate()
        seconds_again()
        one_worker_for_a_chunk()
        if free:
            stop_what_was_taken_from_its_worker()
            meter.set_aside(len(free.calls_not_named() & had_a_worker))
            free.look_for_those_taken_late()
            for call_id, late in free.taken_late().items():
                if call_id not in had_a_worker:
                    count_those_that_came_late(late)
            free.look()
            if free.leaves_some:
                meter.left_alone()
        if second:
            call_again_the_next_way(second.to_call_again())
        gives_free_places_to_chunks_that_wait_ahead()

    keep_the_count()
    try:
        results = results_of(
            start,
            chunks,
            may_be_out,
            each_round=each_round,
            back=to_wait_again,
            asked=asked,
            started=calls_started,
        )
        if not estimates and not any(isinstance(got, Exception) for got in results):
            estimate_once_the_chunks_have_ended()
        if free and ended_beside_another:
            free.stop_those_ended(ended_beside_another)
        return results
    finally:
        holds_for_the_calls_that_wait()
        meter.counts_those_that_wait()
        keep_the_count(leaving=True)
        if cap:
            cap.look(0, [], made_so_far())
        if free:
            free.stop_all()


def run_job_on_workers(
    storage: Storage,
    job_id: str,
    gpu: str | None = None,
    tasks: Mapping[str, modal.Function] = CHUNK_TASKS,
    ffmpeg: Path | str = FFMPEG,
    own_call: Callable[[], str | None] = modal.current_function_call_id,
    start_minutes: float | None = DEFAULT_START_MINUTES,
    containers_listed: Callable[[str, int], Containers] | None = None,
    starts_listed: Callable[[str, int], Mapping[str, ListedStart]] | None = None,
    no_container_runs: Callable[[str, int, Collection[str]], Collection[str]]
    | None = None,
    stop_worker: Callable[[str], object] = stop_container,
    second_try_seconds: float = SECOND_TRY_SECONDS,
    together: bool = False,
    kernels_for_later: KernelsForLaterJobs | None = None,
    set_cap: Callable[[modal.Function, int], object] | None = None,
    cores_measured: Callable[[str, float, float], dict[Minute, Cores]] | None = None,
    counts: MutableMapping[str, str] | None = None,
    cancel_call: Callable[[str], object] = lambda call_id: None,
) -> None:
    """Runs a job on the workers of the app, to its video.

    With `together`, the calls of the chunks are asked at the same time and
    started at the same time, each on a thread of its own. Without it, one
    after the other on this thread.

    With `counts`, what the job has cost is kept there while it runs, for a
    job process that Modal starts again, and forgotten when the job is closed.
    """
    here = on_its_mount(storage)
    count = None if counts is None else CountOfAJob(counts, job_id)
    stops = Beside()
    side_by_side = Together() if together else None
    if kernels_for_later is None and isinstance(storage, ModalVolumeStorage):
        kernels_for_later = KernelsForLaterJobs(job_id)
    cards_of_its_workers: list[str] = []

    def workers_are_asked_with(card: str, blender_version: str) -> None:
        cards_of_its_workers.append(card)
        if kernels_for_later:
            kernels_for_later.at_the_start(card, blender_version)

    render_chunks = partial(
        render_on_workers,
        storage,
        job_id,
        gpu,
        tasks=tasks,
        look_for_the_end=EndWatch(here, job_id).look,
        frame_times=partial(first_frame_times, here, job_id),
        frame_times_by_chunk=partial(frame_times_of_chunks, here, job_id),
        first_frames_by_chunk=partial(first_frames_of_chunks, here, job_id),
        keep=lambda estimate: here.put(
            estimate_key(job_id), estimate.to_json().encode()
        ),
        started=partial(started_chunks, here, job_id),
        start_minutes=start_minutes,
        container=partial(container_of, here, job_id),
        named=partial(call_named, here, job_id),
        later_start=partial(start_of_a_later_chunk, here, job_id),
        write_seconds=partial(longest_write, here, job_id),
        containers_listed=containers_listed,
        starts_listed=starts_listed,
        no_container_runs=no_container_runs,
        stop_worker=stop_worker,
        beside=stops,
        kernels_of_use=partial(
            renders_with_kernels, here, job_id, partial(say, job_id)
        ),
        kernels_for_later=workers_are_asked_with,
        called=partial(mark_called, here, job_id),
        forget=partial(forget_marks, here, job_id),
        with_a_frame=partial(has_a_frame, here, job_id),
        second_try_seconds=second_try_seconds,
        frame_size=partial(frame_size_of, here, job_id, partial(say, job_id)),
        asked=side_by_side or one_after_another,
        calls_started=side_by_side.started if side_by_side else started_in_turn,
        set_cap=set_cap,
        cores_measured=cores_measured,
        frame_keys=partial(frame_keys_in, here, job_id),
        count=count,
        own_call=own_call,
        cancel_call=cancel_call,
    )

    def work() -> str:
        try:
            call_id = own_call()
            say(job_id, f"{JOB_PROCESS_RUNS} {call_id}")
            say(job_id, f"{JOB_PROCESS_IN} {region_of_this_container()}")
            if call_id:
                here.put(call_key(job_id), call_id.encode())
                say(job_id, CALL_ID_WRITTEN)
            if has_ended(here, job_id):
                raise JobCancelledError
            refusal = other_build("the job process", here, job_id, source_fingerprint())
            if refusal:
                raise refusal
            return render_and_stitch(here, job_id, render_chunks, ffmpeg, storage)
        except InputCancellation as stopped:
            if is_cancelled(here, job_id):
                raise JobCancelledError from stopped
            raise JobFailedError(STOPPED_ON_MODAL) from stopped

    try:
        job_process.run_job(here, job_id, work)
    finally:
        if side_by_side:
            side_by_side.close()
        stops.wait()
    if count:
        keep_what_the_job_cost(here, count, job_id)
        forget_the_count(count, job_id)
    if kernels_for_later:
        kernels_for_later.at_the_end(here)
    remove_what_workers_left_aside(storage, job_id)
    remove_the_kernels_of_the_job(here, job_id, GPU_BACKEND, cards_of_its_workers)


def keep_what_the_job_cost(storage: Storage, count: CountOfAJob, job_id: str) -> None:
    try:
        kept = count.last_or_read()
        if kept is not None:
            cost = KeptCost.of(job_id, kept, final=True)
            storage.put(cost_key(job_id), cost.to_json().encode())
    except Exception as error:
        say(job_id, f"{COST_NOT_KEPT} {error!r}")


def forget_the_count(count: CountOfAJob, job_id: str) -> None:
    try:
        count.forget()
    except Exception as error:
        say(job_id, f"{COUNT_NOT_FORGOTTEN} {error!r}")


def counts_of_this_app(job_id: str) -> MutableMapping[str, str] | None:
    """The Dict this app keeps the counts of its jobs in, or None when it cannot be opened."""
    try:
        name = counts_of(named_by(app.get_tags()))
        return modal.Dict.from_name(name, create_if_missing=True)
    except Exception as error:
        say(job_id, f"{COUNTS_NOT_OPENED} {error!r}")
        return None


def counts_for_the_sweep() -> Mapping[str, str]:
    return modal.Dict.from_name(counts_of(named_by(app.get_tags())))


def cancel_the_call(call_id: str) -> None:
    modal.FunctionCall.from_id(call_id).cancel()


@app.function(
    name=JOB_PROCESS,
    image=job_image(),
    cpu=JOB_CPU_CORES,
    memory=JOB_MEMORY_MIB,
    timeout=int(JOB_TIMEOUT.total_seconds()),
    scaledown_window=IDLE_SECONDS,
    nonpreemptible=True,
)
def run_job(
    storage: Storage,
    job_id: str,
    gpu: str | None = None,
    start_minutes: float | None = DEFAULT_START_MINUTES,
    second_try_seconds: float = SECOND_TRY_SECONDS,
) -> None:
    run_job_on_workers(
        storage,
        job_id,
        gpu,
        start_minutes=start_minutes,
        containers_listed=containers_of_calls,
        starts_listed=starts_of_calls,
        no_container_runs=calls_no_container_runs,
        second_try_seconds=second_try_seconds,
        together=True,
        set_cap=cap_on_modal,
        cores_measured=cores_of,
        counts=counts_of_this_app(job_id),
        cancel_call=cancel_the_call,
    )


@app.function(
    name=LINKS_FUNCTION,
    image=links_image(),
    cpu=LINKS_CPU_CORES,
    memory=LINKS_MEMORY_MIB,
    timeout=int(LINKS_TIMEOUT.total_seconds()),
    scaledown_window=LINKS_IDLE_SECONDS,
    max_containers=MAX_LINK_CONTAINERS,
)
@modal.concurrent(max_inputs=LINKS_AT_ONCE)
@modal.wsgi_app()
def links() -> WsgiApplication:
    return serve_links()


def registers_of_this_app() -> tuple[str, str]:
    return registers_of(named_by(app.get_tags()))


@app.function(
    name=SWEEP,
    image=links_image(),
    cpu=SWEEP_CPU_CORES,
    memory=SWEEP_MEMORY_MIB,
    timeout=int(SWEEP_TIMEOUT.total_seconds()),
    scaledown_window=IDLE_SECONDS,
    max_containers=1,
    schedule=modal.Period(minutes=SWEEP_MINUTES),
)
def sweep(
    register: str | None = None, storages: str | None = None
) -> dict[str, list[str]]:
    register, storages = registers_for(register, storages, registers_of_this_app)
    return sweep_then_expiry(
        lambda: sweep_jobs(register_named(register), counts=counts_for_the_sweep),
        lambda: start_expiry_if_due(
            storages_named(storages), partial(expire.spawn, storages)
        ),
    )


@app.function(
    name=EXPIRY,
    image=links_image(),
    cpu=SWEEP_CPU_CORES,
    memory=SWEEP_MEMORY_MIB,
    timeout=int(EXPIRY_TIMEOUT.total_seconds()),
    scaledown_window=IDLE_SECONDS,
    max_containers=1,
)
def expire(storages: str | None = None) -> dict[str, list[str]]:
    storages = storages or registers_of_this_app()[1]
    return expire_storages(storages_named(storages))


def source_fingerprint(package: Path = PACKAGE_FOLDER) -> str:
    built_from = hashlib.sha256()
    files = (
        path
        for path in package.rglob("*")
        if path.suffix in SOURCE_SUFFIXES and "__pycache__" not in path.parts
    )
    for path in sorted(files, key=lambda path: path.relative_to(package).as_posix()):
        content = path.read_bytes()
        name = path.relative_to(package).as_posix()
        built_from.update(f"{name}\0{len(content)}\0".encode() + content)
    for name in REQUIREMENTS:
        built_from.update(f"{name}=={version(name)}\0".encode())
    return built_from.hexdigest()[:FINGERPRINT_LENGTH]


def stamp() -> dict[str, str]:
    return {
        VERSION_TAG: version(PACKAGE).partition("+")[0],
        BLENDERS_TAG: "_".join(sorted(CHUNK_TASKS)),
        SOURCE_TAG: source_fingerprint(),
    }


@contextmanager
def no_checkout_for_git() -> Iterator[None]:
    before = os.environ.get(GIT_FOLDER)
    with TemporaryDirectory() as not_a_repository:
        os.environ[GIT_FOLDER] = not_a_repository
        try:
            yield
        finally:
            if before is None:
                del os.environ[GIT_FOLDER]
            else:
                os.environ[GIT_FOLDER] = before


class ScheduleLimitError(InvalidError):
    pass


def no_room_for_a_schedule(name: str, refusal: Exception) -> ScheduleLimitError | None:
    limit = SCHEDULE_LIMIT.search(str(refusal))
    if limit is None:
        return None
    return ScheduleLimitError(
        f"The Modal workspace may have {limit[1]} functions with a schedule over all "
        f"its apps, and with the app {name} it would have more, so the app was not "
        "deployed. Stop an app that is not needed (`modal app list`, then `modal app "
        "stop <app>`), or move the workspace to a plan that allows more. Modal "
        f"said: {str(refusal).splitlines()[0]}"
    )


def put_on_modal(name: str) -> None:
    try:
        app.deploy(name=name, strategy=DEPLOY_STRATEGY)
    except InvalidError as refusal:
        no_room = no_room_for_a_schedule(name, refusal)
        if no_room is None:
            raise
        raise no_room from refusal


def deploy(
    name: str = APP_NAME,
    pause: Callable[[float], object] | None = None,
    tell: Callable[[str], object] | None = None,
) -> dict[str, Any]:
    stamped = stamp()
    with no_checkout_for_git():
        trying_again_when_made_too_fast(partial(put_on_modal, name), pause, tell)
    app.set_tags({**stamped, APP_TAG: name})
    return {
        "app": name,
        "version": stamped[VERSION_TAG],
        "job_process": JOB_PROCESS,
        "links": links.get_web_url(),
        "workers": {
            blender_version: chunk_task_name(blender_version)
            for blender_version in sorted(CHUNK_TASKS)
        },
    }
