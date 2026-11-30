import ast
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path

import berd
from berd.core.job import Chunk, JobSpec, frame_key, frames_prefix, spec_key
from berd.core.local_storage import LocalFolderStorage
from berd.core.snapshot import pack_scene, save_snapshot_of_file, scene_key
from berd.worker.render_chunk import render_chunk

PACKAGE = Path(berd.__file__).parent
OPENS_A_SCENE_FILE = ".open_mainfile"
PLACES_THAT_OPEN_ONE = {
    "blender_scripts/copy_scene_file.py",
    "blender_scripts/open_scene.py",
    "blender_scripts/pack_scene.py",
    "blender_scripts/render_frames.py",
}
OTHER_WAYS_TO_A_FILE = (
    ".wm.revert_mainfile",
    ".wm.recover_last_session",
    ".wm.recover_auto_save",
    ".wm.read_homefile",
    ".wm.append",
    ".wm.link",
    ".libraries.load",
)
TELL_BLENDER_TO_RUN_SCRIPTS = {"--enable-autoexec", "-y"}
EVERY_WAY_OF_THE_SCENE = {
    "a text that registers",
    "a driver",
    "a style module of Freestyle",
}
RENDER_A_FRAME = "import bpy\nbpy.ops.render.render()\n"
BLENDER_SECONDS = 120
JOB_ID = "3f9a1c0b77e2"
SNAPSHOT_ID = "scripts-20261130"


def in_the_package() -> Iterator[tuple[str, ast.AST]]:
    for path in sorted(PACKAGE.rglob("*.py")):
        place = path.relative_to(PACKAGE).as_posix()
        for node in ast.walk(ast.parse(path.read_text())):
            yield place, node


def calls_ending_with(*names: str) -> list[tuple[str, ast.Call]]:
    return [
        (place, node)
        for place, node in in_the_package()
        if isinstance(node, ast.Call) and ast.unparse(node.func).endswith(names)
    ]


def test_every_call_that_opens_a_scene_file_says_that_its_scripts_stay_off() -> None:
    opens = calls_ending_with(OPENS_A_SCENE_FILE)
    said = [
        (
            place,
            [
                ast.unparse(given.value)
                for given in call.keywords
                if given.arg == "use_scripts"
            ],
        )
        for place, call in opens
    ]

    assert {place for place, _ in opens} >= PLACES_THAT_OPEN_ONE
    assert [place for place, use_scripts in said if use_scripts != ["False"]] == []


def test_nothing_in_the_package_reads_a_scene_file_another_way() -> None:
    another_way = calls_ending_with(*OTHER_WAYS_TO_A_FILE)

    assert [(place, ast.unparse(call.func)) for place, call in another_way] == []


def test_no_command_line_of_the_package_tells_blender_to_run_the_scripts_of_a_file() -> (
    None
):
    told = [
        (place, node.value)
        for place, node in in_the_package()
        if isinstance(node, ast.Constant) and node.value in TELL_BLENDER_TO_RUN_SCRIPTS
    ]

    assert told == []


def test_scripts_of_the_scene_run_in_a_blender_that_is_left_to_run_them(
    blender_told_to_run_scripts: Path,
    scene_with_scripts: Path,
    scripts_that_ran: Callable[[], set[str]],
) -> None:
    subprocess.run(
        [
            blender_told_to_run_scripts,
            "--background",
            scene_with_scripts,
            "--python-exit-code",
            "1",
            "--python-expr",
            RENDER_A_FRAME,
        ],
        check=True,
        capture_output=True,
        timeout=BLENDER_SECONDS,
    )

    assert scripts_that_ran() == EVERY_WAY_OF_THE_SCENE


def test_render_worker_runs_no_script_of_the_scene_though_its_blender_would(
    blender_told_to_run_scripts: Path,
    scene_with_scripts: Path,
    scripts_that_ran: Callable[[], set[str]],
    blender_version: str,
    tmp_path: Path,
) -> None:
    storage = LocalFolderStorage(tmp_path / "storage")
    storage.put_file(scene_key(SNAPSHOT_ID), scene_with_scripts)
    spec = JobSpec(
        snapshot_id=SNAPSHOT_ID,
        blender_version=blender_version,
        frame_start=1,
        frame_end=1,
        frame_rate=24,
    )
    storage.put(spec_key(JOB_ID), spec.to_json().encode())

    rendered = render_chunk(
        storage, JOB_ID, Chunk(1, 1), blender=blender_told_to_run_scripts
    )

    stored = [frame.key for frame in storage.list(frames_prefix(JOB_ID))]
    assert (rendered, stored) == ([1], [frame_key(JOB_ID, 1)])
    assert scripts_that_ran() == set()


def test_packing_runs_no_script_of_the_scene_though_its_blender_would(
    blender_told_to_run_scripts: Path,
    scene_with_scripts: Path,
    scripts_that_ran: Callable[[], set[str]],
    tmp_path: Path,
) -> None:
    report = pack_scene(
        str(blender_told_to_run_scripts), scene_with_scripts, tmp_path / "report.json"
    )

    assert report["scripts"]
    assert scripts_that_ran() == set()


def test_snapshot_of_a_scene_file_runs_no_script_of_the_scene_though_its_blender_would(
    blender_told_to_run_scripts: Path,
    scene_with_scripts: Path,
    scripts_that_ran: Callable[[], set[str]],
    tmp_path: Path,
) -> None:
    storage = LocalFolderStorage(tmp_path / "storage")

    manifest = save_snapshot_of_file(
        storage, scene_with_scripts, blender_told_to_run_scripts
    )

    assert scripts_that_ran() == set()
    (found,) = manifest.findings
    assert (found.severity, found.check) == ("warning", "scripts")
    assert [stored.key for stored in storage.list()] == [
        f"snapshots/{manifest.snapshot_id}/manifest.json",
        scene_key(manifest.snapshot_id),
    ]
