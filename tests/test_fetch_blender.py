import shutil
import tarfile
from pathlib import Path

import pytest

import fetch_blender

WRONG_SHA256 = "0" * 64


@pytest.fixture
def source(tmp_path: Path) -> Path:
    path = tmp_path / "source.bin"
    path.write_bytes(b"pinned")
    return path


@pytest.fixture
def archive(tmp_path: Path) -> Path:
    tree = tmp_path / "tree" / "blender-test"
    tree.mkdir(parents=True)
    (tree / "blender").write_text("unpacked")
    path = tmp_path / "blender-test.tar.xz"
    with tarfile.open(path, "w:xz") as tar:
        tar.add(tree, arcname=tree.name)
    return path


@pytest.fixture
def install_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "install"
    path.mkdir()
    monkeypatch.setattr(fetch_blender, "INSTALL_ROOT", path)
    return path


def test_download_skips_sources_that_fail_or_differ_from_the_pin(
    tmp_path: Path, source: Path
) -> None:
    missing = tmp_path / "missing.bin"
    tampered = tmp_path / "tampered.bin"
    tampered.write_bytes(b"tampered")
    destination = tmp_path / "downloaded.bin"

    fetch_blender.download(
        [missing.as_uri(), tampered.as_uri(), source.as_uri()],
        fetch_blender.sha256_of(source),
        destination,
    )

    assert destination.read_bytes() == source.read_bytes()


def test_download_keeps_nothing_when_no_source_matches_the_pin(
    tmp_path: Path, source: Path
) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()

    with pytest.raises(fetch_blender.FetchError):
        fetch_blender.download(
            [source.as_uri()], WRONG_SHA256, downloads / "downloaded.bin"
        )

    assert list(downloads.iterdir()) == []


def test_install_unpacks_a_cached_archive_that_matches_the_pin_without_downloading(
    archive: Path, install_root: Path
) -> None:
    shutil.copy(archive, install_root / archive.name)
    build = fetch_blender.Build(
        archive=archive.name, sha256=fetch_blender.sha256_of(archive), urls=[]
    )

    executable = fetch_blender.install(build)

    assert executable.read_text() == "unpacked"


def test_install_replaces_a_cached_archive_that_differs_from_the_pin(
    archive: Path, install_root: Path
) -> None:
    cached_archive = install_root / archive.name
    cached_archive.write_bytes(b"tampered")
    build = fetch_blender.Build(
        archive=archive.name,
        sha256=fetch_blender.sha256_of(archive),
        urls=[archive.as_uri()],
    )

    executable = fetch_blender.install(build)

    assert executable.read_text() == "unpacked"
    assert fetch_blender.sha256_of(cached_archive) == build.sha256
