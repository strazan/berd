import json
import os
import sys
from pathlib import Path

import bpy


def main() -> None:
    state_file = Path(sys.argv[sys.argv.index("--") + 1])
    start = {
        "arguments": sys.argv[1:],
        "blender": bpy.app.binary_path,
        "background": bpy.app.background,
        "factory_startup": bpy.app.factory_startup,
        "session": os.getsid(0),
        "cache": os.environ.get("XDG_CACHE_HOME"),
        "state": json.loads(state_file.read_text()),
    }
    partial = state_file.with_suffix(".part")
    partial.write_text(json.dumps(start))
    partial.replace(state_file.with_suffix(".start"))


if __name__ == "__main__":
    main()
