import json
import runpy
import sys
import time
from pathlib import Path

import bpy

FOREVER_SECONDS = 3600
SCRIPTS = Path(__file__).parent
describe_settings = runpy.run_path(str(SCRIPTS / "preview_scenario.py"))[
    "describe_settings"
]
list_a_gpu = runpy.run_path(str(SCRIPTS / "listed_gpu.py"))["list_a_gpu"]


def main() -> None:
    case = json.loads(Path(sys.argv[-1]).read_text())
    warm_up = runpy.run_path(case["source"])["warm_up"]
    renders: list[dict[str, object]] = []

    def record_write(scene: bpy.types.Scene, *_: object) -> None:
        rendered = sorted(part.name for part in scene.objects if not part.hide_render)
        renders.append({"settings": describe_settings(), "rendered": rendered})

    def never_get_done(*_: object) -> None:
        time.sleep(FOREVER_SECONDS)

    list_a_gpu(bpy.context.preferences.addons["cycles"].preferences)
    if "limit_seconds" in case:
        warm_up.__globals__["LIMIT_SECONDS"] = case["limit_seconds"]
        bpy.app.handlers.render_init.append(never_get_done)
    bpy.app.handlers.render_write.append(record_write)
    warm_up(Path(case["state_file"]))
    Path(case["report"]).write_text(json.dumps({"renders": renders}))


if __name__ == "__main__":
    main()
