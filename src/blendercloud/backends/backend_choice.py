from pathlib import Path

from blendercloud.backends.base import RenderBackend
from blendercloud.backends.local import local_backend
from blendercloud.backends.modal_backend import ModalBackend
from blendercloud.core.modal_storage import ModalVolumeStorage
from blendercloud.core.storage import Storage


def backend_for(
    storage: Storage,
    blender: Path | str | None = None,
    ffmpeg: Path | str | None = None,
) -> RenderBackend:
    if isinstance(storage, ModalVolumeStorage):
        return ModalBackend(storage)
    return local_backend(storage, blender, ffmpeg)
