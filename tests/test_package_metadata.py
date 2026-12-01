import re
import subprocess
import zipfile
from email import message_from_bytes
from email.message import Message
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parent.parent
PYTHON_MINOR = re.compile(r"Programming Language :: Python :: (\d+\.\d+)")
ONE_MINOR_ONLY = re.compile(r"==(\d+\.\d+)\.\*")
BUILD_SECONDS = 120


@pytest.fixture(scope="module")
def metadata(uv: str, tmp_path_factory: pytest.TempPathFactory) -> Message:
    folder = tmp_path_factory.mktemp("built-for-the-metadata")
    subprocess.run(
        [uv, "build", "--wheel", "--out-dir", folder, REPOSITORY],
        check=True,
        capture_output=True,
        timeout=BUILD_SECONDS,
    )
    [wheel] = folder.glob("*.whl")
    with zipfile.ZipFile(wheel) as archive:
        [name] = [
            name for name in archive.namelist() if name.endswith(".dist-info/METADATA")
        ]
        return message_from_bytes(archive.read(name))


def test_classifiers_name_the_one_python_the_package_installs_on(
    metadata: Message,
) -> None:
    classifiers = metadata.get_all("Classifier")
    [minor] = ONE_MINOR_ONLY.fullmatch(metadata["Requires-Python"]).groups()

    assert PYTHON_MINOR.findall("\n".join(classifiers)) == [minor]
    assert "Programming Language :: Python :: 3 :: Only" in classifiers


def test_classifiers_name_the_systems_berd_was_run_on_and_what_it_is_for(
    metadata: Message,
) -> None:
    classifiers = metadata.get_all("Classifier")

    assert [name for name in classifiers if name.startswith("Operating System")] == [
        "Operating System :: MacOS",
        "Operating System :: POSIX :: Linux",
    ]
    assert "Topic :: Multimedia :: Graphics :: 3D Rendering" in classifiers
    assert not [name for name in classifiers if name.startswith("License")]


def test_keywords_name_blender_modal_and_mcp(metadata: Message) -> None:
    keywords = metadata["Keywords"].split(",")

    assert {"blender", "modal", "mcp"} <= set(keywords)


def test_homepage_is_the_only_address_the_package_names(metadata: Message) -> None:
    assert metadata.get_all("Project-URL") == ["Homepage, https://berd.cloud"]
    assert metadata["Home-page"] is None
    assert metadata["Download-URL"] is None
