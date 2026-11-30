import hashlib
import io
import shutil
import subprocess
import tarfile
import tempfile
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from fractions import Fraction
from pathlib import Path

import pytest
import zstandard

from berd.core.job import Chunk, JobSpec, frame_key, spec_key
from berd.core.live_blender import LiveBlender
from berd.core.local_storage import LocalFolderStorage
from berd.core.snapshot import (
    SCENE_NAME,
    Finding,
    Manifest,
    PackedFile,
    PreflightError,
    SnapshotError,
    fetch_snapshot,
    files_key,
    frame_rate,
    manifest_key,
    pack_scene,
    preflight,
    read_manifest,
    save_snapshot,
    save_snapshot_of_file,
    scene_key,
)
from berd.worker.render_chunk import RENDER_SCRIPT, render_chunk
from berd.worker.stitch import MAX_FRAME_RATE_DENOMINATOR

JOB_ID = "5c07d2e9a1b4"
BLENDER_TIMEOUT_SECONDS = 120
WINDOW = "bpy.context.window_manager.windows[0]"
OPEN = """
import bpy

bpy.ops.wm.open_mainfile(filepath={path!r}, load_ui=False)
"""
STATE = """
import bpy

result = {
    "file": bpy.data.filepath,
    "unsaved_changes": bpy.data.is_dirty,
    "paths": sorted(
        path for paths in bpy.data.file_path_map().values() for path in paths
    ),
    "frame": bpy.context.scene.frame_current,
    "cube_scale": list(bpy.data.objects["Cube"].scale),
}
"""
EDIT_WITHOUT_SAVING = f"""
import bpy

bpy.data.objects["Cube"].scale.z = 2
with bpy.context.temp_override(window={WINDOW}):
    bpy.ops.ed.undo_push(message="Scale the cube")
"""
SAVE_COPY_BESIDE_THE_SCENE = """
import bpy

bpy.ops.wm.save_as_mainfile(filepath={path!r}, copy=True)
"""
CHANGE_SETTINGS = """
import bpy

scene = bpy.context.scene
scene.frame_start = 3
scene.frame_end = 12
scene.frame_step = 2
scene.render.fps = 24
scene.render.fps_base = 1.001
scene.render.resolution_percentage = 50
"""
USE_IMAGE = """
import bpy

bpy.data.images.load({path!r}).use_fake_user = True
"""
ADD_SIMULATIONS = f"""
import bpy

cube = bpy.data.objects["Cube"]
cube.modifiers.new("Cloth", "CLOTH")
cube.modifiers.new("Soft Body", "SOFT_BODY").show_render = False
cube.modifiers.new("Sparks", "PARTICLE_SYSTEM")
cube.modifiers.new("Fur", "PARTICLE_SYSTEM").particle_system.settings.type = "HAIR"
cube.modifiers.new("Smoke", "FLUID").fluid_type = "DOMAIN"
with bpy.context.temp_override(
    window={WINDOW}, object=cube, active_object=cube, selected_objects=[cube]
):
    bpy.ops.rigidbody.object_add()
"""
BAKE_CLOTH = f"""
import bpy

cache = bpy.data.objects["Cube"].modifiers.new("Cloth", "CLOTH").point_cache
cache.frame_end = 4
cache.use_disk_cache = {{disk_cache}}
with bpy.context.temp_override(window={WINDOW}, point_cache=cache):
    bpy.ops.ptcache.bake(bake=True)
"""
ADD_PYTHON_DRIVER = """
import bpy

driver = bpy.data.objects["Cube"].driver_add("scale", 2).driver
driver.expression = "__import__('math').sin(frame)"
"""
USE_ENGINE_OF_AN_ADDON = """
import bpy


class FarmlessEngine(bpy.types.RenderEngine):
    bl_idname = "FARMLESS"
    bl_label = "Farmless"


bpy.utils.register_class(FarmlessEngine)
bpy.context.scene.render.engine = "FARMLESS"
"""
REMOVE_ENGINE_OF_AN_ADDON = """
import bpy

for engine in bpy.types.RenderEngine.__subclasses__():
    if getattr(engine, "bl_idname", None) == "FARMLESS" and engine.is_registered:
        bpy.utils.unregister_class(engine)
"""
RENDER_A_SCENE_OF_A_LIBRARY = """
import sys

import bpy

library, scene_file = sys.argv[-2:]
bpy.context.scene.name = "Linked"
bpy.context.scene.render.engine = "BLENDER_WORKBENCH"
bpy.ops.wm.save_as_mainfile(filepath=library)
bpy.ops.wm.read_factory_settings()
with bpy.data.libraries.load(library, link=True) as (_, linked):
    linked.scenes = ["Linked"]
bpy.context.window.scene = linked.scenes[0]
bpy.ops.wm.save_as_mainfile(filepath=scene_file)
"""
SAVE_WITH_THE_ENGINE_OF_AN_ADDON = f"""
import sys
{USE_ENGINE_OF_AN_ADDON}
bpy.ops.wm.save_as_mainfile(filepath=sys.argv[-1])
"""
SAVE_WITH_A_SECOND_SCENE_THAT_RENDERS = """
import sys

import bpy

second = bpy.data.scenes.new("Second")
second.frame_end = 7
bpy.context.window.scene = second
bpy.ops.wm.save_as_mainfile(filepath=sys.argv[-1])
"""
SCENE_THAT_RENDERS = "berd-scene "
PRINT_THE_SCENE_THAT_RENDERS = f"""
import bpy

print({SCENE_THAT_RENDERS!r} + bpy.context.scene.name)
"""
DISPLAY_VARIABLES = ("DISPLAY", "WAYLAND_DISPLAY")
ENGINE_BLENDER_NAMES = """
import bpy

result = {"engine": bpy.context.scene.render.engine}
"""


