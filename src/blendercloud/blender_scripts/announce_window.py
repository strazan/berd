import sys
from pathlib import Path

import bpy

POLL_SECONDS = 0.1


def window_is_laid_out() -> bool:
    return any(
        region.type == "WINDOW" and min(region.width, region.height) > 1
        for window in bpy.context.window_manager.windows
        for area in window.screen.areas
        for region in area.regions
    )


def main() -> None:
    marker = Path(sys.argv[sys.argv.index("--") + 1])
    bpy.context.preferences.view.show_splash = False
    seen_laid_out = False

    def announce_once_drawn() -> float | None:
        nonlocal seen_laid_out
        if seen_laid_out:
            marker.touch()
            return None
        seen_laid_out = window_is_laid_out()
        return POLL_SECONDS

    bpy.app.timers.register(announce_once_drawn, persistent=True)


if __name__ == "__main__":
    main()
