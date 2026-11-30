import json
import re
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from itertools import pairwise
from pathlib import Path

import pytest

from berd.core.job import (
    NO_GPU,
    SET_TO_THE_GPU,
    Chunk,
    Device,
    JobError,
    JobSpec,
    RenderedOn,
    cancel_key,
    devices_prefix,
    frame_key,
    frames_prefix,
    job_prefix,
    rendered_on,
    spec_key,
)
from berd.core.local_storage import LocalFolderStorage
from berd.core.modal_storage import MountOnlyStorage
from berd.core.storage import Storage, StoredObject
from berd.worker.png import png_size
from berd.worker.render_chunk import (
    BLENDER_STARTS,
    FIRST_FRAME_STORED,
    JOB_READ,
    NOTHING_WAITS,
    SCENE_FETCHED,
    TICK,
    JobEndedError,
    LinesAndTicks,
    Rendered,
    RenderError,
    render_chunk,
    run_blender,
    scene_key,
    whole_image,
)

JOB_ID = "3f9a1c0b77e2"
SPLIT_JOB_ID = "8d41e6a2c905"
OTHER_JOB_ID = "2b7e91c04f3a"
CHANGED_SCENE = "launch-changed-20261130"
SCENE_WITH_A_LAYER_OF_ITS_OWN = "launch-layer-20261130"
SAVE_CHANGED = """
import sys

import bpy

scene = bpy.context.scene
{changes}
bpy.ops.wm.save_as_mainfile(filepath=sys.argv[-1])
"""
SNAPSHOT_ID = "launch-20261125"
NO_BLENDER = Path("blender-must-not-start")
BLENDER_TIMEOUT_SECONDS = 120
FRAME_STAMP = re.compile(rb"tEXtFrame\x00(\d+)")
SCRIPT_EXIT_STATUS = 7
EMBED_SCRIPT = f"""
import sys

import bpy

text = bpy.data.texts.new("on_load.py")
text.write("import os\\nos._exit({SCRIPT_EXIT_STATUS})\\n")
text.use_module = True
bpy.ops.wm.save_as_mainfile(filepath=sys.argv[-1])
"""
ONE_PIXEL_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de"
    "0000000c49444154789c636868680000030401814bd3d2100000000049454e44ae426082"
)
STORED_FRAME_VARIABLE = "STORED_FRAME"
ASKED_VARIABLE = "ASKED_OF_BLENDER"
TELLS_WHAT_IT_WAS_ASKED = f"""#!{sys.executable}
import json
import os
import sys
from pathlib import Path

arguments = sys.argv[sys.argv.index("--") + 1 :]
Path(os.environ["{ASKED_VARIABLE}"]).write_text(json.dumps(arguments))
"""
STAND_IN_PATIENCE_SECONDS = 60
RENDERS_UNTIL_ITS_FRAME_IS_STORED = f"""#!{sys.executable}
import json
import os
import sys
import time
from pathlib import Path

image = Path(sys.argv[-2]) / "1.png"
image.parent.mkdir()
image.write_bytes(bytes.fromhex("{ONE_PIXEL_PNG.hex()}"))
rendered = {{"frame": 1, "path": str(image), "scene_device": None}}
print("berd-frame " + json.dumps(rendered), flush=True)
deadline = time.monotonic() + {STAND_IN_PATIENCE_SECONDS}
while time.monotonic() < deadline:
    if Path(os.environ["{STORED_FRAME_VARIABLE}"]).is_file():
        sys.exit(0)
    time.sleep(0.01)
sys.exit(1)
"""

PRINTS_A_LOG_FOR_EACH_FRAME = f"""#!{sys.executable}
import json
import sys
from pathlib import Path

arguments = sys.argv[sys.argv.index("--") + 1 :]
if arguments[0] == "--gpu-backend":
    del arguments[:2]
output, *frames = arguments[2:]
Path(output).mkdir()
logs = {{logs!r}}
for index, frame in enumerate(frames):
    sys.stdout.write(logs[min(index, len(logs) - 1)])
    image = Path(output) / f"{{{{frame}}}}.png"
    image.write_bytes(bytes.fromhex("{ONE_PIXEL_PNG.hex()}"))
    rendered = {{{{
        "frame": int(frame), "path": str(image), "scene_device": {{scene_device!r}}
    }}}}
    print("berd-frame " + json.dumps(rendered), flush=True)
"""
MAC_ON_THE_CPU = """\
00:00.438  cycles           | Added device "Apple M5 Max (GPU - 32 cores)" with id "METAL_Apple M5 Max (GPU - 32 cores)".
00:00.438  cycles           | Using default CPU kernels.
00:00.439  cycles           | Using default CPU kernels.
                            | Path tracing on: Apple M5 Max (CPU) (18 threads) [CPU]
"""
MAC_ON_METAL = """\
00:00.356  cycles           | Added device "Apple M5 Max (GPU - 32 cores)" with id "METAL_Apple M5 Max (GPU - 32 cores)".
00:00.366  cycles           | Using default CPU kernels.
                            | Path tracing on: Apple M5 Max (GPU - 32 cores) (Metal) (display) [METAL_Apple M5 Max (GPU - 32 cores)]
"""
GPU_AND_CPU = """\
00:00.487  cycles           | Full path tracing report:
                            | Path tracing on: NVIDIA RTX PRO 6000 (OptiX) [CUDA_NVIDIA RTX PRO 6000_0000:01:00_OptiX]
                            |                      Hardware Ray-Tracing: On
                            |                  AMD EPYC 9V84 (CPU) (24 threads) [CPU]
                            |                      Hardware Ray-Tracing: Off
                            | Denoising on: NVIDIA RTX PRO 6000 (OptiX) [CUDA_NVIDIA RTX PRO 6000_0000:01:00_OptiX]
                            |                   Hardware Ray-Tracing: On
"""
MODAL_ON_OPTIX = """\
00:02.811  cycles           | Rendering in main loop is done in 1.79681 seconds.
00:02.811  cycles           | Full path tracing report:
                            |
                            | Path tracing on: NVIDIA RTX PRO 6000 Blackwell Server Edition (OptiX) [CUDA_NVIDIA RTX PRO 6000 Blackwell Server Edition_0000:0a:00_OptiX]
                            |                      Hardware Ray-Tracing: Off
                            |
                            | Denoising on: NVIDIA RTX PRO 6000 Blackwell Server Edition (OptiX) [CUDA_NVIDIA RTX PRO 6000 Blackwell Server Edition_0000:0a:00_OptiX]
                            |                   Hardware Ray-Tracing: Off
                            |
                            | Render Scheduler Summary
"""
ON_CUDA = """\
00:02.811  cycles           | Full path tracing report:
                            |
                            | Path tracing on: NVIDIA RTX PRO 6000 Blackwell Server Edition (CUDA) [CUDA_NVIDIA RTX PRO 6000 Blackwell Server Edition_0000:0a:00]
                            |                      Hardware Ray-Tracing: Off
"""
NO_DEVICE_REPORTED = "00:02.811  cycles           | Total render time: 2.46766\n"
DRAWN_BY_THE_CARD = """\
00:08.680  render           | Saved: '/tmp/frames/1.png'
berd-device {"type": "OPENGL", "name": "NVIDIA RTX PRO 6000 Blackwell Server Edition/PCIe/SSE2"}
"""
DRAWN_IN_SOFTWARE = """\
00:16.412  render           | Saved: '/tmp/frames/1.png'
berd-device {"type": "CPU", "name": "llvmpipe (LLVM 19.1.7, 256 bits)"}
"""
CARD_THAT_DRAWS = Device(
    "OPENGL", "NVIDIA RTX PRO 6000 Blackwell Server Edition/PCIe/SSE2"
)
SOFTWARE_THAT_DRAWS = Device("CPU", "llvmpipe (LLVM 19.1.7, 256 bits)")
MODAL_GPU = Device("OPTIX", "NVIDIA RTX PRO 6000 Blackwell Server Edition")
METAL_GPU = Device("METAL", "Apple M5 Max (GPU - 32 cores)")
RENDERS_ON_THE_GPU_AND_THEN_ON_THE_CPU = f"""#!{sys.executable}
import json

for frame, log in enumerate({[MAC_ON_METAL, MAC_ON_THE_CPU]!r}, start=1):
    print(log, end="")
    rendered = {{"frame": frame, "path": f"{{frame}}.png", "scene_device": "GPU"}}
    print("berd-frame " + json.dumps(rendered), flush=True)
"""


