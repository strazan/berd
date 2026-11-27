import json
import os
import runpy
import subprocess
import sys
from pathlib import Path

import bpy

SCRIPTS = Path(__file__).parent
SECOND_BLENDER_SECONDS = 60
describe_settings = runpy.run_path(str(SCRIPTS / "preview_scenario.py"))[
    "describe_settings"
]
gpus = runpy.run_path(str(SCRIPTS / "listed_gpu.py"))


def ended(process: subprocess.Popen[bytes]) -> bool:
    try:
        process.wait(SECOND_BLENDER_SECONDS)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
        return False
    return True


def main() -> None:
    case = json.loads(Path(sys.argv[-1]).read_text())
    render_preview = runpy.run_path(case["source"])["render_preview"]
    preferences = bpy.context.preferences.addons["cycles"].preferences
    backend = gpus[case["gpu"]](preferences)
    start_process = subprocess.Popen
    started: list[list[str]] = []
    processes: list[subprocess.Popen[bytes]] = []
    report: dict[str, object] = {
        "backend": backend,
        "blender": bpy.app.binary_path,
        "session": os.getsid(0),
        "started": started,
    }

    def recorded_start(
        command: list[str], **options: object
    ) -> subprocess.Popen[bytes]:
        started.append(command)
        processes.append(start_process(command, **options))
        return processes[-1]

    def record_write(*_: object) -> None:
        report["during"] = describe_settings()

    subprocess.Popen = recorded_start
    bpy.app.handlers.render_write.append(record_write)
    exec(case["change"], {"bpy": bpy, "scene": bpy.context.scene})
    report["before"] = describe_settings()
    try:
        report["result"] = render_preview(case["target"], **case["arguments"])
    except (RuntimeError, OSError) as error:
        report["error"] = str(error)
    report["after"] = describe_settings()
    report["ended"] = [ended(process) for process in processes]
    Path(case["report"]).write_text(json.dumps(report))


if __name__ == "__main__":
    main()
