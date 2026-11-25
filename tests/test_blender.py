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
