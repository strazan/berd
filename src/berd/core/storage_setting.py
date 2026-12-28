import os
from collections.abc import Sequence
from pathlib import Path

from modal.config import config

from berd.core.local_storage import STAGING_DIRECTORY, LocalFolderStorage
from berd.core.modal_storage import (
    ModalStorageError,
    ModalVolumeStorage,
    MountedVolume,
    MountOnlyStorage,
    mount_folder,
)
from berd.core.mount_without_links import FolderWithoutLinks, MountWithoutLinks
from berd.core.storage import Storage

STORAGE_VARIABLE = "BERD_STORAGE"
DEFAULT_STORAGE_FOLDER = "berd"
DEFAULT_MODAL_VOLUME = "berd"
MODAL_VOLUME = "modal://"


def storage_named(setting: Path | str) -> Storage:
    if isinstance(setting, str) and setting.startswith(MODAL_VOLUME):
        return ModalVolumeStorage(setting.removeprefix(MODAL_VOLUME))
    return LocalFolderStorage(Path(setting).expanduser())


def on_its_mount(storage: Storage) -> Storage:
    """The storage of a container that mounts the whole Volume: the job process.

    It works on the files of the mount and follows no link there. A render
    worker writes the folder of its job, and a scene a user gave runs in a
    render worker, so a link in the Volume is one berd did not make.
    """
    if isinstance(storage, ModalVolumeStorage):
        folder = Path(mount_folder(storage.volume))
        if folder.is_dir():
            return MountWithoutLinks(storage, FolderWithoutLinks(folder))
    return storage


def on_its_mount_alone(
    storage: Storage,
    volume: MountedVolume | None,
    writes_below: str = "",
    found_there: Sequence[str] = (),
) -> Storage:
    """The storage of a container that has only a mount and the Volume handed to it.

    With `writes_below`, that folder of the Volume is all that is mounted. A
    folder of `found_there` is then read from its copy below `writes_below`:
    a link stands where it would be mounted.
    """
    if not isinstance(storage, ModalVolumeStorage):
        return storage
    folder = Path(mount_folder(storage.volume))
    if volume is None or not (folder / writes_below).is_dir():
        raise ModalStorageError(
            f"The Volume {storage.volume} is reached here only as the folder {folder}, "
            "through the Volume that is handed over with the call. "
            + (
                "No Volume was handed over."
                if volume is None
                else "It is not mounted there."
            )
        )
    for name in found_there:
        link = folder / name
        if not link.is_symlink() and not link.exists():
            link.symlink_to(folder / writes_below / name, target_is_directory=True)
    staging = folder / writes_below / STAGING_DIRECTORY
    return MountOnlyStorage(
        volume, LocalFolderStorage(folder, staging), writes_below=writes_below
    )


def folder_of_this_machine() -> Storage:
    """The folder a job that renders on this machine whatever the token keeps its files in.

    It is the folder the storage setting names, and the default folder when
    the setting names none or a Modal Volume.
    """
    setting = os.environ.get(STORAGE_VARIABLE)
    if setting and not setting.startswith(MODAL_VOLUME):
        return storage_named(setting)
    return LocalFolderStorage(Path.home() / DEFAULT_STORAGE_FOLDER)


def volume_on_modal() -> str:
    """The setting of the Modal Volume a job that renders on Modal whatever the setting keeps its files in.

    It is the Modal Volume the storage setting names, and the default one when
    the setting names none or a folder.
    """
    setting = os.environ.get(STORAGE_VARIABLE)
    if setting and setting.startswith(MODAL_VOLUME):
        return setting
    return MODAL_VOLUME + DEFAULT_MODAL_VOLUME


def modal_token_found() -> bool:
    return bool(config.get("token_id") and config.get("token_secret"))


def chosen_storage(setting: Path | str | None = None) -> Storage:
    setting = setting or os.environ.get(STORAGE_VARIABLE)
    if setting:
        return storage_named(setting)
    if modal_token_found():
        return ModalVolumeStorage(DEFAULT_MODAL_VOLUME)
    return LocalFolderStorage(Path.home() / DEFAULT_STORAGE_FOLDER)
