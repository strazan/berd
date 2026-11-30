from pathlib import Path

from berd.backends.base import RenderBackend
from berd.backends.local import local_backend
from berd.backends.modal_backend import modal_backend
from berd.core.modal_storage import ModalVolumeStorage
from berd.core.storage import Storage


def backend_for(
    storage: Storage,
    blender: Path | str | None = None,
    ffmpeg: Path | str | None = None,
    max_workers: int | None = None,
    max_cost: float | None = None,
    keep_days: float | None = None,
    start_minutes: float | None = None,
    gpu: bool | str | None = None,
) -> RenderBackend:
    if isinstance(storage, ModalVolumeStorage):
        return modal_backend(
            storage, max_workers, max_cost, keep_days, start_minutes, gpu=gpu
        )
    return local_backend(storage, blender, ffmpeg, gpu=gpu)
