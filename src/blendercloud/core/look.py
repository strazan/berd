from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from blendercloud import blender_scripts
from blendercloud.core.live_blender import LiveBlender

Mode = Literal["viewport", "render"]

SCRIPTS = Path(blender_scripts.__file__).parent
WARM_UP_SCRIPT = SCRIPTS / "warm_gpu.py"
CALLS: dict[Mode, tuple[str, str]] = {
    "viewport": ("viewport.py", "capture_viewport()"),
    "render": ("preview.py", f"render_preview(warm_up_script={str(WARM_UP_SCRIPT)!r})"),
}


@dataclass(frozen=True)
class Look:
    image: bytes
    path: Path
    seconds: float


def look(mode: Mode, blender: LiveBlender | None = None) -> Look:
    script, call = CALLS[mode]
    source = (SCRIPTS / script).read_text()
    blender = blender or LiveBlender.from_environment()
    result = blender.run(f"{source}\n\nresult = {call}\n")
    path = Path(result["path"])
    return Look(image=path.read_bytes(), path=path, seconds=result["seconds"])
