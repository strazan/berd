import json
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any

from blendercloud.core.live_blender import (
    BlenderError,
    BlenderUnreachableError,
    LiveBlender,
)
from blendercloud.core.local_storage import LocalFolderStorage
from blendercloud.core.snapshot import PreflightError, SnapshotError, save_snapshot

BLENDER_FAILED = "blender"
BLENDER_UNREACHABLE = "unreachable"
OTHER_VOLUME = "other volume"
NOT_READY = "not ready"
SNAPSHOT_FAILED = "snapshot"


def asking_blender(work: Callable[[str], dict[str, Any]]) -> Callable[[str], Any]:
    def answer(request: str) -> dict[str, Any]:
        try:
            return {"status": "ok", **work(request)}
        except BlenderError as error:
            return {
                "status": BLENDER_FAILED,
                "message": str(error),
                "notes": getattr(error, "__notes__", []),
            }
        except (BlenderUnreachableError, ValueError) as error:
            return {"status": BLENDER_UNREACHABLE, "message": str(error)}

    return answer


@asking_blender
def run_in_blender(code: str) -> dict[str, Any]:
    return {"result": LiveBlender.from_environment().run(code)}


@asking_blender
def save_snapshot_here(request: str) -> dict[str, Any]:
    asked = json.loads(request)
    mounted = json.loads(Path(asked["session_file"]).read_text())["volume"]
    if mounted != asked["volume"]:
        return {"status": OTHER_VOLUME, "volume": mounted}
    project = asked["project"]
    try:
        manifest = save_snapshot(
            LocalFolderStorage(Path(asked["folder"])),
            LiveBlender.from_environment(),
            project=Path(project).expanduser() if project else None,
            force=asked["force"],
        )
    except PreflightError as error:
        findings = [asdict(finding) for finding in error.findings]
        return {"status": NOT_READY, "findings": findings}
    except SnapshotError as error:
        return {"status": SNAPSHOT_FAILED, "message": str(error)}
    subprocess.run(["sync", asked["folder"]], check=True)
    return {"manifest": manifest.to_json()}


COMMANDS = {"run": run_in_blender, "snapshot": save_snapshot_here}


def main(arguments: Sequence[str] | None = None) -> int:
    (command,) = sys.argv[1:] if arguments is None else arguments
    answer = COMMANDS[command](sys.stdin.read())
    sys.stdout.write(json.dumps(answer) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
