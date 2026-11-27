import os
from pathlib import Path

from blendercloud.core.local_storage import LocalFolderStorage
from blendercloud.core.modal_storage import (
    ModalVolumeStorage,
    MountedVolumeStorage,
    mount_folder,
)
from blendercloud.core.storage import Storage

STORAGE_VARIABLE = "BLENDERCLOUD_STORAGE"
DEFAULT_STORAGE_FOLDER = "blendercloud"
MODAL_VOLUME = "modal://"


def storage_named(setting: Path | str) -> Storage:
    if isinstance(setting, str) and setting.startswith(MODAL_VOLUME):
        return ModalVolumeStorage(setting.removeprefix(MODAL_VOLUME))
    return LocalFolderStorage(Path(setting).expanduser())


def on_its_mount(storage: Storage) -> Storage:
    if isinstance(storage, ModalVolumeStorage):
        folder = Path(mount_folder(storage.volume))
        if folder.is_dir():
            return MountedVolumeStorage(storage, LocalFolderStorage(folder))
    return storage


def chosen_storage(setting: Path | str | None = None) -> Storage:
    return storage_named(
        setting
        or os.environ.get(STORAGE_VARIABLE)
        or Path.home() / DEFAULT_STORAGE_FOLDER
    )
