from pathlib import Path

from blendercloud.backends.base import RenderBackend
from blendercloud.backends.local import local_backend
from blendercloud.core.storage import Storage


def backend_for(
    storage: Storage,
    blender: Path | str | None = None,
    ffmpeg: Path | str | None = None,
) -> RenderBackend:
    return local_backend(storage, blender, ffmpeg)
