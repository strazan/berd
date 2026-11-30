import hashlib
import os
import re
import shlex
import time
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import timedelta
from functools import partial
from importlib.metadata import version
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
    stop,
)
from berd.backends.chunk_start import (
    DEFAULT_START_MINUTES,
    StartWatch,
    container_of,
    forget_marks,
    mark_called,
    mark_started,
    started_chunks,
)
from berd.backends.cost_limit import (
    LEFT_ALONE_SECONDS,
    STOPPED_SECONDS,
    CostMeter,
)
from berd.backends.frame_prefetch import frames_fetched_as_they_come
from berd.backends.job_estimate import (
    SECONDS_WITH_ALL_WORKERS,
    SHARE_WITH_ALL_WORKERS,
    above_the_limit,
    estimate_from,
    first_frame_times,
    frame_times_to_keep,
    frames_to_tell,
    has_a_frame,
    longest_write,
    start_of_a_later_chunk,
)
from berd.backends.job_process import (
    JobCancelledError,
    JobFailedError,
    chunk_failed,
    claim_key,
    is_cancelled,
    new_staged_video_key,
    stitch_failed,
    stitch_staged,
)
from berd.backends.modal_call import (
    WATCH_SECONDS,
    EndWatch,
    call_key,
    has_ended,
)
from berd.backends.modal_containers import (
    Beside,
    Containers,
    WorkersOfAJob,
    at_once,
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
from berd.backends.modal_prices import container_second, times_for_regions
from berd.backends.modal_rate_limit import trying_again_when_made_too_fast
from berd.backends.modal_regions import (
    JOB_REGION,
    SECOND_TRY_SECONDS,
    regions_of_workers,
)
from berd.backends.modal_registers import (
    APP_TAG,
    named_by,
    registers_for,
    registers_of,
)
from berd.backends.modal_schedule import sweep_then_expiry
from berd.backends.modal_sweep import (
    STOPPED_ON_MODAL,
    register_named,
)
from berd.backends.modal_sweep import sweep as sweep_jobs
from berd.backends.second_try import ChunkOut, SecondTry
from berd.core.blender_lock import PinnedBlender, pinned_blenders
from berd.core.job import (
    Chunk,
    Estimate,
    JobSpec,
    estimate_key,
    job_prefix,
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
from berd.core.storage import Storage
from berd.core.storage_setting import on_its_mount, on_its_mount_alone
from berd.worker.kernel_caches import (
    KERNELS_FOLDER,
    Folders,
    KernelCaches,
    kept_key,
    kernels_key,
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
EXPIRY_TIMEOUT = timedelta(hours=6)

RenderChunks = Callable[[JobSpec, Sequence[Chunk]], Sequence[object]]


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
KERNELS_COPIED = "the kernel caches are copied into the folder of the job"
NO_KERNELS_TO_COPY = "storage has no kernel caches to copy into the folder of the job"
KERNELS_NOT_COPIED = "the kernel caches were not copied into the folder of the job:"
KERNELS_TAKEN_OVER = "the kernel caches a worker kept are in storage for the next job"
KERNELS_NOT_TAKEN_OVER = "the kernel caches of the job were not taken over:"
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
    "a quarter of the cost limit is spent and no worker has stored a frame, so "
    "this chunk renders on and the other workers are stopped until the job has "
    "its estimate"
)
FRAMES_NOT_LOOKED_FOR = "the job process could not look for the first frame:"
MARKS_NOT_REMOVED = "the marks of the chunks that wait again were not removed:"
NO_ESTIMATE_AT_THE_END = (
    "the job has no estimate, and none was made when its chunks had ended:"
)
CALLS_NOT_MARKED = (
    "the chunks that were handed out were not marked for the status of the job:"
)
NO_WORKER_TOOK_IT = "no worker took the chunk within"
TAKEN_MEANWHILE = "a worker has started on the chunk by now"
STARTS_NOT_READ = (
    "the job process could not read which chunks have started, so it calls none "
    "again for now:"
)
JOB_PROCESS_RUNS = "the job process runs, its call is"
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


def chunk_task_name(blender_version: str) -> str:
    return f"render_chunk_blender_{blender_version.replace('.', '_')}"


def render_chunk_task(
    storage: Storage,
    job_id: str,
    start: int,
    end: int,
    volume: MountedVolume | None = None,
    frame_times: bool = False,
    gpu_backend: str | None = None,
) -> list[int]:
    return rendered_chunk(
        storage,
        job_id,
        Chunk(start, end),
        volume=volume,
        frame_times=frame_times,
        gpu_backend=gpu_backend,
    )


def rendered_chunk(
    storage: Storage,
    job_id: str,
    chunk: Chunk,
    render: Callable[..., list[int]] = render_chunk,
    volume: MountedVolume | None = None,
    frame_times: bool = False,
    clock: Callable[[], float] = time.monotonic,
    every: float = WATCH_SECONDS,
    gpu_backend: str | None = None,
    kernel_folders: Folders | None = None,
) -> list[int]:
    def tell(what: str) -> None:
        say(job_id, of_chunk(chunk, what))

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
            [SNAPSHOTS_FOLDER, KERNELS_FOLDER],
        )
        tell(VOLUME_MOUNTED if here is not storage else NO_VOLUME_MOUNTED)
        mark_started(here, job_id, chunk)
        tell(START_WRITTEN)
        looks: list[float] = []

        waited: list[float] = []
        to_store: dict[str, bytes] = {}

        def on_frame(frame: int, rendered_at: float) -> None:
            stored.append(frame)
            stored_after.append(rendered_at - began)
            waited.append(clock() - rendered_at)
            if frame_times and len(stored_after) == frames_to_tell(chunk):
                to_store.update(
                    frame_times_to_keep(job_id, chunk, stored_after, max(waited))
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
        if gpu_backend and renders_with_kernels(here, job_id, tell):
            folders = kernel_folders or folders_of_the_driver()
            kernels = KernelCaches(here, job_id, gpu_backend, folders, tell)
            kernels.fetch()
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


def worker_second(gpu: str | None, memory_mib: int = CHUNK_MEMORY_MIB) -> float:
    cores = CHUNK_CPU_CORES if gpu else CHUNK_CPU_LIMIT
    in_regions = times_for_regions(regions_of_workers(gpu))
    return container_second(cores, memory_mib, gpu, in_regions)


def job_second(memory_mib: int = JOB_MEMORY_MIB) -> float:
    in_its_region = times_for_regions([JOB_REGION])
    return container_second(JOB_CPU_CORES, memory_mib, region_times=in_its_region)


JOB_SECOND = job_second()


def reason_of(error: BaseException) -> str:
    return str(error) or type(error).__name__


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
) -> modal.Function:
    """The function with the Volume of the storage mounted, in the region named.

    `memory_mib` is asked for when it is more than the job process has by itself.
    """
    volumes = volumes_to_mount(storage)
    options: dict[str, Any] = {"gpu": gpu, "volumes": volumes, "region": region}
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


def copy_the_kernels_into_the_job(storage: Storage, job_id: str, backend: str) -> None:
    if not isinstance(storage, ModalVolumeStorage):
        return
    key = kernels_key(backend)
    try:
        if key not in [stored.key for stored in storage.list(key)]:
            say(job_id, NO_KERNELS_TO_COPY)
            return
        storage.copy(key, job_prefix(job_id) + key)
    except Exception as error:
        say(job_id, f"{KERNELS_NOT_COPIED} {error!r}")
        return
    say(job_id, KERNELS_COPIED)


def take_over_the_kernels_of_the_job(
    storage: Storage, job_id: str, backend: str
) -> None:
    kept = kept_key(job_id, backend)
    try:
        if kept not in [stored.key for stored in storage.list(kept)]:
            return
        storage.rename(kept, kernels_key(backend))
    except Exception as error:
        say(job_id, f"{KERNELS_NOT_TAKEN_OVER} {error!r}")
        return
    say(job_id, KERNELS_TAKEN_OVER)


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

    A job whose size cannot be read goes on with the memory of a small frame.
    """
    try:
        spec = JobSpec.from_json(storage.get(spec_key(job_id)))
        return read_manifest(storage, spec.snapshot_id).resolution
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
    kernels: bool = True,
    regions: Sequence[str] = (),
    memory_mib: int = CHUNK_MEMORY_MIB,
) -> modal.Function:
    copy_the_snapshot_into_the_job(storage, job_id, snapshot_id)
    if gpu and kernels:
        copy_the_kernels_into_the_job(storage, job_id, GPU_BACKEND)
    return with_the_folder_of_its_job(
        function, storage, gpu, job_id, workers, regions, memory_mib
    )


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
    second = worker_second(gpu, memory_mib)
    regions = regions_of_workers(gpu)
    if not regions:
        return [Ask("with no region", gpu, (), second)]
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
    later_start: Callable[
        [Collection[Chunk], Sequence[float]], float | None
    ] = lambda later, first: None,
    write_seconds: Callable[[], float] = lambda: 0.0,
    containers_listed: Callable[[str, int], Containers] | None = None,
    stop_worker: Callable[[str], object] = stop_container,
    beside: Callable[[Callable[[], object]], object] = at_once,
    kernels_of_use: Callable[[], bool] = lambda: True,
    called: Callable[[Collection[Chunk]], object] = lambda chunks: None,
    second_try_seconds: float = SECOND_TRY_SECONDS,
    forget: Callable[[Collection[Chunk]], object] = lambda chunks: None,
    with_a_frame: Callable[[Collection[Chunk]], bool] = lambda chunks: False,
    frame_size: Callable[[], Resolution | None] = lambda: None,
    asked: Callable[[Sequence[ChunkCall]], Iterable[Answer]] = one_after_another,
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
        seconds_outside=STOPPED_SECONDS if containers_listed else LEFT_ALONE_SECONDS,
    )
    meter.must_hold(min(workers, len(chunks)))
    function = tasks[spec.blender_version]
    asked_first = worker_of_a_job(
        function,
        storage,
        asks[0].gpu,
        job_id,
        spec.snapshot_id,
        workers,
        kernels=bool(gpu) and kernels_of_use(),
        regions=asks[0].regions,
        memory_mib=worker_memory,
    )
    ways = [Way(asks[0].words, asks[0].second, lambda: asked_first, [asked_first])]
    for ask in asks[1:]:
        with_what_it_asks = partial(
            with_the_folder_of_its_job,
            function,
            storage,
            ask.gpu,
            job_id,
            workers,
            ask.regions,
            worker_memory,
        )
        ways.append(Way(ask.words, ask.second, with_what_it_asks))
    next_on: list[int] = []
    on_way: dict[Chunk, int] = {}
    out: dict[str, tuple[Chunk, ChunkOut]] = {}
    volume = volume_to_hand_on(storage)

    began = clock()
    estimates: list[Estimate] = []
    first: list[Callable[..., Estimate]] = []
    told: list[Sequence[float]] = []
    looked: list[float] = []
    starts = StartWatch(start_minutes, started, clock, container) if started else None
    later_chunks = starts is not None and len(chunks) > workers

    def settled() -> bool:
        return len(estimates) > (1 if later_chunks else 0)

    def listed(on: modal.Function) -> Containers:
        return containers_listed(id_of(on), calls_to_list(workers))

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
    second = (
        SecondTry(
            second_try_seconds,
            lambda: listed_for(ways[:-1]),
            clock,
            beside,
            came=lambda: starts.came_at if starts else None,
        )
        if containers_listed and len(ways) > 1
        else None
    )

    to_tell_as_called: list[Chunk] = []
    calls: dict[Chunk, tuple[str, int]] = {}
    cancelled_calls: list[str] = []
    looked_for_a_frame: list[float] = []
    alone: list[Chunk] = []
    taken_back: list[float] = []
    had_a_worker: set[str] = set()

    def call_of(chunk: Chunk, way: int) -> tuple[str, ChunkCall]:
        say(job_id, of_chunk(chunk, CALL_STARTS))
        call = ways[way].function.spawn(
            storage,
            job_id,
            chunk.start,
            chunk.end,
            volume,
            frame_times=not settled(),
            gpu_backend=GPU_BACKEND if gpu else None,
        )
        say(job_id, of_chunk(chunk, f"{CALL_STARTED} {id_of(call)}"))
        if starts:
            starts.went(chunk)
        return id_of(call), free.watched(id_of(call), call) if free else call

    def mark_as_called(handed_out: Sequence[Chunk]) -> None:
        try:
            called(handed_out)
        except Exception as error:
            say(job_id, f"{CALLS_NOT_MARKED} {error!r}")

    def goes_out(chunk: Chunk, way: int, held: ChunkOut | None = None) -> ChunkOut:
        """Calls a chunk on one of the ways, for the first time or again."""
        call_id, call = call_of(chunk, way)
        calls[chunk] = (call_id, way)
        on_way[chunk] = way
        if held is None:
            held = ChunkOut(call, lambda: None)
        held.call = call
        held.ended = lambda: ended(chunk, call_id, way)
        if second and way + 1 < len(ways):
            out[call_id] = (chunk, held)
            second.went(call_id)
        return held

    def start(chunk: Chunk) -> ChunkCall:
        held = goes_out(chunk, next_on.pop(0) if next_on else 0)
        to_tell_as_called.append(chunk)
        return held

    def ended(chunk: Chunk, call_id: str, way: int) -> None:
        next_on.append(way)
        on_way.pop(chunk, None)
        if second:
            second.ended(call_id)
        out.pop(call_id, None)

    def started_by_now() -> Collection[Chunk] | None:
        """The chunks a worker wrote that it started on, read now. None when that cannot be read."""
        if not started:
            return ()
        try:
            return set(started())
        except Exception as error:
            say(job_id, f"{STARTS_NOT_READ} {error!r}")
            return None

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
            call_id
            for call_id in call_ids
            if call_id in out and not out[call_id][1].has_ended()
        ]
        if not waiting:
            return
        have_started = started_by_now()
        if have_started is None:
            for call_id in waiting:
                second.waits_again(call_id)
            return
        again: list[tuple[Chunk, int, ChunkOut]] = []
        for call_id in waiting:
            chunk, held = out.pop(call_id)
            way = on_way[chunk]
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
            say(
                job_id,
                of_chunk(
                    chunk,
                    f"{NO_WORKER_TOOK_IT} {second_try_seconds:g} seconds "
                    f"{ways[way].asked}, so it is called again {ways[way + 1].asked}",
                ),
            )
            stop([held.call])
            if free:
                free.withdrawn(call_id)
            again.append((chunk, way + 1, held))
        for chunk, way, held in again:
            goes_out(chunk, way, held)

    def ways_at_work() -> list[int]:
        """The way of each chunk that is out and that a worker has started on."""
        return [
            way for chunk, way in on_way.items() if not starts or chunk in starts.seen
        ]

    def tells_what_later_chunks_take() -> bool:
        """Whether the estimate can say what the chunks to come take.

        One made from a chunk of one frame cannot: that frame had the start of
        a new container in it. It can once a later chunk has told its time.
        """
        return bool(estimates) and (estimates[-1].frames > 1 or len(estimates) > 1)

    def may_be_out() -> int:
        return 1 if alone and not tells_what_later_chunks_take() else workers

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

        The job process looks once: when a quarter of the limit is spent and the
        worker that started first has been at work for a minute. A job that has
        a frame by then has its three within the limit. One that has none goes
        on with that worker alone, so that what is left of the limit goes to
        the three frames of one chunk.
        """
        if (
            looked_for_a_frame
            or estimates
            or len(rendering) < 2
            or not meter.has_spent(SHARE_WITH_ALL_WORKERS)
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
        say(job_id, of_chunk(kept, GOES_ON_ALONE))
        for chunk in others:
            call_id, way = calls.pop(chunk)
            ended(chunk, call_id, way)
            cancelled_calls.append(call_id)
            was_at_work = starts.longest_at_work([chunk]) if starts else None
            taken_back.append(was_at_work[1] if was_at_work else 0.0)
            if was_at_work or not starts:
                had_a_worker.add(call_id)
            if starts:
                starts.came_back(chunk)
        try:
            forget(others)
        except Exception as error:
            say(job_id, f"{MARKS_NOT_REMOVED} {error!r}")
        return others

    def with_what_is_left(estimate: Estimate) -> Estimate:
        left = max(0.0, estimate.seconds - (clock() - began))
        return replace(estimate, left=round(left, 1))

    def estimate() -> None:
        if looked and clock() - looked[-1] < FRAME_TIMES_LOOK_SECONDS:
            return
        looked.append(clock())
        if first:
            start = later_start(starts.later, told[0])
            if start is None:
                return
            estimates.append(
                with_what_is_left(first[0](later_start=start, write=write_seconds()))
            )
        else:
            stored_after = frame_times()
            if stored_after is None:
                return
            told.append(stored_after)
            first.append(
                partial(
                    estimate_from,
                    spec,
                    stored_after,
                    clock() - began,
                    workers,
                    of_one_among(
                        [ways[way].second for way in on_way.values()], of_a_worker
                    ),
                    of_the_job_process,
                    meter.spent,
                    meter.containers,
                    seconds_outside=meter.seconds_outside,
                    at_work=meter.worker_seconds - sum(taken_back) if starts else None,
                    to_start_again=len(taken_back),
                )
            )
            estimates.append(with_what_is_left(first[0](write=write_seconds())))
        keep(estimates[-1])
        may_stop = not later_chunks or tells_what_later_chunks_take()
        if (
            may_stop
            and spec.max_cost is not None
            and estimates[-1].cost > spec.max_cost
        ):
            raise above_the_limit(estimates[-1], spec.max_cost, gpu)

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
                clock() - began,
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

    def each_round(running: int) -> None:
        if to_tell_as_called:
            mark_as_called(list(to_tell_as_called))
            to_tell_as_called.clear()
        if starts:
            starts.look(running)
            for began in starts.newly_started():
                of_its_worker = ways[calls[began.chunk][1]].second
                meter.add(began.seconds, of_its_worker)
                if began.in_a_new_container:
                    meter.add_containers(1, of_its_worker)
        at_work = [ways[way].second for way in ways_at_work()]
        meter.count(len(at_work), together(at_work))
        look_for_the_end()
        if not settled():
            estimate()
        if free:
            if cancelled_calls:
                free.taken_back(list(cancelled_calls))
                cancelled_calls.clear()
            meter.set_aside(len(free.calls_not_named() & had_a_worker))
            free.look()
            if free.leaves_some:
                meter.left_alone()
        if second:
            call_again_the_next_way(second.to_call_again())

    try:
        results = results_of(
            start,
            chunks,
            may_be_out,
            each_round=each_round,
            back=to_wait_for_the_estimate,
            asked=asked,
        )
        if not estimates and not any(isinstance(got, Exception) for got in results):
            estimate_once_the_chunks_have_ended()
        return results
    finally:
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
    stop_worker: Callable[[str], object] = stop_container,
    second_try_seconds: float = SECOND_TRY_SECONDS,
) -> None:
    here = on_its_mount(storage)
    stops = Beside()
    asked_together = Together()
    render_chunks = partial(
        render_on_workers,
        storage,
        job_id,
        gpu,
        tasks=tasks,
        look_for_the_end=EndWatch(here, job_id).look,
        frame_times=partial(first_frame_times, here, job_id),
        keep=lambda estimate: here.put(
            estimate_key(job_id), estimate.to_json().encode()
        ),
        started=partial(started_chunks, here, job_id),
        start_minutes=start_minutes,
        container=partial(container_of, here, job_id),
        later_start=partial(start_of_a_later_chunk, here, job_id),
        write_seconds=partial(longest_write, here, job_id),
        containers_listed=containers_listed,
        stop_worker=stop_worker,
        beside=stops,
        kernels_of_use=partial(
            renders_with_kernels, here, job_id, partial(say, job_id)
        ),
        called=partial(mark_called, here, job_id),
        forget=partial(forget_marks, here, job_id),
        with_a_frame=partial(has_a_frame, here, job_id),
        second_try_seconds=second_try_seconds,
        frame_size=partial(frame_size_of, here, job_id, partial(say, job_id)),
        asked=asked_together,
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
            return render_and_stitch(here, job_id, render_chunks, ffmpeg, storage)
        except InputCancellation as stopped:
            if is_cancelled(here, job_id):
                raise JobCancelledError from stopped
            raise JobFailedError(STOPPED_ON_MODAL) from stopped

    try:
        job_process.run_job(here, job_id, work)
    finally:
        asked_together.close()
        stops.wait()
    remove_what_workers_left_aside(storage, job_id)
    take_over_the_kernels_of_the_job(here, job_id, GPU_BACKEND)


@app.function(
    name=JOB_PROCESS,
    image=job_image(),
    cpu=JOB_CPU_CORES,
    memory=JOB_MEMORY_MIB,
    timeout=int(JOB_TIMEOUT.total_seconds()),
    scaledown_window=IDLE_SECONDS,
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
        second_try_seconds=second_try_seconds,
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
        lambda: sweep_jobs(register_named(register)),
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
