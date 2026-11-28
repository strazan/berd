import subprocess
from pathlib import Path

REPORT_VERSION = (
    "import bpy; print('blender_version=' + '.'.join(map(str, bpy.app.version)))"
)


def test_pinned_blender_starts_headless(blender: Path, blender_version: str) -> None:
    completed = subprocess.run(
        [
            blender,
            "--background",
            "--factory-startup",
            "--python-exit-code",
            "1",
            "--python-expr",
            REPORT_VERSION,
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert completed.returncode == 0, completed.stderr
    assert f"blender_version={blender_version}" in completed.stdout.splitlines()


REPORT_THREADS = (
    "import bpy; render = bpy.context.scene.render; "
    "print(f'threads={render.threads_mode} {render.threads} '"
    " f'{render.resolution_x}x{render.resolution_y}')"
)


def threads_of(blender: Path, scene: Path) -> str:
    completed = subprocess.run(
        [blender, "--background", scene, "--python-expr", REPORT_THREADS],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert completed.returncode == 0, completed.stderr
    (told,) = [
        line for line in completed.stdout.splitlines() if line.startswith("threads=")
    ]
    return told


def test_slow_scene_renders_large_frames_on_one_thread_and_the_test_scene_on_all(
    blender: Path, slow_scene_file: Path, scene_file: Path, slow_scene_frames: int
) -> None:
    assert threads_of(blender, slow_scene_file) == "threads=FIXED 1 1920x1080"
    assert threads_of(blender, scene_file).startswith("threads=AUTO ")
    assert threads_of(blender, scene_file).endswith(" 96x54")
    assert slow_scene_frames == 40
