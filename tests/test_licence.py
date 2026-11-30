import hashlib
import subprocess
import tarfile
import zipfile
from email import message_from_bytes
from email.message import Message
from importlib.metadata import version
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parent.parent
LICENCE_FILE = REPOSITORY / "LICENSE"
README = REPOSITORY / "README.md"
GPL_3_AS_THE_FSF_PUBLISHES_IT = (
    "3972dc9744f6499f0f9b2dbf76696f2ae7ad8af9b23dde66d6af86c9dfb36986"
)
HOLDER = "Sigge Labor"
NOTICE = f"""## Licence

Copyright (C) 2026 {HOLDER}

`berd` is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation, either version 3 of the License, or (at your option) any later version.

`berd` is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU General Public License for more details.

You should have received a copy of the GNU General Public License along with `berd`: the file `LICENSE` at the top of the source archive, and `licenses/LICENSE` in the folder `berd-<version>.dist-info` of the installed package. If not, see <https://www.gnu.org/licenses/>.

The source of a release is its source archive: the `.tar.gz` file under "Download files" on the page of `berd` on PyPI.
"""
BUILD_SECONDS = 120


@pytest.fixture(scope="module")
def built(uv: str, tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = tmp_path_factory.mktemp("built-for-the-licence")
    subprocess.run(
        [uv, "build", "--out-dir", folder, REPOSITORY],
        check=True,
        capture_output=True,
        timeout=BUILD_SECONDS,
    )
    return folder


@pytest.fixture(scope="module")
def metadata(built: Path) -> Message:
    [wheel] = built.glob("*.whl")
    with zipfile.ZipFile(wheel) as archive:
        [name] = [
            name for name in archive.namelist() if name.endswith(".dist-info/METADATA")
        ]
        return message_from_bytes(archive.read(name))


def test_licence_file_is_the_gpl_3_text_unchanged() -> None:
    text = LICENCE_FILE.read_bytes()

    assert hashlib.sha256(text).hexdigest() == GPL_3_AS_THE_FSF_PUBLISHES_IT


def test_package_names_its_licence_and_its_author_without_an_address(
    metadata: Message,
) -> None:
    assert metadata["License-Expression"] == "GPL-3.0-or-later"
    assert metadata.get_all("License-File") == ["LICENSE"]
    assert metadata["Author"] == HOLDER
    assert metadata["Author-email"] is None
    assert metadata["Maintainer-email"] is None


def test_wheel_and_source_archive_hold_the_licence_file(built: Path) -> None:
    name = f"berd-{version('berd')}"
    [wheel] = built.glob("*.whl")
    [source] = built.glob("*.tar.gz")

    with zipfile.ZipFile(wheel) as archive:
        in_the_wheel = archive.read(f"{name}.dist-info/licenses/LICENSE")
    with tarfile.open(source) as archive:
        in_the_source = archive.extractfile(f"{name}/LICENSE").read()

    assert in_the_wheel == in_the_source == LICENCE_FILE.read_bytes()


def test_readme_ends_with_the_notice_that_names_the_holder() -> None:
    assert README.read_text().endswith("\n\n" + NOTICE)
