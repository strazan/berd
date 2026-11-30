import json
import runpy
import sys
from pathlib import Path

import bpy

save_copy = runpy.run_path(str(Path(__file__).with_name("save_copy.py")))["save_copy"]


def main() -> None:
    scene_file, copy, answer = sys.argv[sys.argv.index("--") + 1 :]
    try:
        bpy.ops.wm.open_mainfile(filepath=scene_file, use_scripts=False)
    except RuntimeError as error:
        told = {"refused": str(error)}
    else:
        told = {"scene": save_copy(copy)}
    Path(answer).write_text(json.dumps(told))


if __name__ == "__main__":
    main()
