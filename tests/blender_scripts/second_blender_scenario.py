import json
import runpy
import sys
import time
from pathlib import Path

import bpy

FOREVER_SECONDS = 3600
PREVIEW_SCENARIO = Path(__file__).with_name("preview_scenario.py")
describe_settings = runpy.run_path(str(PREVIEW_SCENARIO))["describe_settings"]


def main() -> None:
    case = json.loads(Path(sys.argv[-1]).read_text())
    names = runpy.run_path(case["source"])["warm_up"].__globals__
    backend = json.loads(Path(case["state_file"]).read_text())["backend"]
    report: dict[str, object] = {}

    def claimed_gpu(preferences: bpy.types.AddonPreferences) -> str:
        return backend

    def record_write(*_: object) -> None:
        report["during"] = describe_settings()

    def render_forever(*_: object, **__: object) -> None:
        time.sleep(FOREVER_SECONDS)

    names["pick_device"] = claimed_gpu
    if "limit_seconds" in case:
        names["WARM_UP_LIMIT_SECONDS"] = case["limit_seconds"]
        names["render_preview"] = render_forever
    bpy.app.handlers.render_write.append(record_write)
    names["warm_up"](case["state_file"])
    Path(case["report"]).write_text(json.dumps(report))


if __name__ == "__main__":
    main()
