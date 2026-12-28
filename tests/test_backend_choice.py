import ast
from pathlib import Path
from typing import get_protocol_members

import pytest

from berd.backends.backend_choice import backend_for
from berd.backends.base import RenderBackend
from berd.backends.local import (
    BLENDER_VARIABLE,
    FFMPEG_VARIABLE,
    LocalBackend,
    local_backend,
)
from berd.backends.modal_backend import ModalBackend, modal_backend
from berd.core.job import JobError
from berd.core.local_storage import LocalFolderStorage
from berd.core.modal_storage import ModalVolumeStorage

PACKAGE = Path(__file__).resolve().parent.parent / "src" / "berd"
MAKERS_OF_A_BACKEND = {local_backend.__name__, modal_backend.__name__}


def called(call: ast.Call) -> str | None:
    return getattr(call.func, "id", None) or getattr(call.func, "attr", None)


def test_storage_folder_gets_the_local_backend_with_the_tools_of_this_machine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = LocalFolderStorage(tmp_path / "storage")
    monkeypatch.setenv(BLENDER_VARIABLE, "/from/variable/blender")
    monkeypatch.delenv(FFMPEG_VARIABLE, raising=False)

    assert backend_for(storage) == LocalBackend(
        storage, blender="/from/variable/blender", ffmpeg="ffmpeg"
    )
    assert backend_for(storage, "/named/blender", "/named/ffmpeg") == LocalBackend(
        storage, blender="/named/blender", ffmpeg="/named/ffmpeg"
    )


def test_video_is_made_by_blender_on_this_machine_when_that_is_asked_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = LocalFolderStorage(tmp_path / "storage")
    monkeypatch.delenv(FFMPEG_VARIABLE, raising=False)

    assert backend_for(storage, "/named/blender").video_by_blender is False
    assert backend_for(
        storage, "/named/blender", video_by_blender=True
    ) == LocalBackend(
        storage, blender="/named/blender", ffmpeg="ffmpeg", video_by_blender=True
    )
    assert backend_for(
        ModalVolumeStorage("renders"), video_by_blender=True
    ) == backend_for(ModalVolumeStorage("renders"))


def test_gpu_is_given_to_a_job_on_modal_only_when_it_is_asked_for() -> None:
    renders = ModalVolumeStorage("renders")

    assert backend_for(renders).gpu is None
    assert backend_for(renders, gpu=False).gpu is None
    assert backend_for(renders, gpu=True).gpu == "RTX-PRO-6000"


def test_job_on_modal_gets_the_card_its_submit_names() -> None:
    renders = ModalVolumeStorage("renders")

    assert backend_for(renders, gpu="L40S").gpu == "L40S"
    assert backend_for(renders, gpu="a10").gpu == "A10"
    assert backend_for(renders, gpu="RTX-PRO-6000").gpu == "RTX-PRO-6000"
    assert backend_for(renders, gpu="RTX PRO 6000").gpu == "RTX-PRO-6000"
    assert backend_for(renders, gpu="rtx pro 6000,A10").gpu == "RTX-PRO-6000,A10"
    with pytest.raises(JobError, match="'H100' is not a card a job on Modal is given"):
        backend_for(renders, gpu="H100")


def test_gpu_that_is_asked_for_a_job_on_this_machine_reaches_the_backend_that_refuses_it(
    tmp_path: Path,
) -> None:
    storage = LocalFolderStorage(tmp_path / "storage")

    assert backend_for(storage).gpu_asked_for is False
    assert backend_for(storage, gpu=True).gpu_asked_for is True
    assert backend_for(storage, gpu="L40S").gpu_asked_for is True


def test_only_one_module_picks_the_backend_of_a_storage() -> None:
    modules = {
        path.relative_to(PACKAGE).as_posix(): ast.parse(path.read_text())
        for path in PACKAGE.rglob("*.py")
    }
    backends = {
        node.name
        for module in modules.values()
        for node in ast.walk(module)
        if isinstance(node, ast.ClassDef)
        and node.name != RenderBackend.__name__
        and get_protocol_members(RenderBackend)
        <= {item.name for item in node.body if isinstance(item, ast.FunctionDef)}
    }

    makes_one = {
        name: sorted(
            {
                called(node)
                for node in ast.walk(module)
                if isinstance(node, ast.Call)
                and called(node) in backends | MAKERS_OF_A_BACKEND
            }
        )
        for name, module in modules.items()
    }

    assert {LocalBackend.__name__, ModalBackend.__name__} <= backends
    assert {name: made for name, made in makes_one.items() if made} == {
        "backends/backend_choice.py": ["local_backend", "modal_backend"],
        "backends/local.py": ["LocalBackend"],
        "backends/modal_backend.py": ["ModalBackend"],
    }
