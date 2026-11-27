import json
import runpy
import subprocess
import sys
from pathlib import Path

import _cycles
import bpy

BACKENDS = ("CUDA", "OPTIX", "HIP", "METAL", "ONEAPI")
CPU = ("CPU of this machine", "CPU", "CPU", False, False, True, False, True)


class NotStarted:
    def wait(self) -> int:
        return 0


def devices_of_a_machine_with_a_gpu(backend: str) -> tuple[tuple[object, ...], ...]:
    gpu = (f"{backend} GPU of this machine", backend, "GPU", False, False, True)
    return ((*gpu, False, True), CPU)


def main() -> None:
    case = json.loads(Path(sys.argv[-1]).read_text())
    hidden = sys.modules.get("hide_the_gpus")
    if hidden:
        hidden.devices_of_this_machine = devices_of_a_machine_with_a_gpu
    else:
        _cycles.available_devices = devices_of_a_machine_with_a_gpu
    preview = runpy.run_path(case["source"])
    preferences = bpy.context.preferences.addons["cycles"].preferences
    started: list[list[str]] = []

    def recorded_start(command: list[str], **_: object) -> NotStarted:
        started.append(command)
        return NotStarted()

    subprocess.Popen = recorded_start
    listed = {
        backend: preferences.get_devices_for_type(backend) for backend in BACKENDS
    }
    report = {
        "hidden": hidden is not None,
        "listed": {
            backend: [[device.name, device.type, device.use] for device in devices]
            for backend, devices in listed.items()
        },
        "picked": preview["pick_device"](preferences),
        "started": started,
    }
    if case["look"]:
        look = preview["render_preview"](case["target"], **case["arguments"])
        report["device"] = look["device"]
    Path(case["report"]).write_text(json.dumps(report))


if __name__ == "__main__":
    main()
