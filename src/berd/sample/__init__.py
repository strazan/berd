import subprocess
import tempfile
from dataclasses import replace
from pathlib import Path

from berd import blender_scripts
from berd.core.snapshot import (
    MANIFEST_NAME,
    SCENE_NAME,
    Manifest,
    SnapshotError,
    TakesFiles,
    manifest_key,
    save_snapshot_of_file,
    scene_key,
)
from berd.core.storage_setting import storage_named

FOLDER = Path(__file__).parent
SCENE_FILE = FOLDER / SCENE_NAME
MANIFEST_FILE = FOLDER / MANIFEST_NAME
BUILDS_THE_SCENE = Path(blender_scripts.__file__).with_name("build_fold.py")
NAME = "Fold"
ID_LENGTH = 12
LOG_TAIL_LINES = 20


def manifest() -> Manifest:
    return Manifest.from_json(MANIFEST_FILE.read_text())


def store(storage: TakesFiles) -> Manifest:
    """Puts the snapshot of the sample into a storage, and gives its manifest.

    The snapshot has one id wherever it is stored, so storing it again
    replaces it with the same files.
    """
    sample = manifest()
    storage.put_file(scene_key(sample.snapshot_id), SCENE_FILE)
    storage.put(manifest_key(sample.snapshot_id), MANIFEST_FILE.read_bytes())
    return sample


def build_scene(blender: Path | str, scene_file: Path) -> None:
    built = subprocess.run(
        [
            str(blender),
            "--background",
            "--factory-startup",
            "--python-exit-code",
            "1",
            "--python",
            str(BUILDS_THE_SCENE),
            "--",
            str(scene_file),
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
    )
    if built.returncode != 0 or not scene_file.is_file():
        log = built.stdout.strip().splitlines()[-LOG_TAIL_LINES:]
        raise SnapshotError(
            f"Blender exited with status {built.returncode} while building the "
            "sample scene:\n" + "\n".join(log)
        )


def rebuild(blender: Path | str, folder: Path = FOLDER) -> Manifest:
    """Builds the scene of the sample anew and writes its snapshot into a folder.

    The snapshot is the one `berd snapshot --scene` saves of the built scene,
    named by the first digits of its hash and with no path of this machine.
    """
    with tempfile.TemporaryDirectory(prefix="berd-sample-") as directory:
        built = Path(directory) / "fold.blend"
        build_scene(blender, built)
        storage = storage_named(Path(directory) / "storage")
        saved = save_snapshot_of_file(storage, built, blender)
        kept = replace(saved, snapshot_id=saved.sha256[:ID_LENGTH], source=None)
        storage.get_file(scene_key(saved.snapshot_id), folder / SCENE_NAME)
    (folder / MANIFEST_NAME).write_text(kept.to_json())
    return kept
