import json
import sys
from collections.abc import Sequence
from typing import Any

from blendercloud.core.live_blender import (
    BlenderError,
    BlenderUnreachableError,
    LiveBlender,
)

BLENDER_FAILED = "blender"
BLENDER_UNREACHABLE = "unreachable"


def run_in_blender(code: str) -> dict[str, Any]:
    try:
        result = LiveBlender.from_environment().run(code)
    except BlenderError as error:
        return {
            "status": BLENDER_FAILED,
            "message": str(error),
            "notes": getattr(error, "__notes__", []),
        }
    except (BlenderUnreachableError, ValueError) as error:
        return {"status": BLENDER_UNREACHABLE, "message": str(error)}
    return {"status": "ok", "result": result}


COMMANDS = {"run": run_in_blender}


def main(arguments: Sequence[str] | None = None) -> int:
    (command,) = sys.argv[1:] if arguments is None else arguments
    answer = COMMANDS[command](sys.stdin.read())
    sys.stdout.write(json.dumps(answer) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
