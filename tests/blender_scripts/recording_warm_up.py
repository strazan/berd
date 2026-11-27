import json
import os
import runpy
import sys
from pathlib import Path

import bpy

WARM_UP_SCRIPT = (
    Path(__file__).resolve().parents[2]
    / "src"
    / "blendercloud"
    / "blender_scripts"
    / "warm_gpu.py"
)


def record_the_start() -> None:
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


# The first Blender gets warm_device from this file and is told that this file is
# where it came from, so the second Blender it starts runs this file, which records
# the start instead of rendering.
if __name__ == "__main__":
    record_the_start()
else:
    warm_device = runpy.run_path(str(WARM_UP_SCRIPT))["warm_device"]
    warm_device.__globals__["__file__"] = __file__
