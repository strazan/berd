import ast
from pathlib import Path
from typing import get_protocol_members

import pytest

from blendercloud.core.local_storage import LocalFolderStorage
from blendercloud.core.modal_storage import ModalVolumeStorage
from blendercloud.core.storage import Storage
from blendercloud.core.storage_setting import (
    STORAGE_VARIABLE,
    chosen_storage,
    storage_named,
)

PACKAGE = Path(__file__).resolve().parent.parent / "src" / "blendercloud"


def called(call: ast.Call) -> str | None:
    return getattr(call.func, "id", None) or getattr(call.func, "attr", None)


def test_storage_is_the_named_folder_then_the_variable_then_a_folder_at_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv(STORAGE_VARIABLE, raising=False)
    chosen_storage().put("default", b"")
    monkeypatch.setenv(STORAGE_VARIABLE, "~/from-variable")
    chosen_storage().put("variable", b"")
    chosen_storage(tmp_path / "named").put("named", b"")

    assert sorted(
        path.relative_to(tmp_path).as_posix()
        for path in tmp_path.rglob("*")
        if path.is_file()
    ) == ["home/blendercloud/default", "home/from-variable/variable", "named/named"]


def test_setting_names_a_folder_and_a_tilde_at_its_start_is_the_home_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv(STORAGE_VARIABLE, str(tmp_path / "from-variable"))

    storage_named(tmp_path / "named").put("named", b"")
    storage_named("~/renders").put("at-home", b"")

    assert sorted(
        path.relative_to(tmp_path).as_posix()
        for path in tmp_path.rglob("*")
        if path.is_file()
    ) == ["home/renders/at-home", "named/named"]


def test_setting_that_starts_with_modal_names_a_modal_volume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(STORAGE_VARIABLE, "modal://from-variable")

    assert storage_named("modal://renders") == ModalVolumeStorage("renders")
    assert chosen_storage("modal://renders") == ModalVolumeStorage("renders")
    assert chosen_storage() == ModalVolumeStorage("from-variable")
    for folder in ("modal", "modal:renders", tmp_path / "modal:" / "renders"):
        assert isinstance(storage_named(folder), LocalFolderStorage)


def test_only_one_module_of_the_package_builds_a_storage() -> None:
    modules = {
        path.relative_to(PACKAGE).as_posix(): ast.parse(path.read_text())
        for path in PACKAGE.rglob("*.py")
    }
    storages = {
        node.name
        for module in modules.values()
        for node in ast.walk(module)
        if isinstance(node, ast.ClassDef)
        and node.name != Storage.__name__
        and get_protocol_members(Storage)
        <= {item.name for item in node.body if isinstance(item, ast.FunctionDef)}
    }

    builds_one = sorted(
        name
        for name, module in modules.items()
        if any(
            isinstance(node, ast.Call) and called(node) in storages
            for node in ast.walk(module)
        )
    )

    assert {
        "LocalFolderStorage",
        "AzureBlobStorage",
        "ModalVolumeStorage",
        "MountedVolumeStorage",
    } <= storages
    assert builds_one == ["core/storage_setting.py"]