class RecordsWrites(LocalFolderStorage):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.written: list[str] = []

    def put(self, key: str, data: bytes) -> None:
        self.written.append(key)
        super().put(key, data)

    def put_file(self, key: str, source: Path) -> None:
        self.written.append(key)
        super().put_file(key, source)


class TakesNoManifest(LocalFolderStorage):
    def put(self, key: str, data: bytes) -> None:
        raise OSError("The storage is full.")


@pytest.fixture
def project(project_template: Path, tmp_path: Path) -> Path:
    return shutil.copytree(project_template, tmp_path / "launch film")


@pytest.fixture
def scene_file(project: Path) -> Path:
    return project / "shots" / "launch.blend"


@pytest.fixture
def blender_with_project(scratch_blender: LiveBlender, scene_file: Path) -> LiveBlender:
    scratch_blender.run(OPEN.format(path=str(scene_file)))
    return scratch_blender


@pytest.fixture
def storage(tmp_path: Path) -> RecordsWrites:
    return RecordsWrites(tmp_path / "storage")


@pytest.fixture
def no_display(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in DISPLAY_VARIABLES:
        monkeypatch.delenv(name, raising=False)


def in_the_background(blender: Path, *arguments: str | Path) -> str:
    return subprocess.run(
        [blender, "--background", *arguments],
        check=True,
        capture_output=True,
        text=True,
        timeout=BLENDER_TIMEOUT_SECONDS,
    ).stdout


def in_a_new_blender(blender: Path, code: str, *arguments: str | Path) -> str:
    return in_the_background(
        blender,
        "--factory-startup",
        "--python-exit-code",
        "1",
        "--python-expr",
        code,
        "--",
        *arguments,
    )


def but_for_the_copy_of_the_scene(manifest: Manifest) -> Manifest:
    return replace(
        manifest,
        snapshot_id="",
        created_at="",
        size=0,
        sha256="",
        files=tuple(file for file in manifest.files if file.path != SCENE_NAME),
    )


def files_on_disk(folder: Path) -> dict[str, bytes]:
    return {
        path.relative_to(folder).as_posix(): path.read_bytes()
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


def stored(storage: LocalFolderStorage) -> dict[str, bytes]:
    return {found.key: storage.get(found.key) for found in storage.list()}


def test_snapshot_leaves_the_open_scene_and_its_files_as_they_were(
    blender_with_project: LiveBlender,
    storage: RecordsWrites,
    project: Path,
    scene_file: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    temporary = tmp_path / "temporary"
    temporary.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temporary))
    blender_with_project.run(EDIT_WITHOUT_SAVING)
    scene_before = blender_with_project.run(STATE)
    files_before = files_on_disk(project)

    save_snapshot(storage, blender_with_project)

    assert blender_with_project.run(STATE) == scene_before
    assert scene_before["file"] == str(scene_file)
    assert scene_before["unsaved_changes"] is True
    assert scene_before["cube_scale"] == [1, 1, 2]
    assert files_on_disk(project) == files_before
    assert list(temporary.iterdir()) == []


def test_saved_scene_stays_without_unsaved_changes(
    blender_with_project: LiveBlender, storage: RecordsWrites
) -> None:
    before = blender_with_project.run(STATE)

    save_snapshot(storage, blender_with_project)

    assert blender_with_project.run(STATE) == before
    assert before["unsaved_changes"] is False


def test_snapshot_renders_like_the_open_scene_from_an_empty_directory(
    blender_with_project: LiveBlender,
    storage: RecordsWrites,
    project: Path,
    scene_file: Path,
    blender: Path,
    blender_version: str,
    read_pixels: Callable[[Path], bytes],
    tmp_path: Path,
) -> None:
    blender_with_project.run(EDIT_WITHOUT_SAVING)
    reference = scene_file.with_name("reference.blend")
    blender_with_project.run(SAVE_COPY_BESIDE_THE_SCENE.format(path=str(reference)))
    subprocess.run(
        [
            blender,
            "--background",
            "--python-exit-code",
            "1",
            "--python",
            RENDER_SCRIPT,
            "--",
            blender_version,
            reference,
            tmp_path / "reference",
            "1",
            "2",
        ],
        check=True,
        capture_output=True,
        timeout=BLENDER_TIMEOUT_SECONDS,
    )
    reference.unlink()

    manifest = save_snapshot(storage, blender_with_project)
    shutil.rmtree(project)
    spec = JobSpec(
        snapshot_id=manifest.snapshot_id,
        blender_version=manifest.blender_version,
        frame_start=manifest.frame_start,
        frame_end=manifest.frame_end,
        frame_rate=manifest.frame_rate,
    )
    storage.put(spec_key(JOB_ID), spec.to_json().encode())
    assert render_chunk(storage, JOB_ID, Chunk(1, 2), blender=blender) == [1, 2]

    rendered = []
    for frame in (1, 2):
        image = tmp_path / f"snapshot-{frame}.png"
        storage.get_file(frame_key(JOB_ID, frame), image)
        rendered.append(read_pixels(image))
    expected = [
        read_pixels(tmp_path / "reference" / f"{frame}.png") for frame in (1, 2)
    ]
    assert rendered == expected
    assert expected[0] != expected[1]


def test_manifest_describes_the_scene_well_enough_to_build_a_job(
    blender_with_project: LiveBlender,
    storage: RecordsWrites,
    scene_file: Path,
    blender_version: str,
) -> None:
    blender_with_project.run(CHANGE_SETTINGS)

    manifest = save_snapshot(storage, blender_with_project)

    assert manifest.blender_version == blender_version
    assert manifest.source == str(scene_file)
    assert (manifest.scene, manifest.engine) == ("Scene", "CYCLES")
    assert (manifest.frame_start, manifest.frame_end, manifest.frame_step) == (3, 12, 2)
    assert manifest.resolution == (48, 27)
    assert manifest.findings == ()
    age = datetime.now(UTC) - datetime.fromisoformat(manifest.created_at)
    assert timedelta(0) <= age < timedelta(minutes=5)
    spec = JobSpec(
        snapshot_id=manifest.snapshot_id,
        blender_version=manifest.blender_version,
        frame_start=manifest.frame_start,
        frame_end=manifest.frame_end,
        frame_rate=manifest.frame_rate,
    )
    assert Fraction(spec.frame_rate).limit_denominator(
        MAX_FRAME_RATE_DENOMINATOR
    ) == Fraction(24000, 1001)


def test_manifest_lists_every_file_of_the_snapshot_with_its_size_and_hash(
    blender_with_project: LiveBlender, storage: RecordsWrites, tmp_path: Path
) -> None:
    manifest = save_snapshot(storage, blender_with_project)

    folder = tmp_path / "fetched"
    assert (
        fetch_snapshot(storage, manifest.snapshot_id, folder) == folder / "scene.blend"
    )
    fetched = files_on_disk(folder)
    assert [
        PackedFile(path=path, size=len(data), sha256=hashlib.sha256(data).hexdigest())
        for path, data in fetched.items()
    ] == sorted(manifest.files, key=lambda file: file.path)
    assert sorted(Path(path).name for path in fetched) == [
        "metal.png",
        "props.blend",
        "scene.blend",
        "screen_0001.png",
        "screen_0002.png",
        "screen_0003.png",
        "screen_0004.png",
        "wood.png",
    ]
    assert all(path == "scene.blend" or path.startswith("files/") for path in fetched)
    assert manifest.size == sum(map(len, fetched.values()))
    listing = "".join(
        f"{hashlib.sha256(data).hexdigest()}  {path}\n"
        for path, data in fetched.items()
    )
    assert manifest.sha256 == hashlib.sha256(listing.encode()).hexdigest()


def test_manifest_is_stored_last_and_reads_back_as_it_was_returned(
    blender_with_project: LiveBlender, storage: RecordsWrites
) -> None:
    manifest = save_snapshot(storage, blender_with_project)

    assert storage.written == [
        files_key(manifest.snapshot_id),
        scene_key(manifest.snapshot_id),
        manifest_key(manifest.snapshot_id),
    ]
    assert sorted(stored(storage)) == sorted(storage.written)
    assert read_manifest(storage, manifest.snapshot_id) == manifest


def test_second_snapshot_gets_its_own_id_and_leaves_the_first_as_it_was(
    blender_with_project: LiveBlender, storage: RecordsWrites
) -> None:
    first = save_snapshot(storage, blender_with_project)
    first_objects = stored(storage)

    second = save_snapshot(storage, blender_with_project)

    assert second.snapshot_id != first.snapshot_id
    assert first_objects.items() <= stored(storage).items()
    assert len(stored(storage)) == 2 * len(first_objects)


def test_scene_that_was_never_saved_and_uses_no_files_is_one_scene_file(
    live_blender: LiveBlender,
    storage: RecordsWrites,
    startup_scene_size: tuple[int, int],
    tmp_path: Path,
) -> None:
    manifest = save_snapshot(storage, live_blender)

    assert manifest.source is None
    assert (manifest.frame_start, manifest.frame_end, manifest.frame_rate) == (
        1,
        250,
        24,
    )
    assert type(manifest.frame_rate) is int
    assert manifest.resolution == startup_scene_size
    assert manifest.findings == ()
    assert [file.path for file in manifest.files] == ["scene.blend"]
    assert storage.written == [
        scene_key(manifest.snapshot_id),
        manifest_key(manifest.snapshot_id),
    ]
    folder = tmp_path / "fetched"
    fetch_snapshot(storage, manifest.snapshot_id, folder)
    assert list(files_on_disk(folder)) == ["scene.blend"]


def test_missing_files_stop_the_snapshot_unless_it_is_forced(
    scratch_blender: LiveBlender,
    storage: RecordsWrites,
    project: Path,
    scene_file: Path,
) -> None:
    missing = [project / "library" / "props.blend", project / "textures" / "wood.png"]
    for path in missing:
        path.unlink()
    scratch_blender.run(OPEN.format(path=str(scene_file)))
    finding = Finding(
        severity="error",
        check="missing_file",
        message=f"Files the scene uses are missing: {missing[0]}, {missing[1]}.",
    )

    with pytest.raises(PreflightError, match=r"wood\.png") as refused:
        save_snapshot(storage, scratch_blender)

    assert refused.value.findings == (finding,)
    assert stored(storage) == {}

    manifest = save_snapshot(storage, scratch_blender, force=True)

    assert manifest.findings == (finding,)
    assert not {"props.blend", "metal.png", "wood.png"} & {
        Path(file.path).name for file in manifest.files
    }
    assert read_manifest(storage, manifest.snapshot_id) == manifest


def test_files_of_a_sequence_that_the_frames_use_and_are_missing_stop_the_snapshot(
    scratch_blender: LiveBlender,
    storage: RecordsWrites,
    project: Path,
    scene_file: Path,
) -> None:
    plates = project / "plates"
    for frame in (2, 3):
        (plates / f"screen_{frame:04d}.png").unlink()
    scratch_blender.run(OPEN.format(path=str(scene_file)))
    finding = Finding(
        severity="error",
        check="missing_file",
        message=(
            f"Files of the image sequence {plates / 'screen_0001.png'} that the "
            f"frames of the scene use are missing: {plates / 'screen_0002.png'}, "
            f"{plates / 'screen_0003.png'}."
        ),
    )

    with pytest.raises(PreflightError, match=r"screen_0003\.png") as refused:
        save_snapshot(storage, scratch_blender)

    assert refused.value.findings == (finding,)
    assert stored(storage) == {}

    manifest = save_snapshot(storage, scratch_blender, force=True)

    assert manifest.findings == (finding,)
    assert sorted(
        Path(file.path).name for file in manifest.files if "plates" in file.path
    ) == ["screen_0001.png", "screen_0004.png"]


def test_hole_in_a_sequence_at_a_frame_the_scene_does_not_render_is_no_finding(
    scratch_blender: LiveBlender,
    storage: RecordsWrites,
    project: Path,
    scene_file: Path,
) -> None:
    (project / "plates" / "screen_0004.png").unlink()
    scratch_blender.run(OPEN.format(path=str(scene_file)))
    scratch_blender.run("import bpy\n\nbpy.context.scene.frame_end = 3\n")

    manifest = save_snapshot(storage, scratch_blender)

    assert manifest.findings == ()
    assert (manifest.frame_start, manifest.frame_end) == (1, 3)


def test_first_file_of_a_sequence_that_is_missing_is_named_once(
    scratch_blender: LiveBlender,
    storage: RecordsWrites,
    project: Path,
    scene_file: Path,
) -> None:
    first = project / "plates" / "screen_0001.png"
    first.unlink()
    scratch_blender.run(OPEN.format(path=str(scene_file)))

    with pytest.raises(PreflightError) as refused:
        save_snapshot(storage, scratch_blender)

    assert refused.value.findings == (
        Finding(
            severity="error",
            check="missing_file",
            message=f"Files the scene uses are missing: {first}.",
        ),
    )


def test_each_sequence_with_missing_files_gets_one_finding_that_names_ten_of_them() -> (
    None
):
    plate = [f"/film/plates/plate_{frame:04d}.exr" for frame in range(1, 2001)]
    report = {
        "engine": "CYCLES",
        "missing": [],
        "sequences": [
            {"sequence": plate[0], "missing": plate[1:]},
            {"sequence": "/film/sky/sky_01.exr", "missing": ["/film/sky/sky_02.exr"]},
        ],
        "simulations": [],
        "scripts": None,
        "files": [],
    }

    findings = preflight(report, None)

    assert findings == [
        Finding(
            severity="error",
            check="missing_file",
            message=(
                f"Files of the image sequence {plate[0]} that the frames of the "
                f"scene use are missing: {', '.join(plate[1:11])} and 1989 more."
            ),
        ),
        Finding(
            severity="error",
            check="missing_file",
            message=(
                "Files of the image sequence /film/sky/sky_01.exr that the frames "
                "of the scene use are missing: /film/sky/sky_02.exr."
            ),
        ),
    ]


def test_files_from_outside_a_named_project_folder_are_flagged_and_included(
    blender_with_project: LiveBlender,
    storage: RecordsWrites,
    project: Path,
    tmp_path: Path,
) -> None:
    download = tmp_path / "downloads" / "sky.png"
    download.parent.mkdir()
    shutil.copyfile(project / "textures" / "wood.png", download)
    blender_with_project.run(USE_IMAGE.format(path=str(download)))

    manifest = save_snapshot(storage, blender_with_project, project=project)

    assert manifest.findings == (
        Finding(
            severity="warning",
            check="outside_project",
            message=(
                "The snapshot holds files from outside the project folder "
                f"{project}: {download}."
            ),
        ),
    )
    assert "sky.png" in {Path(file.path).name for file in manifest.files}


def test_simulations_without_a_bake_stop_the_snapshot(
    blender_with_project: LiveBlender, storage: RecordsWrites
) -> None:
    blender_with_project.run(ADD_SIMULATIONS)

    with pytest.raises(PreflightError) as refused:
        save_snapshot(storage, blender_with_project)

    assert refused.value.findings == (
        Finding(
            severity="error",
            check="simulation",
            message=(
                "Simulations need a bake that is stored in the scene file: "
                "Cube: Cloth is not baked, Cube: Sparks is not baked, "
                "Rigid body world is not baked, Cube: Smoke is not baked."
            ),
        ),
    )
    assert stored(storage) == {}


def test_simulation_baked_into_the_scene_file_passes(
    blender_with_project: LiveBlender, storage: RecordsWrites
) -> None:
    blender_with_project.run(BAKE_CLOTH.format(disk_cache=False))

    assert save_snapshot(storage, blender_with_project).findings == ()


def test_simulation_baked_to_a_disk_cache_stops_the_snapshot(
    blender_with_project: LiveBlender, storage: RecordsWrites
) -> None:
    blender_with_project.run(BAKE_CLOTH.format(disk_cache=True))

    with pytest.raises(PreflightError, match="Cube: Cloth is baked to a disk cache"):
        save_snapshot(storage, blender_with_project)

    assert stored(storage) == {}


def test_snapshot_whose_manifest_cannot_be_stored_leaves_nothing_of_it_in_storage(
    blender_with_project: LiveBlender, tmp_path: Path
) -> None:
    storage = TakesNoManifest(tmp_path / "storage")

    with pytest.raises(OSError, match="The storage is full"):
        save_snapshot(storage, blender_with_project)

    assert stored(storage) == {}


def test_python_in_the_scene_is_flagged_because_workers_do_not_run_it(
    blender_with_project: LiveBlender, storage: RecordsWrites
) -> None:
    blender_with_project.run(ADD_PYTHON_DRIVER)

    manifest = save_snapshot(storage, blender_with_project)

    assert manifest.findings == (
        Finding(
            severity="warning",
            check="scripts",
            message=(
                "The scene runs Python, which render workers do not run: "
                "Driver '__import__('math').sin(frame)'."
            ),
        ),
    )


def test_render_engine_of_an_addon_stops_the_snapshot(
    blender_with_project: LiveBlender, storage: RecordsWrites
) -> None:
    blender_with_project.run(USE_ENGINE_OF_AN_ADDON)
    try:
        with pytest.raises(PreflightError) as refused:
            save_snapshot(storage, blender_with_project)
    finally:
        blender_with_project.run(REMOVE_ENGINE_OF_AN_ADDON)

    assert refused.value.findings == (
        Finding(
            severity="error",
            check="engine",
            message=(
                "The render engine FARMLESS comes from an add-on, "
                "which render workers do not have."
            ),
        ),
    )
    assert stored(storage) == {}


def test_engine_of_an_addon_that_blender_does_not_have_stops_the_snapshot_too(
    blender_with_project: LiveBlender, storage: RecordsWrites
) -> None:
    blender_with_project.run(USE_ENGINE_OF_AN_ADDON)
    blender_with_project.run(REMOVE_ENGINE_OF_AN_ADDON)
    finding = Finding(
        severity="error",
        check="engine",
        message=(
            "The render engine FARMLESS comes from an add-on, "
            "which render workers do not have."
        ),
    )

    with pytest.raises(PreflightError) as refused:
        save_snapshot(storage, blender_with_project)

    assert blender_with_project.run(ENGINE_BLENDER_NAMES) == {"engine": "BLENDER_EEVEE"}
    assert refused.value.findings == (finding,)
    assert stored(storage) == {}

    manifest = save_snapshot(storage, blender_with_project, force=True)

    assert (manifest.engine, manifest.findings) == ("FARMLESS", (finding,))


def test_engine_of_a_scene_that_renders_from_a_library_is_the_one_blender_names(
    blender: Path, tmp_path: Path
) -> None:
    scene_file = tmp_path / "shot.blend"
    subprocess.run(
        [
            blender,
            "--background",
            "--factory-startup",
            "--python-exit-code",
            "1",
            "--python-expr",
            RENDER_A_SCENE_OF_A_LIBRARY,
            "--",
            tmp_path / "library.blend",
            scene_file,
        ],
        check=True,
        capture_output=True,
        timeout=BLENDER_TIMEOUT_SECONDS,
    )

    report = pack_scene(str(blender), scene_file, tmp_path / "report")

    assert report["engine"] == "BLENDER_WORKBENCH"


def test_scene_that_cannot_be_packed_fails_with_what_blender_said(
    tmp_path: Path,
) -> None:
    with pytest.raises(SnapshotError, match="status 1 while packing the scene"):
        pack_scene(shutil.which("false"), tmp_path / "scene.blend", tmp_path / "report")


def archive_of(name: str) -> bytes:
    plain = io.BytesIO()
    with tarfile.open(fileobj=plain, mode="w") as tar:
        member = tarfile.TarInfo(name)
        member.size = 4
        tar.addfile(member, io.BytesIO(b"data"))
    return zstandard.ZstdCompressor().compress(plain.getvalue())


@pytest.mark.parametrize(
    "archive",
    [b"not an archive", archive_of("../outside.png")],
    ids=["damaged", "path-above-the-snapshot"],
)
def test_archive_that_is_damaged_or_reaches_outside_the_snapshot_is_refused(
    storage: RecordsWrites, tmp_path: Path, archive: bytes
) -> None:
    storage.put(scene_key("launch"), b"scene")
    storage.put(files_key("launch"), archive)
    work = tmp_path / "work"
    work.mkdir()

    with pytest.raises(SnapshotError, match="launch cannot be unpacked"):
        fetch_snapshot(storage, "launch", work / "snapshot")

    assert list(work.rglob("*.png")) == []


def test_archive_unpacks_beside_the_scene(
    storage: RecordsWrites, tmp_path: Path
) -> None:
    storage.put(scene_key("launch"), b"scene")
    storage.put(files_key("launch"), archive_of("files/textures/wood.png"))

    fetch_snapshot(storage, "launch", tmp_path / "snapshot")

    assert files_on_disk(tmp_path / "snapshot") == {
        "files/textures/wood.png": b"data",
        "scene.blend": b"scene",
    }


@pytest.mark.parametrize(
    ("fps", "fps_base", "rate"),
    [
        (24, 1.0, 24),
        (30, 1.0, 30),
        (24, 1.0010000467300415, 24 / 1.001),
        (60, 1.0010000467300415, 60 / 1.001),
        (25, 2.0, 12.5),
    ],
)
def test_frame_rate_undoes_the_rounding_of_the_base_blender_stores(
    fps: int, fps_base: float, rate: float
) -> None:
    assert frame_rate(fps, fps_base) == rate
    assert type(frame_rate(fps, fps_base)) is type(rate)


def test_manifest_survives_json() -> None:
    manifest = Manifest(
        snapshot_id="3f9a1c0b77e2",
        created_at="2026-11-25T23:10:00+00:00",
        blender_version="5.2.5",
        source=None,
        scene="Scene",
        engine="CYCLES",
        frame_start=1,
        frame_end=250,
        frame_step=1,
        frame_rate=24 / 1.001,
        resolution=(1920, 1080),
        size=12,
        sha256="ab" * 32,
        files=(PackedFile(path="scene.blend", size=12, sha256="cd" * 32),),
        findings=(Finding(severity="warning", check="scripts", message="Python."),),
    )

    assert Manifest.from_json(manifest.to_json()) == manifest


@pytest.mark.parametrize(
    "text", ["not json", "[]", "{}", '{"snapshot_id": "3f9a1c0b77e2"}']
)
def test_text_that_is_not_a_manifest_is_refused(text: str) -> None:
    with pytest.raises(SnapshotError, match=r"manifest\.json is not"):
        Manifest.from_json(text)


@pytest.mark.usefixtures("no_display")
def test_snapshot_of_a_scene_file_is_the_snapshot_of_that_scene_when_it_is_open(
    blender_with_project: LiveBlender,
    blender: Path,
    storage: RecordsWrites,
    scene_file: Path,
    blender_version: str,
) -> None:
    of_the_open_scene = save_snapshot(storage, blender_with_project)
    written_for_the_open_scene = len(storage.written)

    of_the_file = save_snapshot_of_file(storage, scene_file, blender)

    assert but_for_the_copy_of_the_scene(of_the_file) == (
        but_for_the_copy_of_the_scene(of_the_open_scene)
    )
    assert (of_the_file.source, of_the_file.blender_version, of_the_file.engine) == (
        str(scene_file),
        blender_version,
        "CYCLES",
    )
    assert len(of_the_file.files) == len(of_the_open_scene.files) == 8
    assert of_the_file.findings == ()
    assert storage.written[written_for_the_open_scene:] == [
        files_key(of_the_file.snapshot_id),
        scene_key(of_the_file.snapshot_id),
        manifest_key(of_the_file.snapshot_id),
    ]
    assert read_manifest(storage, of_the_file.snapshot_id) == of_the_file


@pytest.mark.usefixtures("no_display")
def test_snapshot_of_a_scene_file_renders_like_the_file_from_an_empty_directory(
    storage: RecordsWrites,
    project: Path,
    scene_file: Path,
    blender: Path,
    blender_version: str,
    read_pixels: Callable[[Path], bytes],
    tmp_path: Path,
) -> None:
    in_the_background(
        blender,
        "--python-exit-code",
        "1",
        "--python",
        RENDER_SCRIPT,
        "--",
        blender_version,
        scene_file,
        tmp_path / "reference",
        "1",
        "2",
    )

    manifest = save_snapshot_of_file(storage, scene_file, blender)
    shutil.rmtree(project)
    spec = JobSpec(
        snapshot_id=manifest.snapshot_id,
        blender_version=manifest.blender_version,
        frame_start=manifest.frame_start,
        frame_end=manifest.frame_end,
        frame_rate=manifest.frame_rate,
    )
    storage.put(spec_key(JOB_ID), spec.to_json().encode())
    assert render_chunk(storage, JOB_ID, Chunk(1, 2), blender=blender) == [1, 2]

    rendered = []
    for frame in (1, 2):
        image = tmp_path / f"snapshot-{frame}.png"
        storage.get_file(frame_key(JOB_ID, frame), image)
        rendered.append(read_pixels(image))
    expected = [
        read_pixels(tmp_path / "reference" / f"{frame}.png") for frame in (1, 2)
    ]
    assert rendered == expected
    assert expected[0] != expected[1]


def test_snapshot_of_a_scene_file_leaves_the_file_and_the_files_beside_it_as_they_were(
    storage: RecordsWrites,
    project: Path,
    scene_file: Path,
    blender: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    temporary = tmp_path / "temporary"
    temporary.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temporary))
    files_before = files_on_disk(project)

    save_snapshot_of_file(storage, scene_file, blender)

    assert files_on_disk(project) == files_before
    assert list(temporary.iterdir()) == []


