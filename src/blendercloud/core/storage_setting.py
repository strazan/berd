import os
from pathlib import Path

from blendercloud.core.local_storage import LocalFolderStorage
from blendercloud.core.storage import Storage

STORAGE_VARIABLE = "BLENDERCLOUD_STORAGE"
DEFAULT_STORAGE_FOLDER = "blendercloud"


def storage_named(setting: Path | str) -> Storage:
    return LocalFolderStorage(Path(setting).expanduser())


def chosen_storage(setting: Path | str | None = None) -> Storage:
    return storage_named(
        setting
        or os.environ.get(STORAGE_VARIABLE)
        or Path.home() / DEFAULT_STORAGE_FOLDER
    )
