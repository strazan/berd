import json
import os
import runpy
import sys
from pathlib import Path

import bpy

GPU_BACKENDS = ("OPTIX", "METAL")
PREVIEW_SCENARIO = Path(__file__).with_name("preview_scenario.py")
describe_settings = runpy.run_path(str(PREVIEW_SCENARIO))["describe_settings"]


def backend_with_every_gpu_off(preferences: bpy.types.AddonPreferences) -> str:
    configured = preferences.compute_device_type
    for backend in GPU_BACKENDS:
        try:
            preferences.compute_device_type = backend
        except TypeError:
            continue
        for device in preferences.get_devices_for_type(backend):
            device.use = False
        preferences.compute_device_type = configured
        return backend
    raise RuntimeError(f"This Blender has none of {GPU_BACKENDS}.")


def main() -> None:
    case = json.loads(Path(sys.argv[-1]).read_text())
    names = runpy.run_path(case["source"])["render_preview"].__globals__
    render_preview, start_warm_up = names["render_preview"], names["start_warm_up"]
    preferences = bpy.context.preferences.addons["cycles"].preferences
    backend = backend_with_every_gpu_off(preferences)
    started: list[str] = []
    report: dict[str, object] = {
        "backend": backend,
        "blender": bpy.app.binary_path,
        "session": os.getsid(0),
        "retry_seconds": names["WARM_UP_RETRY_SECONDS"],
        "started": started,
    }

    def claimed_gpu(preferences: bpy.types.AddonPreferences) -> str:
        return backend

    def recorded_start(script: str, state_file: Path, settings: object) -> None:
        started.append(str(state_file))
        start_warm_up(script, state_file, settings)

    def record_write(*_: object) -> None:
        report["during"] = describe_settings()

    names["pick_device"] = claimed_gpu
    names["start_warm_up"] = recorded_start
    for name, value in case["preferences"].items():
        setattr(preferences, name, value)
    bpy.app.handlers.render_write.append(record_write)
    report["before"] = describe_settings()
    try:
        report["result"] = render_preview(case["target"], **case["arguments"])
    except (RuntimeError, OSError) as error:
        report["error"] = str(error)
    report["after"] = describe_settings()
    Path(case["report"]).write_text(json.dumps(report))


if __name__ == "__main__":
    main()
