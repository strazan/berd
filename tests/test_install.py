import json
import os
import pickle
import subprocess
from dataclasses import asdict
from importlib.metadata import requires, version
from pathlib import Path

import pytest

from blendercloud import blender_executable
from blendercloud.backends.modal_app import source_fingerprint
from blendercloud.core.azure_storage import AzureBlobStorage
from blendercloud.core.blender_lock import pinned_blenders, pinned_version

REPOSITORY = Path(__file__).resolve().parent.parent
INSTALL_SECONDS = 300
PROGRAM_SECONDS = 60
CONTAINER_URL = "https://studio.blob.core.windows.net/alice"
INSTALL_THE_EXTRA = (
    "Azure Blob storage needs the Azure packages, and the module 'azure' is not "
    "installed. Install blendercloud with its azure extra, as blendercloud[azure]. "
    "From a checkout: uv tool install '.[azure]'\n"
)
LIST_WHAT_IS_INSTALLED = """
import json
from importlib.metadata import distributions

print(json.dumps(sorted(distribution.name for distribution in distributions())))
"""
IMPORT_EVERY_MODULE = """
import importlib
import pkgutil

import blendercloud

RUN_INSIDE_BLENDER = "blendercloud.blender_scripts."
for module in pkgutil.walk_packages(blendercloud.__path__, "blendercloud."):
    if not module.name.startswith(RUN_INSIDE_BLENDER):
        importlib.import_module(module.name)
        print(module.name)
"""
READ_THE_BLENDER_LOCK = """
import json
from dataclasses import asdict

from blendercloud.core.blender_lock import pinned_blenders, pinned_version

pinned = [asdict(blender) for blender in pinned_blenders("linux-x86_64")]
print(json.dumps({"version": pinned_version(), "linux-x86_64": pinned}))
"""
IMPORT_THE_MODAL_CLIENT = """
import modal

print(modal.__version__)
"""
MAKE_AN_AZURE_BLOB_STORAGE = """
import sys

from blendercloud.core.azure_storage import AzureBlobStorage, AzurePackagesMissingError

try:
    AzureBlobStorage(sys.argv[1])
except AzurePackagesMissingError as error:
    print(error)
"""
UNPICKLE_AN_AZURE_BLOB_STORAGE = """
import pickle
import sys

from blendercloud.core.azure_storage import AzurePackagesMissingError

try:
    pickle.loads(bytes.fromhex(sys.argv[1]))
except AzurePackagesMissingError as error:
    print(error)
"""


@pytest.fixture(scope="module")
def plain_install(uv: str, tmp_path_factory: pytest.TempPathFactory) -> Path:
    environment = tmp_path_factory.mktemp("plain-install") / "environment"
    installed = subprocess.run(
        [
            uv,
            "sync",
            "--locked",
            "--no-dev",
            "--no-editable",
            "--refresh-package",
            "blendercloud",
        ],
        cwd=REPOSITORY,
        env={**os.environ, "UV_PROJECT_ENVIRONMENT": str(environment)},
        capture_output=True,
        text=True,
        timeout=INSTALL_SECONDS,
    )
    if installed.returncode != 0:
        pytest.fail(f"uv did not install the package:\n{installed.stderr}")
    return environment / "bin"


@pytest.fixture
def without_modal_settings(tmp_path: Path) -> dict[str, str]:
    kept = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith("MODAL_")
    }
    return {**kept, "HOME": str(tmp_path)}


def answer_of(
    plain_install: Path,
    program: str,
    *arguments: str,
    cwd: Path,
    env: dict[str, str] | None = None,
) -> str:
    completed = subprocess.run(
        [plain_install / "python", "-I", "-c", program, *arguments],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=PROGRAM_SECONDS,
    )
    assert completed.returncode == 0, completed.stderr
    return completed.stdout


