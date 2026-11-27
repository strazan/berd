import os
from pathlib import Path

from modal.config import config

from blendercloud.core.local_storage import LocalFolderStorage
from blendercloud.core.modal_storage import (
    ModalVolumeStorage,
    MountedVolume,
    MountedVolumeStorage,
    MountOnlyStorage,
    mount_folder,
)
from blendercloud.core.storage import Storage

STORAGE_VARIABLE = "BLENDERCLOUD_STORAGE"
DEFAULT_STORAGE_FOLDER = "blendercloud"
DEFAULT_MODAL_VOLUME = "blendercloud"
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


def on_its_mount_alone(storage: Storage, volume: MountedVolume | None) -> Storage:
    if volume is not None and isinstance(storage, ModalVolumeStorage):
        folder = Path(mount_folder(storage.volume))
        if folder.is_dir():
            return MountOnlyStorage(volume, LocalFolderStorage(folder))
    return on_its_mount(storage)


def modal_token_found() -> bool:
    return bool(config.get("token_id") and config.get("token_secret"))


def chosen_storage(setting: Path | str | None = None) -> Storage:
    setting = setting or os.environ.get(STORAGE_VARIABLE)
    if setting:
        return storage_named(setting)
    if modal_token_found():
        return ModalVolumeStorage(DEFAULT_MODAL_VOLUME)
    return LocalFolderStorage(Path.home() / DEFAULT_STORAGE_FOLDER)
