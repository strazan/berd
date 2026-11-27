import hashlib
import http.client
import shutil
import sys
import tarfile
import tempfile
import urllib.request
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from blendercloud.core.blender_lock import (
    lock_file,
    pinned_blenders,
    pinned_version,
    this_platform,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
INSTALL_ROOT = REPO_ROOT / ".cache" / "blender"
ARCHIVE_SUFFIX = ".tar.xz"
SOCKET_TIMEOUT_SECONDS = 60


class FetchError(Exception):
    pass


@dataclass(frozen=True)
class Build:
    archive: str
    sha256: str
    urls: Sequence[str]

    @property
    def install_dir(self) -> Path:
        return INSTALL_ROOT / self.archive.removesuffix(ARCHIVE_SUFFIX)

    @property
    def executable(self) -> Path:
        return self.install_dir / "blender"


def pinned_build() -> Build:
    pinned = pinned_blenders(this_platform())
    if not pinned:
        raise FetchError(
            f"{lock_file()} pins no Blender build for {this_platform()}. "
            f"Install Blender {pinned_version()} and point BLENDERCLOUD_BLENDER at it."
        )
    return Build(pinned[0].archive, pinned[0].sha256, pinned[0].urls)


def sha256_of(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def download(urls: Sequence[str], sha256: str, destination: Path) -> None:
    partial = destination.with_name(destination.name + ".part")
    for url in urls:
        print(f"Downloading {url}", file=sys.stderr)
        try:
            with (
                urllib.request.urlopen(url, timeout=SOCKET_TIMEOUT_SECONDS) as response,
                partial.open("wb") as file,
            ):
                shutil.copyfileobj(response, file)
        except (OSError, http.client.HTTPException) as error:
            print(f"Skipping {url}: {error}", file=sys.stderr)
            continue
        actual_sha256 = sha256_of(partial)
        if actual_sha256 == sha256:
            partial.replace(destination)
            return
        print(
            f"Skipping {url}: SHA256 is {actual_sha256}, expected {sha256}",
            file=sys.stderr,
        )
    partial.unlink(missing_ok=True)
    raise FetchError(f"No source delivered {destination.name} with SHA256 {sha256}")


def unpack(archive: Path, install_dir: Path) -> None:
    with tempfile.TemporaryDirectory(dir=install_dir.parent) as staging:
        with tarfile.open(archive) as tar:
            tar.extractall(staging, filter="data")
        (Path(staging) / install_dir.name).rename(install_dir)


def install(build: Build) -> Path:
    if build.executable.is_file():
        return build.executable
    INSTALL_ROOT.mkdir(parents=True, exist_ok=True)
    archive = INSTALL_ROOT / build.archive
    if not (archive.is_file() and sha256_of(archive) == build.sha256):
        download(build.urls, build.sha256, archive)
    unpack(archive, build.install_dir)
    return build.executable


def main() -> None:
    try:
        print(install(pinned_build()))
    except FetchError as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