def test_plain_install_has_the_modal_client_and_no_azure_package(
    plain_install: Path, tmp_path: Path
) -> None:
    installed = json.loads(
        answer_of(plain_install, LIST_WHAT_IS_INSTALLED, cwd=tmp_path)
    )

    assert {"blendercloud", "modal"} <= set(installed)
    assert [name for name in installed if name.startswith("azure")] == []


def test_every_module_of_a_plain_install_imports(
    plain_install: Path, tmp_path: Path
) -> None:
    imported = answer_of(plain_install, IMPORT_EVERY_MODULE, cwd=tmp_path).split()

    assert {
        "blendercloud.cli",
        "blendercloud.core.azure_storage",
        "blendercloud.worker.cli",
    } <= set(imported)


@pytest.mark.parametrize("command", ["bcloud", "bcloud-worker"])
def test_command_of_a_plain_install_starts(
    plain_install: Path, tmp_path: Path, command: str
) -> None:
    completed = subprocess.run(
        [plain_install / command, "--help"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=PROGRAM_SECONDS,
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.startswith(f"usage: {command} ")


def test_plain_install_tells_the_version_and_source_of_the_checkout_it_was_built_from(
    plain_install: Path, tmp_path: Path
) -> None:
    completed = subprocess.run(
        [plain_install / "bcloud", "--version"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=PROGRAM_SECONDS,
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout == (
        f"bcloud {version('blendercloud')} (source {source_fingerprint()})\n"
    )


def test_plain_install_carries_the_blender_lock_of_the_checkout(
    plain_install: Path, tmp_path: Path
) -> None:
    answer = json.loads(answer_of(plain_install, READ_THE_BLENDER_LOCK, cwd=tmp_path))

    assert answer == {
        "version": pinned_version(),
        "linux-x86_64": [
            {**asdict(blender), "urls": list(blender.urls)}
            for blender in pinned_blenders("linux-x86_64")
        ],
    }
    assert answer["linux-x86_64"]


def test_plain_install_finds_its_pins_and_the_blender_they_installed(
    plain_install: Path, tmp_path: Path
) -> None:
    installed = blender_executable.installed_blender()
    if installed is None:
        pytest.fail(
            "The pinned Blender is not installed. Run `uv run bcloud blender install`."
        )

    completed = subprocess.run(
        [plain_install / "bcloud", "blender", "install"],
        cwd=tmp_path,
        env={
            name: value
            for name, value in os.environ.items()
            if name != blender_executable.BLENDER_VARIABLE
        },
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=PROGRAM_SECONDS,
    )

    assert (completed.returncode, completed.stderr) == (0, "")
    assert json.loads(completed.stdout) == {
        "version": pinned_version(),
        "blender": str(installed),
        "source": None,
    }


def test_modal_client_of_a_plain_install_imports_without_a_token(
    plain_install: Path, tmp_path: Path, without_modal_settings: dict[str, str]
) -> None:
    answer = answer_of(
        plain_install, IMPORT_THE_MODAL_CLIENT, cwd=tmp_path, env=without_modal_settings
    )

    assert answer == f"{version('modal')}\n"


def test_package_requires_one_exact_version_of_the_modal_client() -> None:
    required = [
        requirement
        for requirement in requires("blendercloud")
        if requirement.startswith("modal")
    ]

    assert required == [f"modal=={version('modal')}"]


def test_azure_blob_storage_in_a_plain_install_says_what_to_install(
    plain_install: Path, tmp_path: Path
) -> None:
    answer = answer_of(
        plain_install, MAKE_AN_AZURE_BLOB_STORAGE, CONTAINER_URL, cwd=tmp_path
    )

    assert answer == INSTALL_THE_EXTRA


def test_azure_blob_storage_unpickled_in_a_plain_install_says_what_to_install(
    plain_install: Path, tmp_path: Path
) -> None:
    pickled = pickle.dumps(AzureBlobStorage(CONTAINER_URL))

    answer = answer_of(
        plain_install, UNPICKLE_AN_AZURE_BLOB_STORAGE, pickled.hex(), cwd=tmp_path
    )

    assert answer == INSTALL_THE_EXTRA
