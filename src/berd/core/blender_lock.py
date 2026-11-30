import platform
import sys
import tomllib
from dataclasses import dataclass
from importlib.resources import files
from importlib.resources.abc import Traversable
from typing import Any


@dataclass(frozen=True)
class PinnedBlender:
    version: str
    archive: str
    sha256: str
    size: int
    urls: tuple[str, ...]


def lock_file() -> Traversable:
    return files("berd").joinpath("locks", "versions.toml")


def read_lock() -> dict[str, Any]:
    return tomllib.loads(lock_file().read_text())["blender"]


def this_platform() -> str:
    return f"{sys.platform}-{platform.machine()}"


def pinned_version() -> str:
    return read_lock()["version"]


def pinned_blenders(platform: str) -> list[PinnedBlender]:
    lock = read_lock()
    if platform not in lock:
        return []
    build = lock[platform]
    return [
        PinnedBlender(
            version=lock["version"],
            archive=build["archive"],
            sha256=build["sha256"],
            size=build["size"],
            urls=tuple(build["urls"]),
        )
    ]
