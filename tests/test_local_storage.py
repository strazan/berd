import os
import shutil
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import BinaryIO

import pytest

from berd.core import local_storage
from berd.core.local_storage import LocalFolderStorage
from berd.core.storage import (
    InvalidKeyError,
    ObjectExistsError,
    StoredObject,
)

WRITTEN = datetime(2026, 11, 25, 23, 10, tzinfo=UTC)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return tmp_path / "storage"


@pytest.fixture
def storage(root: Path) -> LocalFolderStorage:
    return LocalFolderStorage(root)


@pytest.fixture
def time_zone(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[str], None]]:
    def move_to(zone: str) -> None:
        monkeypatch.setenv("TZ", zone)
        time.tzset()

    yield move_to
    monkeypatch.undo()
    time.tzset()


def files_under(root: Path) -> list[str]:
    return sorted(
        path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()
    )


def test_an_object_is_a_file_at_its_key_under_the_root(
    storage: LocalFolderStorage, root: Path
) -> None:
    storage.put("jobs/a/job.json", b"{}")

    assert (root / "jobs" / "a" / "job.json").read_bytes() == b"{}"
    assert files_under(root) == ["jobs/a/job.json"]


def test_file_is_read_in_pieces_and_each_piece_is_counted(
    storage: LocalFolderStorage, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(local_storage, "PIECE_BYTES", 4)
    counts: list[int] = []
    storage.put("jobs/a/frames/frame_0001.png", b"ten bytes!")

    storage.get_file("jobs/a/frames/frame_0001.png", tmp_path / "frame", counts.append)

    assert counts == [4, 4, 2]
    assert (tmp_path / "frame").read_bytes() == b"ten bytes!"


def test_file_of_an_object_is_not_read_onto_itself(
    storage: LocalFolderStorage, root: Path
) -> None:
    storage.put("jobs/a/job.json", b"{}")

    with pytest.raises(shutil.SameFileError):
        storage.get_file("jobs/a/job.json", root / "jobs" / "a" / "job.json")

    assert storage.get("jobs/a/job.json") == b"{}"


def test_a_write_that_fails_midway_leaves_only_the_previous_object(
    storage: LocalFolderStorage,
    root: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "source.bin"
    source.write_bytes(b"replacement")
    storage.put("frames/0001.png", b"previous")

    def copy_part_then_fail(reader: BinaryIO, writer: BinaryIO) -> None:
        writer.write(reader.read(4))
        raise OSError("disk full")

    monkeypatch.setattr(shutil, "copyfileobj", copy_part_then_fail)

    with pytest.raises(OSError, match="disk full"):
        storage.put_file("frames/0001.png", source)

    assert storage.get("frames/0001.png") == b"previous"
    assert files_under(root) == ["frames/0001.png"]


@pytest.mark.parametrize("write", ["put", "put_file"])
def test_caller_can_act_when_the_data_is_on_disk_and_the_object_has_not_appeared(
    write: str, storage: LocalFolderStorage, root: Path, tmp_path: Path
) -> None:
    source = tmp_path / "source.bin"
    source.write_bytes(b"new")
    storage.put("jobs/a/job.json", b"old")
    seen = []

    def look() -> None:
        (staged,) = (root / ".staging").iterdir()
        seen.append((storage.get("jobs/a/job.json"), staged.read_bytes()))
        seen.append([stored.key for stored in storage.list()])

    if write == "put":
        storage.put("jobs/a/job.json", b"new", before_it_appears=look)
        storage.put("jobs/b/job.json", b"new", before_it_appears=look)
    else:
        storage.put_file("jobs/a/job.json", source, before_it_appears=look)
        storage.put_file("jobs/b/job.json", source, before_it_appears=look)

    assert seen == [
        (b"old", b"new"),
        ["jobs/a/job.json"],
        (b"new", b"new"),
        ["jobs/a/job.json"],
    ]
    assert storage.get("jobs/a/job.json") == storage.get("jobs/b/job.json") == b"new"
    assert files_under(root) == ["jobs/a/job.json", "jobs/b/job.json"]


@pytest.mark.parametrize("write", ["put", "put_file"])
def test_object_does_not_appear_when_the_caller_fails_before_it_does(
    write: str, storage: LocalFolderStorage, root: Path, tmp_path: Path
) -> None:
    source = tmp_path / "source.bin"
    source.write_bytes(b"new")
    storage.put("jobs/a/job.json", b"old")

    def fail() -> None:
        raise OSError("The connection was lost")

    for key in ("jobs/a/job.json", "jobs/b/job.json"):
        with pytest.raises(OSError, match="The connection was lost"):
            if write == "put":
                storage.put(key, b"new", before_it_appears=fail)
            else:
                storage.put_file(key, source, before_it_appears=fail)

    assert storage.get("jobs/a/job.json") == b"old"
    assert files_under(root) == ["jobs/a/job.json"]


def test_objects_put_together_do_not_appear_when_the_caller_fails_before_they_do(
    storage: LocalFolderStorage, root: Path
) -> None:
    storage.put("jobs/a/job.json", b"old")

    def fail() -> None:
        raise OSError("The connection was lost")

    with pytest.raises(OSError, match="The connection was lost"):
        storage.put_all(
            {"jobs/a/job.json": b"new", "jobs/b/job.json": b"new"},
            before_they_appear=fail,
        )

    assert storage.get("jobs/a/job.json") == b"old"
    assert files_under(root) == ["jobs/a/job.json"]


def test_objects_put_together_are_all_on_disk_when_the_caller_can_act(
    storage: LocalFolderStorage, root: Path
) -> None:
    seen = []

    storage.put_all(
        {"jobs/a/frames/1.png": b"one", "jobs/a/frames/2.png": b"two"},
        before_they_appear=lambda: seen.append(
            sorted(path.read_bytes() for path in (root / ".staging").iterdir())
        ),
    )

    assert seen == [[b"one", b"two"]]
    assert files_under(root) == ["jobs/a/frames/1.png", "jobs/a/frames/2.png"]


def test_writes_are_staged_in_the_folder_the_storage_was_given_for_it(
    root: Path, tmp_path: Path
) -> None:
    source = tmp_path / "source.bin"
    source.write_bytes(b"from a file")
    staging = root / "jobs" / "a" / ".staging"
    storage = LocalFolderStorage(root, staging)
    staged = []

    def look() -> None:
        staged.extend(path.relative_to(root).parent for path in staging.iterdir())

    storage.put("jobs/a/job.json", b"{}", before_it_appears=look)
    storage.put_file("jobs/a/video/render.mp4", source, before_it_appears=look)
    storage.create("jobs/a/claim", b"result")

    assert staged == [Path("jobs/a/.staging")] * 2
    assert [stored.key for stored in storage.list()] == [
        "jobs/a/claim",
        "jobs/a/job.json",
        "jobs/a/video/render.mp4",
    ]
    assert files_under(root) == [
        "jobs/a/claim",
        "jobs/a/job.json",
        "jobs/a/video/render.mp4",
    ]


def test_create_leaves_no_second_file_behind(
    storage: LocalFolderStorage, root: Path
) -> None:
    storage.create("jobs/a/claim", b"cancel")
    with pytest.raises(ObjectExistsError):
        storage.create("jobs/a/claim", b"job")

    assert files_under(root) == ["jobs/a/claim"]
    assert (root / "jobs" / "a" / "claim").stat().st_nlink == 1


def test_create_of_a_key_that_other_keys_start_with_fails_as_put_does(
    storage: LocalFolderStorage, root: Path
) -> None:
    storage.put("jobs/a/job.json", b"{}")

    with pytest.raises(OSError):
        storage.put("jobs/a", b"data")
    with pytest.raises(OSError):
        storage.create("jobs/a", b"data")

    assert files_under(root) == ["jobs/a/job.json"]


def test_list_skips_files_that_are_not_objects(
    storage: LocalFolderStorage, root: Path
) -> None:
    storage.put("frames/0001.png", b"frame")
    (root / ".DS_Store").write_bytes(b"")
    (root / "frames" / ".DS_Store").write_bytes(b"")
    (root / "frames" / "notes for later.txt").write_bytes(b"")

    assert list(storage.list()) == [StoredObject("frames/0001.png", 5)]


def test_list_tells_the_modification_time_of_the_file_in_utc_in_any_time_zone(
    storage: LocalFolderStorage, root: Path, time_zone: Callable[[str], None]
) -> None:
    storage.put("frames/0001.png", b"frame")
    os.utime(root / "frames" / "0001.png", (WRITTEN.timestamp(), WRITTEN.timestamp()))
    time_zone("Asia/Tokyo")

    [stored] = storage.list()

    assert stored.modified == WRITTEN
    assert stored.modified.utcoffset() == timedelta(0)


def test_an_invalid_key_writes_nothing_outside_the_root(
    storage: LocalFolderStorage, root: Path
) -> None:
    with pytest.raises(InvalidKeyError):
        storage.put("../escape.bin", b"data")

    assert files_under(root.parent) == []


def test_link_is_the_file_uri_of_the_object(
    storage: LocalFolderStorage, root: Path
) -> None:
    storage.put("jobs/a/video/final.mp4", b"video")

    link = storage.link("jobs/a/video/final.mp4", timedelta(minutes=5))

    assert link == (root / "jobs" / "a" / "video" / "final.mp4").resolve().as_uri()
