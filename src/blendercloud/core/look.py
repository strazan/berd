from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

from blendercloud.core.live_blender import SCRIPTS, LiveBlender

Mode = Literal["viewport", "render"]

SOURCES: dict[Mode, str] = {"viewport": "viewport.py", "render": "preview.py"}
WARM_UP_SCRIPT = "warm_gpu.py"


class Blender(Protocol):
    def script(self, name: str) -> str: ...

    def read_file(self, path: str) -> bytes: ...

    def run(self, code: str) -> dict[str, Any]: ...


@dataclass(frozen=True)
class Look:
    image: bytes
    path: Path
    seconds: float


def call(mode: Mode, blender: Blender) -> str:
    if mode == "viewport":
        return "capture_viewport()"
    return f"render_preview(warm_up_script={blender.script(WARM_UP_SCRIPT)!r})"


def look(mode: Mode, blender: Blender | None = None) -> Look:
    source = (SCRIPTS / SOURCES[mode]).read_text()
    blender = blender or LiveBlender.from_environment()
    result = blender.run(f"{source}\n\nresult = {call(mode, blender)}\n")
    return Look(
        image=blender.read_file(result["path"]),
        path=Path(result["path"]),
        seconds=result["seconds"],
    )
