import re
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import pytest

from blendercloud.core.job import (
    Chunk,
    JobError,
    JobSpec,
    cancel_key,
    frame_key,
    frames_prefix,
    job_prefix,
    spec_key,
)
from blendercloud.core.local_storage import LocalFolderStorage
from blendercloud.core.storage import Storage, StoredObject
from blendercloud.worker.png import png_size
from blendercloud.worker.render_chunk import (
    RenderError,
    render_chunk,
    scene_key,
    store_frame,
)

JOB_ID = "3f9a1c0b77e2"
SPLIT_JOB_ID = "8d41e6a2c905"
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
print("blendercloud-frame " + json.dumps({{"frame": 1, "path": str(image)}}), flush=True)
deadline = time.monotonic() + {STAND_IN_PATIENCE_SECONDS}
while time.monotonic() < deadline:
    if Path(os.environ["{STORED_FRAME_VARIABLE}"]).is_file():
        sys.exit(0)
    time.sleep(0.01)
sys.exit(1)
"""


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

    def put(self, key: str, data: bytes) -> None:
        self.put_keys.append(key)
        super().put(key, data)


class GoesDown(LocalFolderStorage):
    def __init__(self, root: Path, renames_before_down: int) -> None:
        super().__init__(root)
        self._renames_left = renames_before_down

    def rename(self, source: str, destination: str) -> None:
        if self._renames_left == 0:
            raise StorageDownError
        self._renames_left -= 1
        super().rename(source, destination)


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
def renders_until_its_frame_is_stored(
    storage_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Path:
    stand_in = tmp_path / "blender"
    stand_in.write_text(RENDERS_UNTIL_ITS_FRAME_IS_STORED)
    stand_in.chmod(0o755)
    monkeypatch.setenv(STORED_FRAME_VARIABLE, str(storage_root / frame_key(JOB_ID, 1)))
    return stand_in


def keys(objects: Sequence[StoredObject]) -> list[str]:
    return [stored.key for stored in objects]


def test_chunk_adds_only_its_frames_to_the_job(
    storage: Storage, blender: Path, scene_size: tuple[int, int]
) -> None:
    assert render_chunk(storage, JOB_ID, Chunk(2, 3), blender=blender) == [2, 3]

    assert keys(storage.list(job_prefix(JOB_ID))) == [
        frame_key(JOB_ID, 2),
        frame_key(JOB_ID, 3),
        spec_key(JOB_ID),
    ]
    for frame in (2, 3):
        image = storage.get(frame_key(JOB_ID, frame))
        assert png_size(image) == scene_size
        assert int(FRAME_STAMP.search(image)[1]) == frame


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
    assert len(set(shared.put_keys)) == 4
    assert not any(key.startswith(frames_prefix(JOB_ID)) for key in shared.put_keys)
    assert keys(storage.list(job_prefix(JOB_ID))) == [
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
            GoesDown(storage_root, renames_before_down=0),
            JOB_ID,
            Chunk(1, 1),
            blender=renders_until_its_frame_is_stored,
        )

    assert time.monotonic() - started < STAND_IN_PATIENCE_SECONDS / 2


def test_chunk_that_stops_midway_keeps_the_frames_it_finished(
    storage: Storage, storage_root: Path, blender: Path
) -> None:
    with pytest.raises(StorageDownError):
        render_chunk(
            GoesDown(storage_root, renames_before_down=1),
            JOB_ID,
            Chunk(1, 4),
            blender=blender,
        )

    assert keys(storage.list(frames_prefix(JOB_ID))) == [frame_key(JOB_ID, 1)]
    assert render_chunk(storage, JOB_ID, Chunk(1, 4), blender=blender) == [2, 3, 4]


@pytest.mark.parametrize("image", [None, b"", ONE_PIXEL_PNG[:-1]])
def test_image_blender_did_not_finish_writing_is_not_stored(
    storage: Storage, tmp_path: Path, image: bytes | None
) -> None:
    path = tmp_path / "1.png"
    if image is not None:
        path.write_bytes(image)

    with pytest.raises(RenderError, match="frame 1"):
        store_frame(storage, JOB_ID, 1, path, f"{job_prefix(JOB_ID)}incoming/attempt/")

    assert keys(storage.list(job_prefix(JOB_ID))) == [spec_key(JOB_ID)]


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
