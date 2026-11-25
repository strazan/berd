from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Literal

from blendercloud.core.live_blender import LiveBlender

Mode = Literal["viewport", "render"]

FUNCTIONS: dict[Mode, tuple[str, str]] = {
    "viewport": ("viewport.py", "capture_viewport"),
    "render": ("preview.py", "render_preview"),
}


@dataclass(frozen=True)
class Look:
    image: bytes
    path: Path
    seconds: float


def look(mode: Mode, blender: LiveBlender | None = None) -> Look:
    script, function = FUNCTIONS[mode]
    source = files("blendercloud.blender_scripts").joinpath(script).read_text()
    blender = blender or LiveBlender.from_environment()
    result = blender.run(f"{source}\n\nresult = {function}()\n")
    path = Path(result["path"])
    return Look(image=path.read_bytes(), path=path, seconds=result["seconds"])
