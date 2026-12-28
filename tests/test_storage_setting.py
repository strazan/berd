import ast
import os
import subprocess
import sys
from pathlib import Path
from typing import get_protocol_members

import pytest

from berd.core.local_storage import LocalFolderStorage
from berd.core.modal_storage import ModalVolumeStorage
from berd.core.storage import Storage
from berd.core.storage_setting import (
    DEFAULT_MODAL_VOLUME,
    STORAGE_VARIABLE,
    chosen_storage,
    folder_of_this_machine,
    storage_named,
    volume_on_modal,
)

PACKAGE = Path(__file__).resolve().parent.parent / "src" / "berd"
PROGRAM_SECONDS = 60
TOKEN_VARIABLES = {"MODAL_TOKEN_ID": "ak-made-up", "MODAL_TOKEN_SECRET": "as-made-up"}
TOKEN_FILE = """
[default]
token_id = "ak-made-up"
token_secret = "as-made-up"
active = true
"""
SHOW_THE_CHOSEN_STORAGE = """
from berd.core.storage_setting import chosen_storage

storage = chosen_storage()
print(type(storage).__name__, getattr(storage, "volume", ""))
if not hasattr(storage, "volume"):
    storage.put("written-through-the-storage", b"")
"""


def is_folder(storage: Storage, folder: Path) -> bool:
    storage.put("written-through-the-storage", b"")
    return (folder / "written-through-the-storage").is_file()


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
    ) == ["home/berd/default", "home/from-variable/variable", "named/named"]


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


def test_modal_token_and_no_setting_gives_the_modal_volume_named_berd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(STORAGE_VARIABLE, raising=False)
    for name, value in TOKEN_VARIABLES.items():
        monkeypatch.setenv(name, value)

    assert DEFAULT_MODAL_VOLUME == "berd"
    assert chosen_storage() == ModalVolumeStorage("berd")
    assert is_folder(chosen_storage(tmp_path / "named"), tmp_path / "named")
    monkeypatch.setenv(STORAGE_VARIABLE, str(tmp_path / "from-variable"))
    assert is_folder(chosen_storage(), tmp_path / "from-variable")
    assert chosen_storage("modal://renders") == ModalVolumeStorage("renders")


def test_folder_of_this_machine_is_the_one_the_setting_names_also_with_a_modal_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    for name, value in TOKEN_VARIABLES.items():
        monkeypatch.setenv(name, value)
    at_home = tmp_path / "home" / "berd"

    monkeypatch.delenv(STORAGE_VARIABLE, raising=False)
    assert is_folder(folder_of_this_machine(), at_home)
    monkeypatch.setenv(STORAGE_VARIABLE, "modal://renders")
    assert is_folder(folder_of_this_machine(), at_home)
    monkeypatch.setenv(STORAGE_VARIABLE, str(tmp_path / "named"))
    assert is_folder(folder_of_this_machine(), tmp_path / "named")


def test_volume_on_modal_is_the_one_the_setting_names_and_else_the_default_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(STORAGE_VARIABLE, raising=False)
    assert volume_on_modal() == "modal://berd"
    monkeypatch.setenv(STORAGE_VARIABLE, str(tmp_path / "named"))
    assert volume_on_modal() == "modal://berd"
    monkeypatch.setenv(STORAGE_VARIABLE, "modal://films")
    assert volume_on_modal() == "modal://films"
    assert chosen_storage(volume_on_modal()) == ModalVolumeStorage("films")


@pytest.mark.parametrize(
    "token",
    [
        {"MODAL_TOKEN_ID": "ak-made-up"},
        {"MODAL_TOKEN_SECRET": "as-made-up"},
        {"MODAL_TOKEN_ID": "", "MODAL_TOKEN_SECRET": ""},
        {"MODAL_TOKEN_ID": "ak-made-up", "MODAL_TOKEN_SECRET": ""},
    ],
    ids=["only the id", "only the secret", "both empty", "empty secret"],
)
def test_half_a_modal_token_or_an_empty_one_leaves_the_folder_at_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, token: dict[str, str]
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv(STORAGE_VARIABLE, raising=False)
    for name, value in token.items():
        monkeypatch.setenv(name, value)

    assert is_folder(chosen_storage(), tmp_path / "berd")


@pytest.mark.parametrize(
    ("token_file", "storage"),
    [
        (TOKEN_FILE, "ModalVolumeStorage berd"),
        (None, "LocalFolderStorage"),
    ],
    ids=["token of modal token new", "no token"],
)
def test_token_that_modal_keeps_in_its_file_counts_as_a_token(
    tmp_path: Path, token_file: str | None, storage: str
) -> None:
    if token_file is not None:
        (tmp_path / ".modal.toml").write_text(token_file)
    environment = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith("MODAL_") and name != STORAGE_VARIABLE
    }

    completed = subprocess.run(
        [sys.executable, "-c", SHOW_THE_CHOSEN_STORAGE],
        env={**environment, "HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=PROGRAM_SECONDS,
    )

    assert completed.stderr == ""
    assert completed.stdout.strip() == storage
    written = tmp_path / "berd" / "written-through-the-storage"
    assert written.is_file() == (token_file is None)


def test_token_file_at_home_is_not_read_by_a_test_without_the_modal_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".modal.toml").write_text(TOKEN_FILE)
    monkeypatch.delenv(STORAGE_VARIABLE, raising=False)

    completed = subprocess.run(
        [sys.executable, "-c", SHOW_THE_CHOSEN_STORAGE],
        env={**os.environ, "HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=PROGRAM_SECONDS,
    )

    assert completed.stdout.strip() == "LocalFolderStorage"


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
        "MountOnlyStorage",
    } <= storages
    assert builds_one == ["core/storage_setting.py"]


def calls_by_function(names: set[str]) -> dict[str, set[str]]:
    """The functions of the package that call one of the names, by module."""
    found: dict[str, set[str]] = {}
    for path in PACKAGE.rglob("*.py"):
        module = ast.parse(path.read_text())
        for function in module.body:
            if any(
                isinstance(node, ast.Call) and called(node) in names
                for node in ast.walk(function)
            ):
                at = getattr(function, "name", "the module itself")
                found.setdefault(path.relative_to(PACKAGE).as_posix(), set()).add(at)
    return found


def test_storage_that_follows_no_link_is_built_for_the_mount_of_the_job_process_alone() -> (
    None
):
    """A worker's folder of links, a storage folder on a machine and the workstation get none."""
    assert calls_by_function({"FolderWithoutLinks", "MountWithoutLinks"}) == {
        "core/storage_setting.py": {"on_its_mount"}
    }
    assert calls_by_function({"on_its_mount"}) == {
        "backends/modal_app.py": {"run_job_on_workers"}
    }


def test_storage_folder_on_a_machine_follows_a_link_as_it_did(tmp_path: Path) -> None:
    storage = storage_named(tmp_path / "storage")
    storage.put("snapshots/launch/scene.blend", b"a scene")
    (tmp_path / "textures").mkdir()
    (tmp_path / "textures" / "wood.png").write_bytes(b"wood")
    (tmp_path / "storage" / "textures").symlink_to(tmp_path / "textures")
    (tmp_path / "storage" / "latest.blend").symlink_to("snapshots/launch/scene.blend")

    assert type(storage) is LocalFolderStorage
    assert storage.get("latest.blend") == b"a scene"
    assert storage.get("textures/wood.png") == b"wood"
    assert [stored.key for stored in storage.list("textures/")] == ["textures/wood.png"]
    storage.put("textures/oak.png", b"oak")
    assert (tmp_path / "textures" / "oak.png").read_bytes() == b"oak"