def test_snapshot_of_a_scene_file_is_of_the_scene_that_renders_in_it(
    storage: RecordsWrites, blender: Path, tmp_path: Path
) -> None:
    scene_file = tmp_path / "two-scenes.blend"
    in_a_new_blender(blender, SAVE_WITH_A_SECOND_SCENE_THAT_RENDERS, scene_file)

    manifest = save_snapshot_of_file(storage, scene_file, blender)

    assert (manifest.scene, manifest.frame_start, manifest.frame_end) == (
        "Second",
        1,
        7,
    )
    fetched = fetch_snapshot(storage, manifest.snapshot_id, tmp_path / "fetched")
    said = in_the_background(
        blender,
        "--factory-startup",
        fetched,
        "--python-expr",
        PRINT_THE_SCENE_THAT_RENDERS,
    )
    assert f"{SCENE_THAT_RENDERS}Second" in said.splitlines()


def test_missing_files_stop_the_snapshot_of_a_scene_file_unless_it_is_forced(
    storage: RecordsWrites, project: Path, scene_file: Path, blender: Path
) -> None:
    missing = project / "textures" / "wood.png"
    missing.unlink()
    finding = Finding(
        severity="error",
        check="missing_file",
        message=f"Files the scene uses are missing: {missing}.",
    )

    with pytest.raises(PreflightError, match=r"wood\.png") as refused:
        save_snapshot_of_file(storage, scene_file, blender)

    assert refused.value.findings == (finding,)
    assert stored(storage) == {}

    manifest = save_snapshot_of_file(storage, scene_file, blender, force=True)

    assert manifest.findings == (finding,)
    assert read_manifest(storage, manifest.snapshot_id) == manifest