DRAWS_WITH_THE_CARD_AND_THEN_IN_SOFTWARE = f"""#!{sys.executable}
import json

for frame, log in enumerate({[DRAWN_BY_THE_CARD, DRAWN_IN_SOFTWARE]!r}, start=1):
    print(log, end="")
    rendered = {{"frame": frame, "path": f"{{frame}}.png", "scene_device": None}}
    print("berd-frame " + json.dumps(rendered), flush=True)
"""


SIGN_VARIABLE = "SIGN_TO_GO_ON"
ALL_WRITTEN_VARIABLE = "TOUCHED_WHEN_ALL_IS_WRITTEN"
NO_IMAGE_VARIABLE = "FRAME_WITHOUT_AN_IMAGE"
RENDERS_ON_SECONDS = 0.2
WRITES_ITS_OTHER_FRAMES_AFTER_A_SIGN = f"""#!{sys.executable}
import json
import os
import sys
import time
from pathlib import Path

arguments = sys.argv[sys.argv.index("--") + 1 :]
output, *frames = arguments[2:]
sign = Path(os.environ["{SIGN_VARIABLE}"])
Path(output).mkdir()
for index, frame in enumerate(frames):
    deadline = time.monotonic() + {STAND_IN_PATIENCE_SECONDS}
    while index == 1 and not sign.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    if index == 1:
        time.sleep({RENDERS_ON_SECONDS})
    image = Path(output) / f"{{frame}}.png"
    if frame != os.environ.get("{NO_IMAGE_VARIABLE}"):
        image.write_bytes(bytes.fromhex("{ONE_PIXEL_PNG.hex()}"))
    rendered = {{"frame": int(frame), "path": str(image), "scene_device": None}}
    print("berd-frame " + json.dumps(rendered), flush=True)
Path(os.environ["{ALL_WRITTEN_VARIABLE}"]).touch()
"""
HOLDS_WHAT_WAITED_SECONDS = 0.3


class StorageDownError(Exception):
    pass


class ListsTogether(LocalFolderStorage):
    def __init__(self, root: Path, attempts: int) -> None:
        super().__init__(root)
        self.put_keys: list[str] = []
        self._all_listed = threading.Barrier(attempts)

    def list(self, prefix: str = "") -> Sequence[StoredObject]:
        listing = super().list(prefix)
        self._all_listed.wait(timeout=BLENDER_TIMEOUT_SECONDS)
        return listing

    def put_all(self, objects: Mapping[str, bytes]) -> None:
        self.put_keys.extend(objects)
        super().put_all(objects)


class TellsWhatItWrites(LocalFolderStorage):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.written: list[list[str]] = []

    def put_all(self, objects: Mapping[str, bytes]) -> None:
        super().put_all(objects)
        self.written.append(list(objects))


class SlowAtItsFirstWrite(LocalFolderStorage):
    """Its first write lasts until Blender has written its other frames."""

    def __init__(self, root: Path, sign: Path, all_written: Path) -> None:
        super().__init__(root)
        self.sign = sign
        self.all_written = all_written
        self.written: list[list[str]] = []
        self.wrote_first_at: float | None = None

    def put_all(self, objects: Mapping[str, bytes]) -> None:
        if not self.written:
            self.sign.touch()
            deadline = time.monotonic() + STAND_IN_PATIENCE_SECONDS
            while not self.all_written.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            time.sleep(HOLDS_WHAT_WAITED_SECONDS)
            self.wrote_first_at = time.monotonic()
        super().put_all(objects)
        self.written.append(list(objects))


class VolumeSlowAtItsFirstCommit:
    """Stands for a mounted Volume whose first commit lasts until Blender is done."""

    def __init__(self, sign: Path, all_written: Path) -> None:
        self.sign = sign
        self.all_written = all_written
        self.commits = 0

    def commit(self) -> None:
        if not self.commits:
            self.sign.touch()
            deadline = time.monotonic() + STAND_IN_PATIENCE_SECONDS
            while not self.all_written.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            time.sleep(HOLDS_WHAT_WAITED_SECONDS)
        self.commits += 1

    def reload(self) -> None:
        pass


class GoesDown(LocalFolderStorage):
    def __init__(self, root: Path, writes_before_down: int) -> None:
        super().__init__(root)
        self._writes_left = writes_before_down

    def put_all(self, objects: Mapping[str, bytes]) -> None:
        if self._writes_left == 0:
            raise StorageDownError
        self._writes_left -= 1
        super().put_all(objects)


@pytest.fixture
def spec(blender_version: str) -> JobSpec:
    return JobSpec(
        snapshot_id=SNAPSHOT_ID,
        blender_version=blender_version,
        frame_start=1,
        frame_end=4,
        frame_rate=24,
    )


@pytest.fixture
def storage_root(tmp_path: Path) -> Path:
    return tmp_path / "storage"


@pytest.fixture
def storage(storage_root: Path, scene_file: Path, spec: JobSpec) -> Storage:
    storage = LocalFolderStorage(storage_root)
    storage.put_file(scene_key(SNAPSHOT_ID), scene_file)
    storage.put(spec_key(JOB_ID), spec.to_json().encode())
    return storage


