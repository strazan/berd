import json
import os
import runpy
import sys
from pathlib import Path

import bpy

POLL_SECONDS = 0.1
SCRIPTS = Path(__file__).parent
drawing_device = runpy.run_path(str(SCRIPTS / "render_frames.py"))["drawing_device"]
pick_device = runpy.run_path(str(SCRIPTS / "preview.py"))["pick_device"]

Device = dict[str, str]


def window_is_laid_out() -> bool:
    return any(
        region.type == "WINDOW" and min(region.width, region.height) > 1
        for window in bpy.context.window_manager.windows
        for area in window.screen.areas
        for region in area.regions
    )


def cycles_devices() -> list[Device]:
    preferences = bpy.context.preferences.addons["cycles"].preferences
    backend = pick_device(preferences)
    return [
        {"type": device.type, "name": device.name}
        for device in preferences.get_devices_for_type(backend)
        if device.use or device.type == backend == "CPU"
    ]


def what_draws_and_renders() -> dict[str, object]:
    try:
        return {"drawn_by": drawing_device(), "renders_on": cycles_devices()}
    except Exception:
        return {}


def announce(marker: Path) -> None:
    partial = marker.with_name(f".{marker.name}.{os.getpid()}.part")
    partial.write_text(json.dumps(what_draws_and_renders()))
    partial.replace(marker)


def main() -> None:
    marker = Path(sys.argv[sys.argv.index("--") + 1])
    bpy.context.preferences.view.show_splash = False
    seen_laid_out = False

    def announce_once_drawn() -> float | None:
        nonlocal seen_laid_out
        if seen_laid_out:
            announce(marker)
            return None
        seen_laid_out = window_is_laid_out()
        return POLL_SECONDS

    bpy.app.timers.register(announce_once_drawn, persistent=True)


if __name__ == "__main__":
    main()