def test_files_from_outside_a_named_project_folder_are_flagged_for_a_scene_file(
    storage: RecordsWrites, project: Path, scene_file: Path, blender: Path
) -> None:
    manifest = save_snapshot_of_file(
        storage, scene_file, blender, project=scene_file.parent
    )

    (finding,) = manifest.findings
    assert (finding.severity, finding.check) == ("warning", "outside_project")
    assert str(project / "textures" / "wood.png") in finding.message
    assert (
        save_snapshot_of_file(storage, scene_file, blender, project=project).findings
        == ()
    )


def test_engine_of_an_addon_stops_the_snapshot_of_a_scene_file(
    storage: RecordsWrites, blender: Path, tmp_path: Path
) -> None:
    scene_file = tmp_path / "farmless.blend"
    in_a_new_blender(blender, SAVE_WITH_THE_ENGINE_OF_AN_ADDON, scene_file)

    with pytest.raises(PreflightError) as refused:
        save_snapshot_of_file(storage, scene_file, blender)

    assert refused.value.findings == (
        Finding(
            severity="error",
            check="engine",
            message=(
                "The render engine FARMLESS comes from an add-on, "
                "which render workers do not have."
            ),
        ),
    )
    assert stored(storage) == {}


def test_scene_file_named_from_the_folder_it_is_in_is_told_by_its_whole_path(
    storage: RecordsWrites,
    scene_file: Path,
    blender: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(scene_file.parent)

    manifest = save_snapshot_of_file(storage, Path(scene_file.name), blender)
    with pytest.raises(SnapshotError) as refused:
        save_snapshot_of_file(storage, Path("no.blend"), blender)

    assert manifest.source == str(scene_file)
    assert len(manifest.files) == 8
    assert str(refused.value).startswith(
        f"{scene_file.with_name('no.blend')} is not a file on this machine"
    )


def test_path_that_is_no_file_is_refused_before_blender_starts(
    storage: RecordsWrites, tmp_path: Path
) -> None:
    for path in (tmp_path / "launch.blend", tmp_path):
        with pytest.raises(SnapshotError) as refused:
            save_snapshot_of_file(storage, path, shutil.which("false"))

        assert str(refused.value) == (
            f"{path} is not a file on this machine, so there is no scene to save "
            "a snapshot of."
        )
    assert stored(storage) == {}


def test_file_that_blender_does_not_open_is_refused_with_what_blender_said(
    storage: RecordsWrites, blender: Path, tmp_path: Path
) -> None:
    notes = tmp_path / "notes.blend"
    notes.write_text("Not a scene.")

    with pytest.raises(SnapshotError) as refused:
        save_snapshot_of_file(storage, notes, blender)

    assert str(refused.value) == (
        f"Blender did not open {notes}. It said: "
        f'File format is not supported in file "{notes}"'
    )
    assert stored(storage) == {}


def test_blender_that_fails_on_a_scene_file_fails_the_snapshot_with_what_it_said(
    storage: RecordsWrites, scene_file: Path
) -> None:
    with pytest.raises(SnapshotError, match=f"status 1 while opening {scene_file}"):
        save_snapshot_of_file(storage, scene_file, shutil.which("false"))

    assert stored(storage) == {}