@pytest.fixture
def writes_its_other_frames_after_a_sign(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[[Path], Path]:
    def stand_in_waiting_for(sign: Path) -> Path:
        path = tmp_path / "blender-that-waits-for-a-sign"
        path.write_text(WRITES_ITS_OTHER_FRAMES_AFTER_A_SIGN)
        path.chmod(0o755)
        monkeypatch.setenv(SIGN_VARIABLE, str(sign))
        monkeypatch.setenv(ALL_WRITTEN_VARIABLE, str(tmp_path / "all-written"))
        return path

    return stand_in_waiting_for


@pytest.fixture
def renders_until_its_frame_is_stored(
    storage_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Path:
    stand_in = tmp_path / "blender"
    stand_in.write_text(RENDERS_UNTIL_ITS_FRAME_IS_STORED)
    stand_in.chmod(0o755)
    monkeypatch.setenv(STORED_FRAME_VARIABLE, str(storage_root / frame_key(JOB_ID, 1)))
    return stand_in


@pytest.fixture
def stand_in_that_prints(tmp_path: Path) -> Callable[..., Path]:
    def stand_in(*logs: str) -> Path:
        *logs, scene_device = logs
        path = tmp_path / "blender-that-prints"
        path.write_text(
            PRINTS_A_LOG_FOR_EACH_FRAME.format(logs=logs, scene_device=scene_device)
        )
        path.chmod(0o755)
        return path

    return stand_in


def without_its_time(frame: Rendered) -> tuple[object, ...]:
    return frame.frame, frame.image, frame.scene_device, frame.devices


def keys(objects: Sequence[StoredObject]) -> list[str]:
    return [stored.key for stored in objects]


def device_records(storage: Storage) -> list[RenderedOn]:
    records = keys(storage.list(devices_prefix(JOB_ID)))
    return rendered_on(JOB_ID, records, storage.get)


def test_chunk_tells_when_it_has_the_job_the_scene_blender_and_its_first_frame(
    storage: Storage, blender: Path
) -> None:
    told: list[str] = []

    render_chunk(storage, JOB_ID, Chunk(2, 3), blender=blender, tell=told.append)

    *steps, how_the_frames_went = told
    assert steps == [JOB_READ, SCENE_FETCHED, BLENDER_STARTS, FIRST_FRAME_STORED]
    assert steps == [
        "the job is read from storage",
        "the scene is fetched",
        "Blender starts",
        "the first frame is stored",
    ]
    assert re.fullmatch(
        r"Blender wrote the 2 frames in \d+\.\d\d seconds, and they went to storage "
        r"in (1 write|2 writes), the last one \d+\.\d\d seconds after it was written",
        how_the_frames_went,
    )


def test_chunk_with_nothing_left_to_render_tells_only_that_it_read_the_job(
    storage: Storage, blender: Path
) -> None:
    render_chunk(storage, JOB_ID, Chunk(2, 3), blender=blender)
    told: list[str] = []

    render_chunk(storage, JOB_ID, Chunk(2, 3), blender=NO_BLENDER, tell=told.append)

    assert told == [JOB_READ]


def test_chunk_adds_only_its_frames_and_their_device_record_to_the_job(
    storage: Storage, blender: Path, scene_size: tuple[int, int]
) -> None:
    assert render_chunk(storage, JOB_ID, Chunk(2, 3), blender=blender) == [2, 3]

    (record,) = keys(storage.list(devices_prefix(JOB_ID)))
    assert keys(storage.list(job_prefix(JOB_ID))) == [
        record,
        frame_key(JOB_ID, 2),
        frame_key(JOB_ID, 3),
        spec_key(JOB_ID),
    ]
    for frame in (2, 3):
        image = storage.get(frame_key(JOB_ID, frame))
        assert png_size(image) == scene_size
        assert int(FRAME_STAMP.search(image)[1]) == frame


def test_chunk_of_a_job_that_names_a_resolution_renders_its_frames_at_that_resolution(
    storage: Storage, spec: JobSpec, blender: Path, scene_size: tuple[int, int]
) -> None:
    another = replace(spec, width=24, height=10)
    storage.put(spec_key(SPLIT_JOB_ID), another.to_json().encode())

    assert render_chunk(storage, SPLIT_JOB_ID, Chunk(2, 3), blender=blender) == [2, 3]

    assert scene_size != (24, 10)
    for frame in (2, 3):
        image = storage.get(frame_key(SPLIT_JOB_ID, frame))
        assert png_size(image) == (24, 10)
        assert int(FRAME_STAMP.search(image)[1]) == frame


def saved_with(blender: Path, scene: Path, changed: Path, changes: str) -> Path:
    subprocess.run(
        [
            blender,
            "--background",
            scene,
            "--python-exit-code",
            "1",
            "--python-expr",
            SAVE_CHANGED.format(changes=changes),
            "--",
            changed,
        ],
        check=True,
        capture_output=True,
    )
    return changed


def test_resolution_of_a_job_is_the_size_of_its_frames_whatever_percentage_the_scene_has(
    storage: Storage,
    spec: JobSpec,
    scene_file: Path,
    blender: Path,
    tmp_path: Path,
) -> None:
    at_half = saved_with(
        blender,
        scene_file,
        tmp_path / "at-half.blend",
        "scene.render.resolution_percentage = 50",
    )
    storage.put_file(scene_key(CHANGED_SCENE), at_half)
    of_that_scene = replace(spec, snapshot_id=CHANGED_SCENE)
    named = replace(of_that_scene, width=24, height=10)
    storage.put(spec_key(SPLIT_JOB_ID), of_that_scene.to_json().encode())
    storage.put(spec_key(OTHER_JOB_ID), named.to_json().encode())

    render_chunk(storage, SPLIT_JOB_ID, Chunk(2, 2), blender=blender)
    render_chunk(storage, OTHER_JOB_ID, Chunk(2, 2), blender=blender)

    assert png_size(storage.get(frame_key(SPLIT_JOB_ID, 2))) == (48, 27)
    assert png_size(storage.get(frame_key(OTHER_JOB_ID, 2))) == (24, 10)


@pytest.fixture
def frame_two_of(
    storage: Storage,
    spec: JobSpec,
    blender: Path,
    read_pixels: Callable[[Path], bytes],
    tmp_path: Path,
) -> Callable[..., bytes]:
    """The pixels of frame 2 of a new job of a snapshot, with what the job names."""
    jobs: list[str] = []

    def rendered(snapshot_id: str = SNAPSHOT_ID, **named: int) -> bytes:
        job_id = f"{len(jobs) + 1:012x}"
        jobs.append(job_id)
        job = replace(spec, snapshot_id=snapshot_id, **named)
        storage.put(spec_key(job_id), job.to_json().encode())
        render_chunk(storage, job_id, Chunk(2, 2), blender=blender)
        image = tmp_path / f"{job_id}.png"
        storage.get_file(frame_key(job_id, 2), image)
        return read_pixels(image)

    return rendered


def test_job_that_names_samples_renders_what_its_scene_renders_with_that_number(
    storage: Storage,
    scene_file: Path,
    blender: Path,
    tmp_path: Path,
    frame_two_of: Callable[..., bytes],
) -> None:
    with_one = saved_with(
        blender, scene_file, tmp_path / "one.blend", "scene.cycles.samples = 1"
    )
    storage.put_file(scene_key(CHANGED_SCENE), with_one)

    asked_for_one = frame_two_of(samples=1)

    assert asked_for_one == frame_two_of(CHANGED_SCENE)
    assert asked_for_one != frame_two_of()
    assert frame_two_of(samples=4) == frame_two_of()


def test_samples_of_a_job_are_those_of_a_view_layer_that_has_a_number_of_its_own_too(
    storage: Storage,
    scene_file: Path,
    blender: Path,
    tmp_path: Path,
    frame_two_of: Callable[..., bytes],
) -> None:
    with_one = saved_with(
        blender, scene_file, tmp_path / "one.blend", "scene.cycles.samples = 1"
    )
    layer_with_two = saved_with(
        blender,
        scene_file,
        tmp_path / "layer.blend",
        "scene.view_layers[0].samples = 2",
    )
    storage.put_file(scene_key(CHANGED_SCENE), with_one)
    storage.put_file(scene_key(SCENE_WITH_A_LAYER_OF_ITS_OWN), layer_with_two)

    as_the_layer_has_it = frame_two_of(SCENE_WITH_A_LAYER_OF_ITS_OWN)
    asked_for_one = frame_two_of(SCENE_WITH_A_LAYER_OF_ITS_OWN, samples=1)

    assert as_the_layer_has_it != frame_two_of()
    assert asked_for_one == frame_two_of(CHANGED_SCENE)
    assert asked_for_one != as_the_layer_has_it


def test_job_that_names_the_resolution_of_its_scene_renders_what_a_job_that_names_none_does(
    storage: Storage,
    spec: JobSpec,
    blender: Path,
    scene_size: tuple[int, int],
    read_pixels: Callable[[Path], bytes],
    tmp_path: Path,
) -> None:
    named = replace(spec, width=scene_size[0], height=scene_size[1])
    storage.put(spec_key(SPLIT_JOB_ID), named.to_json().encode())

    render_chunk(storage, JOB_ID, Chunk(1, 2), blender=blender)
    render_chunk(storage, SPLIT_JOB_ID, Chunk(1, 2), blender=blender)

    def pixels(job_id: str) -> list[bytes]:
        frames = []
        for frame in (1, 2):
            image = tmp_path / f"{job_id}-{frame}.png"
            storage.get_file(frame_key(job_id, frame), image)
            frames.append(read_pixels(image))
        return frames

    assert pixels(SPLIT_JOB_ID) == pixels(JOB_ID)


@pytest.mark.parametrize(
    ("named", "gpu_backend", "before_the_version"),
    [
        ({}, None, []),
        ({"width": 1351, "height": 1013}, None, ["--resolution", "1351", "1013"]),
        ({"samples": 250}, None, ["--samples", "250"]),
        (
            {"width": 1351, "height": 1013, "samples": 250},
            "OPTIX",
            [
                "--gpu-backend",
                "OPTIX",
                "--resolution",
                "1351",
                "1013",
                "--samples",
                "250",
            ],
        ),
    ],
)
def test_render_script_is_given_the_resolution_and_the_samples_of_a_job_as_numbers(
    storage: Storage,
    spec: JobSpec,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    named: dict[str, int],
    gpu_backend: str | None,
    before_the_version: list[str],
) -> None:
    asked = tmp_path / "asked.json"
    stand_in = tmp_path / "blender-that-tells-what-it-was-asked"
    stand_in.write_text(TELLS_WHAT_IT_WAS_ASKED)
    stand_in.chmod(0o755)
    monkeypatch.setenv(ASKED_VARIABLE, str(asked))
    storage.put(spec_key(SPLIT_JOB_ID), replace(spec, **named).to_json().encode())

    with pytest.raises(RenderError, match="Blender finished after frames"):
        render_chunk(
            storage,
            SPLIT_JOB_ID,
            Chunk(2, 3),
            blender=stand_in,
            gpu_backend=gpu_backend,
        )

    arguments = json.loads(asked.read_text())
    assert arguments[: len(before_the_version) + 1] == [
        *before_the_version,
        spec.blender_version,
    ]
    assert arguments[-2:] == ["2", "3"]
    assert len(arguments) == len(before_the_version) + 5


def test_range_split_across_two_blender_processes_matches_one_run_pixel_for_pixel(
    storage: Storage,
    spec: JobSpec,
    blender: Path,
    read_pixels: Callable[[Path], bytes],
    tmp_path: Path,
) -> None:
    storage.put(spec_key(SPLIT_JOB_ID), spec.to_json().encode())

    render_chunk(storage, JOB_ID, Chunk(1, 4), blender=blender)
    render_chunk(storage, SPLIT_JOB_ID, Chunk(1, 2), blender=blender)
    render_chunk(storage, SPLIT_JOB_ID, Chunk(3, 4), blender=blender)

    def pixels(job_id: str) -> list[bytes]:
        frames = []
        for frame in spec.frames:
            image = tmp_path / f"{job_id}-{frame}.png"
            storage.get_file(frame_key(job_id, frame), image)
            frames.append(read_pixels(image))
        return frames

    one_run = pixels(JOB_ID)
    assert pixels(SPLIT_JOB_ID) == one_run
    assert len(set(one_run)) == len(spec.frames)


def test_repeating_a_chunk_starts_no_blender_and_changes_nothing(
    storage: Storage, blender: Path
) -> None:
    render_chunk(storage, JOB_ID, Chunk(1, 2), blender=blender)
    before = {key: storage.get(key) for key in keys(storage.list())}

    assert render_chunk(storage, JOB_ID, Chunk(1, 2), blender=NO_BLENDER) == []

    assert {key: storage.get(key) for key in keys(storage.list())} == before


def test_only_frames_missing_from_storage_are_rendered(
    storage: Storage, blender: Path
) -> None:
    storage.put(frame_key(JOB_ID, 2), b"rendered earlier")

    assert render_chunk(storage, JOB_ID, Chunk(1, 3), blender=blender) == [1, 3]

    assert storage.get(frame_key(JOB_ID, 2)) == b"rendered earlier"


def test_caller_is_told_of_each_frame_once_it_is_stored(
    storage: Storage, blender: Path
) -> None:
    stored_when_told: list[tuple[int, bool]] = []
    written_at: list[float] = []
    started = time.monotonic()

    def on_frame(frame: int, rendered_at: float) -> None:
        keys = [found.key for found in storage.list(frames_prefix(JOB_ID))]
        stored_when_told.append((frame, frame_key(JOB_ID, frame) in keys))
        written_at.append(rendered_at)

    render_chunk(storage, JOB_ID, Chunk(2, 3), blender=blender, on_frame=on_frame)

    assert stored_when_told == [(2, True), (3, True)]
    assert started < written_at[0] < written_at[1] < time.monotonic()


def test_two_attempts_at_one_chunk_at_the_same_time_both_succeed(
    storage: Storage, storage_root: Path, blender: Path
) -> None:
    shared = ListsTogether(storage_root, attempts=2)

    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = [
            pool.submit(render_chunk, shared, JOB_ID, Chunk(1, 2), blender=blender)
            for _ in range(2)
        ]
        rendered = [attempt.result() for attempt in attempts]

    assert rendered == [[1, 2], [1, 2]]
    (record,) = keys(storage.list(devices_prefix(JOB_ID)))
    assert sorted(shared.put_keys) == sorted(
        [record, frame_key(JOB_ID, 1), frame_key(JOB_ID, 2)] * 2
    )
    assert keys(storage.list(job_prefix(JOB_ID))) == [
        record,
        frame_key(JOB_ID, 1),
        frame_key(JOB_ID, 2),
        spec_key(JOB_ID),
    ]


def test_frame_reaches_storage_while_blender_is_still_rendering(
    storage: Storage, renders_until_its_frame_is_stored: Path
) -> None:
    rendered = render_chunk(
        storage, JOB_ID, Chunk(1, 1), blender=renders_until_its_frame_is_stored
    )

    assert rendered == [1]
    assert storage.get(frame_key(JOB_ID, 1)) == ONE_PIXEL_PNG


def test_blender_is_stopped_when_its_frame_cannot_be_stored(
    storage: Storage, storage_root: Path, renders_until_its_frame_is_stored: Path
) -> None:
    started = time.monotonic()

    with pytest.raises(StorageDownError):
        render_chunk(
            GoesDown(storage_root, writes_before_down=0),
            JOB_ID,
            Chunk(1, 1),
            blender=renders_until_its_frame_is_stored,
        )

    assert time.monotonic() - started < STAND_IN_PATIENCE_SECONDS / 2


def stand_in(tmp_path: Path, program: str) -> Path:
    path = tmp_path / "blender-stand-in"
    path.write_text(f"#!{sys.executable}\n{program}")
    path.chmod(0o755)
    return path


class StopsAtTheLook(Exception):
    pass


@pytest.mark.parametrize(
    "program",
    [
        f"import time\ntime.sleep({STAND_IN_PATIENCE_SECONDS})\n",
        "import time\n"
        f"for _ in range({STAND_IN_PATIENCE_SECONDS * 200}):\n"
        "    print('a line of the log', flush=True)\n"
        "    time.sleep(0.005)\n",
    ],
    ids=["silent", "writes its log all the time"],
)
def test_caller_is_asked_on_a_clock_while_blender_stores_no_frame_and_can_stop_it(
    storage: Storage, tmp_path: Path, program: str
) -> None:
    looks = []

    def stop_at_the_third_look() -> None:
        looks.append(time.monotonic())
        if len(looks) == 3:
            raise StopsAtTheLook

    started = time.monotonic()

    with pytest.raises(StopsAtTheLook):
        render_chunk(
            storage,
            JOB_ID,
            Chunk(1, 1),
            blender=stand_in(tmp_path, program),
            on_clock=stop_at_the_third_look,
            every=0.1,
        )

    assert time.monotonic() - started < STAND_IN_PATIENCE_SECONDS / 2
    between = [later - earlier for earlier, later in pairwise(looks)]
    assert all(0.1 <= seconds < 1 for seconds in between)
    assert keys(storage.list(frames_prefix(JOB_ID))) == []


def test_chunk_whose_caller_is_asked_on_a_clock_stores_every_frame_in_order(
    storage: Storage, blender: Path
) -> None:
    looks = []

    rendered = render_chunk(
        storage,
        JOB_ID,
        Chunk(1, 4),
        blender=blender,
        on_clock=lambda: looks.append(len(keys(storage.list(frames_prefix(JOB_ID))))),
        every=0.02,
    )

    assert rendered == [1, 2, 3, 4]
    assert keys(storage.list(frames_prefix(JOB_ID))) == [
        frame_key(JOB_ID, frame) for frame in (1, 2, 3, 4)
    ]
    assert len(looks) > 3
    assert looks == sorted(looks)


def test_lines_come_in_their_order_with_a_tick_each_time_the_clock_has_run() -> None:
    def output() -> Iterator[str]:
        yield "first\n"
        time.sleep(0.25)
        yield "second\n"
        yield "third\n"

    began = time.monotonic()
    came = list(LinesAndTicks(output(), every=0.1))

    lines = [line for line in came if isinstance(line, tuple)]
    assert [line for _, line in lines] == ["first\n", "second\n", "third\n"]
    assert came[0] == lines[0]
    assert came[1] is NOTHING_WAITS
    assert came[2:4] == [TICK, TICK]
    assert came[-1] is NOTHING_WAITS
    read_at = [at for at, _ in lines]
    assert began <= read_at[0] < read_at[0] + 0.25 <= read_at[1] <= read_at[2]


def test_line_has_the_time_it_came_at_also_when_it_is_taken_up_later() -> None:
    lines = LinesAndTicks(iter(["first\n", "second\n"]), every=None)
    first_at, _ = next(lines)

    time.sleep(0.2)
    second_at, second = next(lines)

    assert second == "second\n"
    assert second_at - first_at < 0.1
    assert list(lines) == [NOTHING_WAITS]


def test_nothing_waits_is_told_once_for_the_lines_that_were_passed_on() -> None:
    def output() -> Iterator[str]:
        yield "first\n"
        time.sleep(0.3)
        yield "second\n"

    came = list(LinesAndTicks(output(), every=None))

    assert len(came) == 4
    assert [came[0][1], came[1], came[2][1], came[3]] == [
        "first\n",
        NOTHING_WAITS,
        "second\n",
        NOTHING_WAITS,
    ]


def test_output_that_cannot_be_read_fails_the_one_who_reads_its_lines() -> None:
    def output() -> Iterator[str]:
        yield "first\n"
        raise OSError("The pipe broke")

    lines = LinesAndTicks(output(), every=60)

    assert next(lines)[1] == "first\n"
    with pytest.raises(OSError, match="The pipe broke"):
        list(lines)


def test_chunk_that_stops_midway_keeps_the_frames_it_finished(
    storage: Storage,
    storage_root: Path,
    blender: Path,
    writes_its_other_frames_after_a_sign: Callable[[Path], Path],
) -> None:
    once_its_first_frame_is_stored = writes_its_other_frames_after_a_sign(
        storage_root / frame_key(JOB_ID, 1)
    )

    with pytest.raises(StorageDownError):
        render_chunk(
            GoesDown(storage_root, writes_before_down=1),
            JOB_ID,
            Chunk(1, 4),
            blender=once_its_first_frame_is_stored,
        )

    assert keys(storage.list(frames_prefix(JOB_ID))) == [frame_key(JOB_ID, 1)]
    assert render_chunk(storage, JOB_ID, Chunk(1, 4), blender=blender) == [2, 3, 4]


def test_frames_blender_wrote_while_one_was_stored_go_to_storage_together(
    storage: Storage,
    storage_root: Path,
    tmp_path: Path,
    writes_its_other_frames_after_a_sign: Callable[[Path], Path],
) -> None:
    sign = tmp_path / "the-first-write-began"
    slow = SlowAtItsFirstWrite(storage_root, sign, tmp_path / "all-written")
    written_at: dict[int, float] = {}
    told: list[str] = []
    told_at: list[float] = []

    def tell(what: str) -> None:
        told.append(what)
        told_at.append(time.monotonic())

    rendered = render_chunk(
        slow,
        JOB_ID,
        Chunk(1, 4),
        blender=writes_its_other_frames_after_a_sign(sign),
        on_frame=written_at.__setitem__,
        tell=tell,
    )

    assert rendered == [1, 2, 3, 4]
    assert slow.written == [
        [frame_key(JOB_ID, 1)],
        [frame_key(JOB_ID, frame) for frame in (2, 3, 4)],
    ]
    assert list(written_at) == [1, 2, 3, 4]
    assert written_at[1] < written_at[2] <= written_at[3] <= written_at[4]
    assert written_at[4] < slow.wrote_first_at - HOLDS_WHAT_WAITED_SECONDS / 2
    assert re.fullmatch(
        r"Blender wrote the 4 frames in \d+\.\d\d seconds, and they went to "
        r"storage in 2 writes, the last one \d+\.\d\d seconds after it was written",
        told[-1],
    )
    waited = float(told[-1].rpartition("the last one ")[2].split()[0])
    assert waited == pytest.approx(
        slow.wrote_first_at - written_at[4], abs=RENDERS_ON_SECONDS / 2
    )
    blender_took = float(told[-1].partition(" frames in ")[2].split()[0])
    blender_started_at = told_at[told.index(BLENDER_STARTS)]
    assert written_at[4] - written_at[1] >= RENDERS_ON_SECONDS
    assert blender_took == pytest.approx(
        written_at[4] - blender_started_at, abs=RENDERS_ON_SECONDS / 4
    )


def test_four_frames_on_a_mounted_volume_take_four_commits_when_three_of_them_waited(
    storage: Storage,
    storage_root: Path,
    tmp_path: Path,
    writes_its_other_frames_after_a_sign: Callable[[Path], Path],
) -> None:
    sign = tmp_path / "the-first-commit-began"
    volume = VolumeSlowAtItsFirstCommit(sign, tmp_path / "all-written")
    on_its_mount = MountOnlyStorage(volume, LocalFolderStorage(storage_root))

    rendered = render_chunk(
        on_its_mount,
        JOB_ID,
        Chunk(1, 4),
        blender=writes_its_other_frames_after_a_sign(sign),
    )

    assert rendered == [1, 2, 3, 4]
    assert volume.commits == 4
    assert keys(storage.list(frames_prefix(JOB_ID))) == [
        frame_key(JOB_ID, frame) for frame in (1, 2, 3, 4)
    ]


BESIDE = f"{job_prefix(JOB_ID)}frame-times/frames_0001_0004.json"


class HandsOverOnce:
    """Objects of a caller that are there once a frame was stored, and are taken once."""

    def __init__(self, after_frame: int) -> None:
        self.after_frame = after_frame
        self.to_store: dict[str, bytes] = {}

    def on_frame(self, frame: int, rendered_at: float) -> None:
        if frame == self.after_frame:
            self.to_store[BESIDE] = b"[4.0, 4.5, 5.0]"

    def beside_the_frames(self) -> dict[str, bytes]:
        taken, self.to_store = self.to_store, {}
        return taken


def test_objects_of_the_caller_go_to_storage_with_the_frames_that_wait(
    storage: Storage,
    storage_root: Path,
    tmp_path: Path,
    writes_its_other_frames_after_a_sign: Callable[[Path], Path],
) -> None:
    sign = tmp_path / "the-first-write-began"
    slow = SlowAtItsFirstWrite(storage_root, sign, tmp_path / "all-written")
    caller = HandsOverOnce(after_frame=1)

    render_chunk(
        slow,
        JOB_ID,
        Chunk(1, 4),
        blender=writes_its_other_frames_after_a_sign(sign),
        on_frame=caller.on_frame,
        beside_the_frames=caller.beside_the_frames,
    )

    assert slow.written == [
        [frame_key(JOB_ID, 1)],
        [*(frame_key(JOB_ID, frame) for frame in (2, 3, 4)), BESIDE],
    ]
    assert storage.get(BESIDE) == b"[4.0, 4.5, 5.0]"


def test_objects_of_the_caller_get_a_write_of_their_own_as_soon_as_no_frame_waits(
    storage: Storage,
    storage_root: Path,
    writes_its_other_frames_after_a_sign: Callable[[Path], Path],
) -> None:
    telling = TellsWhatItWrites(storage_root)
    caller = HandsOverOnce(after_frame=1)
    once_they_are_stored = writes_its_other_frames_after_a_sign(storage_root / BESIDE)

    rendered = render_chunk(
        telling,
        JOB_ID,
        Chunk(1, 4),
        blender=once_they_are_stored,
        on_frame=caller.on_frame,
        beside_the_frames=caller.beside_the_frames,
    )

    assert rendered == [1, 2, 3, 4]
    assert telling.written[:2] == [[frame_key(JOB_ID, 1)], [BESIDE]]
    assert [key for write in telling.written for key in write].count(BESIDE) == 1


def test_objects_of_the_caller_that_came_with_the_last_frame_are_stored_at_the_end(
    storage: Storage,
    storage_root: Path,
    stand_in_that_prints: Callable[..., Path],
) -> None:
    telling = TellsWhatItWrites(storage_root)
    caller = HandsOverOnce(after_frame=4)

    render_chunk(
        telling,
        JOB_ID,
        Chunk(1, 4),
        blender=stand_in_that_prints("Fra:1 Mem:9.63M | Rendering\n", None),
        on_frame=caller.on_frame,
        beside_the_frames=caller.beside_the_frames,
    )

    assert telling.written[-1] == [BESIDE]
    assert [key for write in telling.written for key in write] == [
        *(frame_key(JOB_ID, frame) for frame in (1, 2, 3, 4)),
        BESIDE,
    ]


def test_caller_with_nothing_beside_its_frames_gets_no_write_for_it(
    storage: Storage,
    storage_root: Path,
    stand_in_that_prints: Callable[..., Path],
) -> None:
    telling = TellsWhatItWrites(storage_root)

    render_chunk(
        telling,
        JOB_ID,
        Chunk(1, 4),
        blender=stand_in_that_prints("Fra:1 Mem:9.63M | Rendering\n", None),
    )

    assert all(telling.written)
    assert [key for write in telling.written for key in write] == [
        frame_key(JOB_ID, frame) for frame in (1, 2, 3, 4)
    ]


def test_chunk_of_one_frame_tells_of_one_frame_and_one_write(
    storage: Storage, stand_in_that_prints: Callable[..., Path]
) -> None:
    told: list[str] = []

    render_chunk(
        storage,
        JOB_ID,
        Chunk(3, 3),
        blender=stand_in_that_prints(MAC_ON_METAL, "GPU"),
        tell=told.append,
    )

    assert re.fullmatch(
        r"Blender wrote the 1 frame in \d+\.\d\d seconds, and it went to storage in "
        r"1 write, the last one \d+\.\d\d seconds after it was written",
        told[-1],
    )


def test_frames_before_an_image_that_is_not_whole_are_stored_and_no_later_one(
    storage: Storage,
    storage_root: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    writes_its_other_frames_after_a_sign: Callable[[Path], Path],
) -> None:
    sign = tmp_path / "the-first-write-began"
    slow = SlowAtItsFirstWrite(storage_root, sign, tmp_path / "all-written")
    without_its_third_image = writes_its_other_frames_after_a_sign(sign)
    monkeypatch.setenv(NO_IMAGE_VARIABLE, "3")

    with pytest.raises(RenderError, match="Blender wrote no image for frame 3"):
        render_chunk(slow, JOB_ID, Chunk(1, 4), blender=without_its_third_image)

    assert slow.written == [[frame_key(JOB_ID, 1)], [frame_key(JOB_ID, 2)]]
    assert keys(storage.list(frames_prefix(JOB_ID))) == [
        frame_key(JOB_ID, frame) for frame in (1, 2)
    ]


@pytest.mark.parametrize("image", [None, b"", ONE_PIXEL_PNG[:-1]])
def test_image_blender_did_not_finish_writing_is_not_stored(
    storage: Storage, tmp_path: Path, image: bytes | None
) -> None:
    path = tmp_path / "1.png"
    if image is not None:
        path.write_bytes(image)

    with pytest.raises(RenderError, match="frame 1"):
        whole_image(1, path)


@pytest.mark.parametrize(("start", "end"), [(0, 2), (3, 5), (3, 2), (5, 6)])
def test_frames_outside_the_job_are_refused(
    storage: Storage, start: int, end: int
) -> None:
    with pytest.raises(JobError, match=f"{start} to {end}"):
        render_chunk(storage, JOB_ID, Chunk(start, end), blender=NO_BLENDER)

    assert keys(storage.list(frames_prefix(JOB_ID))) == []


@pytest.mark.parametrize("rendered_earlier", [(), (1, 2)])
def test_chunk_of_a_cancelled_job_is_refused_and_starts_no_blender(
    storage: Storage, rendered_earlier: tuple[int, ...]
) -> None:
    for frame in rendered_earlier:
        storage.put(frame_key(JOB_ID, frame), b"rendered earlier")
    storage.put(cancel_key(JOB_ID), b"")
    before = keys(storage.list())

    with pytest.raises(JobError) as refused:
        render_chunk(storage, JOB_ID, Chunk(1, 2), blender=NO_BLENDER)

    assert str(refused.value) == (
        f"Job {JOB_ID} is cancelled, and a cancelled job renders no frames"
    )
    assert keys(storage.list()) == before


@pytest.mark.parametrize("ended_by", [["closed"], ["claim", "closed"]])
def test_chunk_of_a_job_that_one_of_the_given_keys_ends_is_refused_and_starts_no_blender(
    storage: Storage, ended_by: list[str]
) -> None:
    storage.put(f"{job_prefix(JOB_ID)}closed", b"")
    before = keys(storage.list())

    with pytest.raises(JobEndedError) as refused:
        render_chunk(
            storage,
            JOB_ID,
            Chunk(1, 2),
            blender=NO_BLENDER,
            ended_by=[job_prefix(JOB_ID) + key for key in ended_by],
        )

    assert str(refused.value) == (
        f"Job {JOB_ID} has ended, and a job that has ended renders no frames"
    )
    assert keys(storage.list()) == before


def test_key_that_ends_a_job_only_when_it_is_given_lets_the_chunk_render_otherwise(
    storage: Storage, blender: Path
) -> None:
    storage.put(f"{job_prefix(JOB_ID)}closed", b"")
    not_there = [f"{job_prefix(JOB_ID)}claim"]

    assert render_chunk(storage, JOB_ID, Chunk(1, 1), blender=blender) == [1]
    assert render_chunk(
        storage, JOB_ID, Chunk(2, 2), blender=blender, ended_by=not_there
    ) == [2]


def test_blender_other_than_the_one_the_job_names_is_refused(
    storage: Storage, spec: JobSpec, blender: Path
) -> None:
    storage.put(
        spec_key(JOB_ID), replace(spec, blender_version="5.2.4").to_json().encode()
    )

    with pytest.raises(RenderError, match=rf"5\.2\.4.*{spec.blender_version}"):
        render_chunk(storage, JOB_ID, Chunk(1, 1), blender=blender)

    assert keys(storage.list(frames_prefix(JOB_ID))) == []


def test_scene_blender_cannot_open_fails_with_what_blender_said(
    storage: Storage, blender: Path
) -> None:
    storage.put(scene_key(SNAPSHOT_ID), b"not a scene")

    with pytest.raises(RenderError, match="File format is not supported"):
        render_chunk(storage, JOB_ID, Chunk(1, 1), blender=blender)

    assert keys(storage.list(frames_prefix(JOB_ID))) == []


def test_blender_that_exits_cleanly_without_rendering_is_a_failure(
    storage: Storage,
) -> None:
    with pytest.raises(RenderError, match=r"asked for \[1, 2\]"):
        render_chunk(storage, JOB_ID, Chunk(1, 2), blender=shutil.which("true"))


def test_scripts_embedded_in_the_scene_do_not_run(
    storage: Storage, scene_file: Path, blender: Path, tmp_path: Path
) -> None:
    scripted_scene = tmp_path / "scripted.blend"
    subprocess.run(
        [
            blender,
            "--background",
            scene_file,
            "--python-exit-code",
            "1",
            "--python-expr",
            EMBED_SCRIPT,
            "--",
            scripted_scene,
        ],
        check=True,
        capture_output=True,
        timeout=BLENDER_TIMEOUT_SECONDS,
    )
    with_scripts = subprocess.run(
        [blender, "--background", "--enable-autoexec", scripted_scene],
        capture_output=True,
        timeout=BLENDER_TIMEOUT_SECONDS,
    )
    assert with_scripts.returncode == SCRIPT_EXIT_STATUS
    storage.put_file(scene_key(SNAPSHOT_ID), scripted_scene)

    assert render_chunk(storage, JOB_ID, Chunk(1, 1), blender=blender) == [1]


def test_chunk_records_the_device_cycles_rendered_its_frames_on(
    storage: Storage, blender: Path
) -> None:
    render_chunk(storage, JOB_ID, Chunk(2, 3), blender=blender)

    (record,) = device_records(storage)
    (device,) = record.devices
    assert (device.type, bool(device.name)) == ("CPU", True)
    assert record == RenderedOn(2, 3, "CPU", [device], None)


def test_record_names_the_gpu_as_cycles_reports_it_on_a_mac(
    storage: Storage, stand_in_that_prints: Callable[..., Path]
) -> None:
    mac = stand_in_that_prints(MAC_ON_METAL, "GPU")

    render_chunk(storage, JOB_ID, Chunk(1, 4), blender=mac)

    assert device_records(storage) == [RenderedOn(1, 4, "GPU", [METAL_GPU], None)]


def test_record_tells_the_cpu_render_of_a_gpu_scene_as_the_mac_logged_it(
    storage: Storage, stand_in_that_prints: Callable[..., Path]
) -> None:
    mac = stand_in_that_prints(MAC_ON_THE_CPU, "GPU")

    render_chunk(storage, JOB_ID, Chunk(1, 4), blender=mac)

    assert device_records(storage) == [
        RenderedOn(1, 4, "GPU", [Device("CPU", "Apple M5 Max")], NO_GPU)
    ]


def test_record_names_every_device_that_path_traced_and_not_the_denoiser(
    storage: Storage, stand_in_that_prints: Callable[..., Path]
) -> None:
    render_chunk(
        storage, JOB_ID, Chunk(1, 2), blender=stand_in_that_prints(GPU_AND_CPU, "GPU")
    )

    devices = [Device("OPTIX", "NVIDIA RTX PRO 6000"), Device("CPU", "AMD EPYC 9V84")]
    assert device_records(storage) == [RenderedOn(1, 2, "GPU", devices, None)]


def test_record_is_stored_once_and_before_the_first_frame(
    storage_root: Path,
    storage: Storage,
    stand_in_that_prints: Callable[..., Path],
) -> None:
    telling = TellsWhatItWrites(storage_root)

    render_chunk(
        telling, JOB_ID, Chunk(1, 3), blender=stand_in_that_prints(MAC_ON_METAL, "GPU")
    )

    (record,) = keys(storage.list(devices_prefix(JOB_ID)))
    stored = [key for together in telling.written for key in together]
    assert stored == [record, *(frame_key(JOB_ID, frame) for frame in (1, 2, 3))]


def test_chunk_whose_blender_reports_no_device_gets_no_record(
    storage: Storage, stand_in_that_prints: Callable[..., Path]
) -> None:
    other_engine = stand_in_that_prints("Fra:1 Mem:9.63M | Rendering\n", None)

    assert render_chunk(storage, JOB_ID, Chunk(1, 2), blender=other_engine) == [1, 2]

    assert keys(storage.list(devices_prefix(JOB_ID))) == []


@pytest.mark.parametrize(
    ("log", "drawn_by"),
    [
        (DRAWN_BY_THE_CARD, CARD_THAT_DRAWS),
        (DRAWN_IN_SOFTWARE, SOFTWARE_THAT_DRAWS),
    ],
    ids=["by-the-card-of-a-gpu-worker", "in-software-on-the-cpu"],
)
def test_record_names_what_blender_drew_the_frames_of_another_engine_with(
    storage: Storage,
    stand_in_that_prints: Callable[..., Path],
    log: str,
    drawn_by: Device,
) -> None:
    draws = stand_in_that_prints(log, None)

    render_chunk(storage, JOB_ID, Chunk(1, 4), blender=draws)

    assert device_records(storage) == [RenderedOn(1, 4, None, [drawn_by], None)]


def test_each_drawn_frame_is_reported_with_what_drew_it(tmp_path: Path) -> None:
    stand_in = tmp_path / "blender"
    stand_in.write_text(DRAWS_WITH_THE_CARD_AND_THEN_IN_SOFTWARE)
    stand_in.chmod(0o755)
    reported = []

    run_blender([str(stand_in)], reported.extend)

    assert [without_its_time(frame) for frame in reported] == [
        (1, Path("1.png"), None, [CARD_THAT_DRAWS]),
        (2, Path("2.png"), None, [SOFTWARE_THAT_DRAWS]),
    ]


def test_each_frame_is_reported_with_the_devices_of_its_own_render(
    tmp_path: Path,
) -> None:
    stand_in = tmp_path / "blender"
    stand_in.write_text(RENDERS_ON_THE_GPU_AND_THEN_ON_THE_CPU)
    stand_in.chmod(0o755)
    reported = []

    run_blender([str(stand_in)], reported.extend)

    assert [without_its_time(frame) for frame in reported] == [
        (1, Path("1.png"), "GPU", [METAL_GPU]),
        (2, Path("2.png"), "GPU", [Device("CPU", "Apple M5 Max")]),
    ]


def test_job_with_a_gpu_stores_the_frames_optix_rendered_as_modal_logged_them(
    storage: Storage, stand_in_that_prints: Callable[..., Path]
) -> None:
    on_modal = stand_in_that_prints(MODAL_ON_OPTIX, "GPU")

    rendered = render_chunk(
        storage, JOB_ID, Chunk(1, 4), blender=on_modal, gpu_backend="OPTIX"
    )

    assert rendered == [1, 2, 3, 4]
    assert device_records(storage) == [RenderedOn(1, 4, "GPU", [MODAL_GPU], None)]


def test_record_of_a_job_with_a_gpu_says_that_a_scene_on_the_cpu_rendered_on_the_gpu(
    storage: Storage, stand_in_that_prints: Callable[..., Path]
) -> None:
    on_modal = stand_in_that_prints(MODAL_ON_OPTIX, "CPU")

    render_chunk(storage, JOB_ID, Chunk(1, 4), blender=on_modal, gpu_backend="OPTIX")

    assert device_records(storage) == [
        RenderedOn(1, 4, "CPU", [MODAL_GPU], SET_TO_THE_GPU)
    ]


@pytest.mark.parametrize(
    ("log", "rendered_on"),
    [
        (ON_CUDA, 'CUDA "NVIDIA RTX PRO 6000 Blackwell Server Edition"'),
        (MAC_ON_THE_CPU, 'CPU "Apple M5 Max"'),
        (NO_DEVICE_REPORTED, "a device it did not report"),
    ],
    ids=["cuda", "cpu", "no-report"],
)
def test_job_with_a_gpu_stores_no_frame_that_optix_did_not_render(
    storage: Storage,
    stand_in_that_prints: Callable[..., Path],
    log: str,
    rendered_on: str,
) -> None:
    without_optix = stand_in_that_prints(log, "GPU")

    with pytest.raises(RenderError) as refusal:
        render_chunk(
            storage, JOB_ID, Chunk(1, 4), blender=without_optix, gpu_backend="OPTIX"
        )

    assert str(refusal.value) == (
        "The job renders on a GPU with OPTIX, and Cycles rendered frame 1 on "
        f"{rendered_on}. The frame is not stored."
    )
    assert keys(storage.list(job_prefix(JOB_ID))) == [spec_key(JOB_ID)]


def test_job_without_a_gpu_stores_what_any_device_rendered(
    storage: Storage, stand_in_that_prints: Callable[..., Path]
) -> None:
    on_cuda = stand_in_that_prints(ON_CUDA, "GPU")

    assert render_chunk(storage, JOB_ID, Chunk(1, 2), blender=on_cuda) == [1, 2]

    (record,) = device_records(storage)
    assert [device.type for device in record.devices] == ["CUDA"]


def test_job_with_a_gpu_stores_the_frames_of_another_engine_than_cycles(
    storage: Storage, stand_in_that_prints: Callable[..., Path]
) -> None:
    other_engine = stand_in_that_prints("Fra:1 Mem:9.63M | Rendering\n", None)

    rendered = render_chunk(
        storage, JOB_ID, Chunk(1, 2), blender=other_engine, gpu_backend="OPTIX"
    )

    assert rendered == [1, 2]
    assert keys(storage.list(devices_prefix(JOB_ID))) == []


def test_job_with_a_gpu_stores_the_frames_the_card_drew_and_records_the_card(
    storage: Storage, stand_in_that_prints: Callable[..., Path]
) -> None:
    draws = stand_in_that_prints(DRAWN_BY_THE_CARD, None)

    rendered = render_chunk(
        storage, JOB_ID, Chunk(1, 2), blender=draws, gpu_backend="OPTIX"
    )

    assert rendered == [1, 2]
    assert device_records(storage) == [RenderedOn(1, 2, None, [CARD_THAT_DRAWS], None)]


def test_job_with_a_gpu_stores_no_frame_that_blender_drew_in_software(
    storage: Storage, stand_in_that_prints: Callable[..., Path]
) -> None:
    in_software = stand_in_that_prints(DRAWN_IN_SOFTWARE, None)

    with pytest.raises(RenderError) as refused:
        render_chunk(
            storage, JOB_ID, Chunk(1, 2), blender=in_software, gpu_backend="OPTIX"
        )

    assert str(refused.value) == (
        "The job was given a GPU, and Blender drew frame 1 in software, on CPU "
        '"llvmpipe (LLVM 19.1.7, 256 bits)", and not with the card. The frame is '
        "not stored."
    )
    assert keys(storage.list(job_prefix(JOB_ID))) == [spec_key(JOB_ID)]


def test_job_with_a_gpu_stops_at_the_first_frame_that_blender_drew_in_software(
    storage: Storage, stand_in_that_prints: Callable[..., Path]
) -> None:
    loses_its_card = stand_in_that_prints(DRAWN_BY_THE_CARD, DRAWN_IN_SOFTWARE, None)

    with pytest.raises(RenderError, match="Blender drew frame 2 in software"):
        render_chunk(
            storage, JOB_ID, Chunk(1, 4), blender=loses_its_card, gpu_backend="OPTIX"
        )

    assert keys(storage.list(frames_prefix(JOB_ID))) == [frame_key(JOB_ID, 1)]
    assert device_records(storage) == [RenderedOn(1, 4, None, [CARD_THAT_DRAWS], None)]


def test_job_with_a_gpu_stops_at_the_first_frame_that_optix_did_not_render(
    storage: Storage, stand_in_that_prints: Callable[..., Path]
) -> None:
    loses_its_gpu = stand_in_that_prints(MODAL_ON_OPTIX, MAC_ON_THE_CPU, "GPU")

    with pytest.raises(RenderError, match="Cycles rendered frame 2 on CPU"):
        render_chunk(
            storage, JOB_ID, Chunk(1, 4), blender=loses_its_gpu, gpu_backend="OPTIX"
        )

    assert keys(storage.list(frames_prefix(JOB_ID))) == [frame_key(JOB_ID, 1)]
    assert device_records(storage) == [RenderedOn(1, 4, "GPU", [MODAL_GPU], None)]
