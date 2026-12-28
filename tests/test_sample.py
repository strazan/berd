import hashlib
import subprocess
import tarfile
import time
import zipfile
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from berd import operations, sample
from berd.backends.base import job_status
from berd.backends.local import LocalBackend
from berd.backends.modal_backend import pinned_for_modal
from berd.core.blender_lock import pinned_version
from berd.core.job import RUNNING, JobState, video_key
from berd.core.local_storage import LocalFolderStorage
from berd.core.snapshot import (
    MANIFEST_NAME,
    SCENE_NAME,
    Manifest,
    content_hash,
    manifest_key,
    read_manifest,
    save_snapshot_of_file,
    scene_key,
)

REPOSITORY = Path(__file__).resolve().parent.parent
MOST_BYTES_IN_THE_PACKAGE = 300_000
BUILD_SECONDS = 120
BLENDER_SECONDS = 120
WAIT_SECONDS = 120
NO_FFMPEG = "ffmpeg-must-not-start"
FRAME_LOOKED_AT = 19
SMALL = (160, 200)
MAX_MEAN_CHANNEL_ERROR = 1
RENDER_ONE_SMALL_FRAME = f"""
import sys

import bpy

scene = bpy.context.scene
scene.render.resolution_x, scene.render.resolution_y = {SMALL}
scene.frame_set({FRAME_LOOKED_AT})
scene.render.filepath = sys.argv[-1]
bpy.ops.render.render(write_still=True)
"""


def of_the_scene(manifest: Manifest) -> Manifest:
    return replace(
        manifest,
        snapshot_id="",
        created_at="",
        source=None,
        size=0,
        sha256="",
        files=(),
    )


def wait_for_the_end(storage: LocalFolderStorage, job_id: str) -> None:
    deadline = time.monotonic() + WAIT_SECONDS
    while job_status(storage, job_id).state in RUNNING:
        assert time.monotonic() < deadline, "the job of the sample did not end"
        time.sleep(0.05)


@pytest.fixture
def storage(tmp_path: Path) -> LocalFolderStorage:
    return LocalFolderStorage(tmp_path / "storage")


@pytest.fixture
def frame_of(
    blender: Path, read_pixels: Callable[[Path], bytes]
) -> Callable[..., bytes]:
    def render(scene: Path, image: Path) -> bytes:
        subprocess.run(
            [
                blender,
                "--background",
                "--factory-startup",
                scene,
                "--python-exit-code",
                "1",
                "--python-expr",
                RENDER_ONE_SMALL_FRAME,
                "--",
                image,
            ],
            check=True,
            capture_output=True,
            timeout=BLENDER_SECONDS,
        )
        return read_pixels(image)

    return render


def test_sample_is_a_whole_snapshot_of_the_scene_file_it_ships() -> None:
    manifest = sample.manifest()
    scene = sample.SCENE_FILE.read_bytes()

    [file] = manifest.files
    assert (file.path, file.size) == (SCENE_NAME, len(scene))
    assert file.sha256 == hashlib.sha256(scene).hexdigest()
    assert manifest.size == len(scene)
    assert manifest.sha256 == content_hash(manifest.files)
    assert manifest.findings == ()


def test_sample_is_named_by_its_hash_and_names_no_path_of_a_machine() -> None:
    manifest = sample.manifest()

    assert manifest.snapshot_id == manifest.sha256[: sample.ID_LENGTH]
    assert manifest.source is None
    assert "/" not in sample.MANIFEST_FILE.read_text()


def test_sample_is_two_seconds_of_cycles_at_640_by_800() -> None:
    manifest = sample.manifest()

    assert (manifest.scene, manifest.engine) == (sample.NAME, "CYCLES")
    assert (manifest.frame_start, manifest.frame_end, manifest.frame_step) == (1, 48, 1)
    assert manifest.frame_rate == 24
    assert manifest.resolution == (640, 800)


def test_sample_was_saved_by_the_blender_that_renders_here_and_on_modal() -> None:
    saved_with = sample.manifest().blender_version

    assert saved_with == pinned_version()
    assert saved_with in pinned_for_modal()


def test_sample_is_small_in_the_package() -> None:
    files = [sample.SCENE_FILE, sample.MANIFEST_FILE, sample.BUILDS_THE_SCENE]

    assert sum(file.stat().st_size for file in files) <= MOST_BYTES_IN_THE_PACKAGE


