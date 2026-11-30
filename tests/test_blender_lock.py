import re

import pytest

from berd.core import blender_lock
from berd.core.blender_lock import (
    PinnedBlender,
    pinned_blenders,
    pinned_version,
    this_platform,
)

LINUX = "linux-x86_64"
MAC = "darwin-arm64"
SHA256 = re.compile(r"[0-9a-f]{64}")
MIN_ARCHIVE_BYTES = 100 * 1024 * 1024
MAX_ARCHIVE_BYTES = 1024 * 1024 * 1024


@pytest.mark.parametrize("platform", [LINUX, MAC])
def test_lock_pins_one_build_of_its_blender_version_for_linux_and_for_macos(
    platform: str,
) -> None:
    (blender,) = pinned_blenders(platform)

    assert blender.version == pinned_version()
    assert re.fullmatch(r"\d+\.\d+\.\d+", blender.version)
    assert blender.version in blender.archive
    assert SHA256.fullmatch(blender.sha256)
    assert type(blender.size) is int
    assert MIN_ARCHIVE_BYTES < blender.size < MAX_ARCHIVE_BYTES
    assert blender.urls
    assert all(
        url.startswith("https://") and url.endswith(f"/{blender.archive}")
        for url in blender.urls
    )


def test_platform_without_a_pinned_build_has_none_and_the_version_is_still_told() -> (
    None
):
    assert pinned_blenders("plan9-mips") == []
    assert pinned_version() == pinned_blenders(LINUX)[0].version


def test_first_build_of_a_platform_is_the_one_of_the_version_the_lock_pins() -> None:
    assert pinned_blenders(LINUX)[0].version == pinned_version()


def test_build_is_told_with_the_fields_of_the_lock_whatever_its_archive_is(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mac = {
        "archive": "blender-5.2.5-macos-arm64.dmg",
        "sha256": "3" * 64,
        "size": 346321744,
        "urls": ["https://mirror.example/blender-5.2.5-macos-arm64.dmg"],
    }
    monkeypatch.setattr(
        blender_lock, "read_lock", lambda: {"version": "5.2.5", "darwin-arm64": mac}
    )

    assert pinned_blenders("darwin-arm64") == [
        PinnedBlender(
            version="5.2.5",
            archive="blender-5.2.5-macos-arm64.dmg",
            sha256="3" * 64,
            size=346321744,
            urls=("https://mirror.example/blender-5.2.5-macos-arm64.dmg",),
        )
    ]
    assert pinned_blenders(LINUX) == []


def test_platform_of_this_machine_is_named_as_the_lock_names_platforms(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(blender_lock.sys, "platform", "darwin")
    monkeypatch.setattr(blender_lock.platform, "machine", lambda: "arm64")
    assert this_platform() == "darwin-arm64"

    monkeypatch.setattr(blender_lock.sys, "platform", "linux")
    monkeypatch.setattr(blender_lock.platform, "machine", lambda: "x86_64")
    assert this_platform() == LINUX
    assert pinned_blenders(this_platform())