def test_manifest_of_the_sample_says_what_a_snapshot_of_its_scene_says(
    storage: LocalFolderStorage, blender: Path
) -> None:
    saved = save_snapshot_of_file(storage, sample.SCENE_FILE, blender)

    assert of_the_scene(saved) == of_the_scene(sample.manifest())


def test_stored_sample_is_its_scene_and_its_manifest_under_one_id_each_time(
    storage: LocalFolderStorage,
) -> None:
    first = sample.store(storage)
    stored = {kept.key: storage.get(kept.key) for kept in storage.list()}
    again = sample.store(storage)

    assert (
        first == again == sample.manifest() == read_manifest(storage, first.snapshot_id)
    )
    assert stored == {
        scene_key(first.snapshot_id): sample.SCENE_FILE.read_bytes(),
        manifest_key(first.snapshot_id): sample.MANIFEST_FILE.read_bytes(),
    }
    assert {kept.key: storage.get(kept.key) for kept in storage.list()} == stored


def test_scene_the_script_builds_is_the_scene_of_the_sample(
    blender: Path, frame_of: Callable[..., bytes], tmp_path: Path
) -> None:
    folder = tmp_path / "rebuilt"
    folder.mkdir()

    rebuilt = sample.rebuild(blender, folder)

    assert of_the_scene(rebuilt) == of_the_scene(sample.manifest())
    assert rebuilt == Manifest.from_json((folder / MANIFEST_NAME).read_text())
    assert (rebuilt.snapshot_id, rebuilt.source) == (rebuilt.sha256[:12], None)
    built = frame_of(folder / SCENE_NAME, tmp_path / "built.png")
    shipped = frame_of(sample.SCENE_FILE, tmp_path / "shipped.png")
    assert len(built) == len(shipped) == SMALL[0] * SMALL[1] * 3
    error = sum(abs(a - b) for a, b in zip(built, shipped, strict=True))
    assert error / len(shipped) < MAX_MEAN_CHANNEL_ERROR
    assert len(set(shipped)) > 100


def test_sample_renders_on_this_machine_into_a_video_with_blender_alone(
    storage: LocalFolderStorage,
    blender: Path,
    probe_video: Callable[[Path], dict[str, Any]],
    tmp_path: Path,
) -> None:
    scene = sample.store(storage)
    backend = LocalBackend(
        storage, blender=blender, ffmpeg=NO_FFMPEG, video_by_blender=True
    )

    submitted = operations.submit(
        storage, backend, scene.snapshot_id, frames="1-2", resolution="25%"
    )
    wait_for_the_end(storage, submitted["job_id"])

    ended = job_status(storage, submitted["job_id"])
    assert (ended.state, ended.frames_done, ended.last_error) == (
        JobState.DONE,
        2,
        None,
    )
    assert [on.scene_device for on in ended.rendered_on] == ["CPU"]
    video = tmp_path / "render.mp4"
    storage.get_file(video_key(submitted["job_id"]), video)
    assert probe_video(video) == {
        "codec_name": "h264",
        "pix_fmt": "yuv420p",
        "width": SMALL[0],
        "height": SMALL[1],
        "r_frame_rate": "24/1",
        "nb_read_frames": "2",
        "color_space": "bt709",
    }


@pytest.fixture(scope="module")
def built(uv: str, tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = tmp_path_factory.mktemp("built-for-the-sample")
    subprocess.run(
        [uv, "build", "--out-dir", folder, REPOSITORY],
        check=True,
        capture_output=True,
        timeout=BUILD_SECONDS,
    )
    return folder


def test_wheel_and_source_archive_hold_the_sample_and_the_script_that_builds_it(
    built: Path,
) -> None:
    package = sample.FOLDER.parent
    shipped = {
        file.relative_to(package).as_posix(): file.read_bytes()
        for file in (sample.SCENE_FILE, sample.MANIFEST_FILE, sample.BUILDS_THE_SCENE)
    }
    [wheel] = built.glob("*.whl")
    [source_archive] = built.glob("*.tar.gz")

    with zipfile.ZipFile(wheel) as archive:
        in_the_wheel = {name: archive.read(f"berd/{name}") for name in shipped}
    with tarfile.open(source_archive) as archive:
        [folder] = {member.name.split("/")[0] for member in archive.getmembers()}
        in_the_source = {
            name: archive.extractfile(f"{folder}/src/berd/{name}").read()
            for name in shipped
        }

    assert sorted(shipped) == [
        "blender_scripts/build_fold.py",
        "sample/manifest.json",
        "sample/scene.blend",
    ]
    assert in_the_wheel == in_the_source == shipped
