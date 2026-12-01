import os
import shutil
import stat
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, BinaryIO

import pytest

from berd.core import local_storage
from berd.core.local_storage import LocalFolderStorage
from berd.core.mount_without_links import FolderWithoutLinks
from berd.core.storage import (
    InvalidKeyError,
    ObjectExistsError,
    StoredObject,
    is_valid_key,
)

WRITTEN = datetime(2026, 11, 25, 23, 10, tzinfo=UTC)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return tmp_path / "storage"


@pytest.fixture(
    params=[LocalFolderStorage, FolderWithoutLinks],
    ids=["follows-links", "follows-no-link"],
)
def kind(request: pytest.FixtureRequest) -> type[LocalFolderStorage]:
    """The folder storage, and the one of the job process on Modal that follows no link."""
    return request.param


@pytest.fixture
def storage(kind: type[LocalFolderStorage], root: Path) -> LocalFolderStorage:
    return kind(root)


@pytest.fixture
def follows_links(root: Path) -> LocalFolderStorage:
    return LocalFolderStorage(root)


@pytest.fixture
def follows_no_link(root: Path) -> FolderWithoutLinks:
    return FolderWithoutLinks(root)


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
    kind: type[LocalFolderStorage], root: Path, tmp_path: Path
) -> None:
    source = tmp_path / "source.bin"
    source.write_bytes(b"from a file")
    staging = root / "jobs" / "a" / ".staging"
    storage = kind(root, staging)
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


def test_storage_whose_writes_are_staged_elsewhere_makes_its_own_folder_at_the_first_write(
    kind: type[LocalFolderStorage], root: Path, tmp_path: Path
) -> None:
    storage = kind(root, tmp_path / "staged-elsewhere")

    storage.put("job.json", b"{}")
    storage.put_all({"jobs/a/job.json": b"{}"})

    assert files_under(root) == ["job.json", "jobs/a/job.json"]
    assert files_under(tmp_path / "staged-elsewhere") == []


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


def listed_with_a_path_for_every_file(root: Path, prefix: str) -> list[tuple]:
    """What `list` gave while it made a path for every file and took the key from that path."""
    objects = []
    for directory, _, names in (root / prefix.rpartition("/")[0]).walk():
        for name in names:
            path = directory / name
            key = path.relative_to(root).as_posix()
            if not (is_valid_key(key) and key.startswith(prefix)):
                continue
            try:
                status = path.stat()
            except FileNotFoundError:
                continue
            if stat.S_ISREG(status.st_mode):
                modified = datetime.fromtimestamp(status.st_mtime, UTC)
                objects.append((key, status.st_size, modified))
    return sorted(objects)


def as_listed(storage: LocalFolderStorage, prefix: str) -> list[tuple]:
    return [
        (stored.key, stored.size, stored.modified) for stored in storage.list(prefix)
    ]


@pytest.fixture
def tree(storage: LocalFolderStorage, root: Path, tmp_path: Path) -> Path:
    """A storage folder with objects, files that are no objects, and links.

    Gives the folder outside the storage that some of the links point into.
    Every file has a size and a time of its own.
    """
    outside = tmp_path / "outside the storage"
    (outside / "frames").mkdir(parents=True)
    files = {
        root / "top.json": 3,
        root / "jobs/a/job.json": 5,
        root / "jobs/a/frames/0001.png": 7,
        root / "jobs/a/frames/0002.png": 11,
        root / "jobs/a/frames/0010.png": 13,
        root / "jobs/ab/job.json": 17,
        root / "jobs/b/frames/deep/er/still/0001.png": 19,
        root / "jobs/a/frames/.hidden.png": 23,
        root / "jobs/a/frames/ends with a dot.": 29,
        root / "jobs/a/frames/with a space.png": 31,
        root / "jobs/a/frames/bild-\u00e5.png": 37,
        root / "jobs/a/.staging/0f3a": 41,
        root / "jobs/a/not a key/0001.png": 43,
        root / ".staging/half-written": 47,
        outside / "secret.png": 53,
        outside / "frames/0001.png": 59,
    }
    for number, (path, size) in enumerate(files.items()):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
        written = WRITTEN.timestamp() + 60 * number + 0.25
        os.utime(path, (written, written))
    (root / "jobs/a/empty").mkdir()
    (root / "jobs/a/frames/0003.png").symlink_to(root / "jobs/a/frames/0001.png")
    (root / "jobs/a/frames/0004.png").symlink_to(outside / "secret.png")
    (root / "jobs/a/frames/0005.png").symlink_to(outside / "no such file")
    (root / "jobs/a/frames/0006.png").hardlink_to(root / "jobs/a/job.json")
    (root / "jobs/a/frames/0007.png").symlink_to(root / "jobs/a/empty")
    (root / "jobs/a/inside").symlink_to(root / "jobs/b", target_is_directory=True)
    (root / "jobs/a/elsewhere").symlink_to(outside, target_is_directory=True)
    return outside


EVERY_PREFIX = [
    "",
    "t",
    "top.json",
    "jobs",
    "jobs/",
    "jobs/a",
    "jobs/a/",
    "jobs/a/job.json",
    "jobs/a/frames",
    "jobs/a/frames/",
    "jobs/a/frames/000",
    "jobs/a/frames/0001.",
    "jobs/a/frames/001",
    "jobs/a/empty/",
    "jobs/a/inside/",
    "jobs/a/inside/frames/deep/",
    "jobs/a/elsewhere/",
    "jobs/a/elsewhere/frames/",
    "jobs/ab/",
    "jobs/b/frames/deep/er/",
    "jobs/c/",
    "jobs/a/job.json/",
    "videos",
]
MINUTES = [WRITTEN + timedelta(minutes=number, seconds=0.25) for number in range(16)]
THE_WHOLE_TREE = [
    ("jobs/a/frames/0001.png", 7, MINUTES[2]),
    ("jobs/a/frames/0002.png", 11, MINUTES[3]),
    ("jobs/a/frames/0003.png", 7, MINUTES[2]),
    ("jobs/a/frames/0004.png", 53, MINUTES[14]),
    ("jobs/a/frames/0006.png", 5, MINUTES[1]),
    ("jobs/a/frames/0010.png", 13, MINUTES[4]),
    ("jobs/a/job.json", 5, MINUTES[1]),
    ("jobs/ab/job.json", 17, MINUTES[5]),
    ("jobs/b/frames/deep/er/still/0001.png", 19, MINUTES[6]),
    ("top.json", 3, MINUTES[0]),
]


BEHIND_A_LINK = ("jobs/a/frames/0003.png", "jobs/a/frames/0004.png")


def test_list_of_a_tree_is_these_keys_in_this_order_with_these_sizes_and_times(
    storage: LocalFolderStorage, tree: Path
) -> None:
    whole = [
        listed
        for listed in THE_WHOLE_TREE
        if listed[0] not in BEHIND_A_LINK or type(storage) is LocalFolderStorage
    ]
    in_the_job = [listed for listed in whole if listed[0].startswith("jobs/a/")]
    frames = [listed for listed in whole if listed[0].startswith("jobs/a/frames/000")]

    assert len(whole) == (10 if type(storage) is LocalFolderStorage else 8)
    assert as_listed(storage, "") == whole
    assert as_listed(storage, "jobs/a/frames/000") == frames
    assert as_listed(storage, "jobs/a") == [*in_the_job, THE_WHOLE_TREE[7]]
    assert as_listed(storage, "jobs/a/") == in_the_job
    assert as_listed(storage, "jobs/b/frames/deep/er/") == [THE_WHOLE_TREE[8]]
    assert (
        as_listed(storage, "t") == as_listed(storage, "top.json") == [THE_WHOLE_TREE[9]]
    )
    for nothing_there in ("jobs/a/empty/", "jobs/c/", "jobs/a/job.json/", "videos"):
        assert as_listed(storage, nothing_there) == []


@pytest.mark.parametrize("prefix", EVERY_PREFIX)
def test_list_gives_what_it_gave_with_a_path_for_every_file(
    storage: LocalFolderStorage, root: Path, tree: Path, prefix: str
) -> None:
    """The storage that follows no link is held to the same listing, of the tree without its links."""
    listed = as_listed(storage, prefix)

    if type(storage) is FolderWithoutLinks:
        for path in sorted(root.rglob("*")):
            if path.is_symlink():
                path.unlink()
    assert listed == listed_with_a_path_for_every_file(root.resolve(), prefix)


def test_list_of_a_folder_that_is_not_there_is_empty(
    kind: type[LocalFolderStorage], tmp_path: Path
) -> None:
    storage = kind(tmp_path / "no such folder")

    assert [as_listed(storage, prefix) for prefix in EVERY_PREFIX] == [[]] * len(
        EVERY_PREFIX
    )
    assert not (tmp_path / "no such folder").exists()


def test_list_follows_a_link_to_a_file_and_no_link_to_a_folder_below_where_it_starts(
    follows_links: LocalFolderStorage, tree: Path
) -> None:
    """What links do to a listing, and did before: none of it is a check of where a link points.

    A link to a file is listed as that file, with its size and time, also when
    the file is outside the storage. A link to a folder is passed over where
    the listing comes to it from above, so nothing behind it is listed. Only a
    prefix that names the link itself lists what is behind it, under the keys
    of the link.
    """
    storage = follows_links
    keys = [key for key, _, _ in as_listed(storage, "")]

    assert ("jobs/a/frames/0003.png", 7, MINUTES[2]) in as_listed(storage, "")
    assert ("jobs/a/frames/0004.png", 53, MINUTES[14]) in as_listed(storage, "")
    assert "jobs/a/frames/0005.png" not in keys
    assert "jobs/a/frames/0007.png" not in keys
    assert not [key for key in keys if key.startswith("jobs/a/inside")]
    assert not [key for key in keys if key.startswith("jobs/a/elsewhere")]
    assert as_listed(storage, "jobs/a/inside/") == [
        ("jobs/a/inside/frames/deep/er/still/0001.png", 19, MINUTES[6])
    ]
    assert as_listed(storage, "jobs/a/elsewhere/") == [
        ("jobs/a/elsewhere/frames/0001.png", 59, MINUTES[15]),
        ("jobs/a/elsewhere/secret.png", 53, MINUTES[14]),
    ]


def test_list_that_follows_no_link_passes_over_every_link_and_what_is_behind_it(
    follows_no_link: FolderWithoutLinks, root: Path, tree: Path
) -> None:
    """The hard link stays: it is the file itself, and a name of it lies in the storage."""
    storage = follows_no_link
    keys = [key for key, _, _ in as_listed(storage, "")]
    (root / "jobs/a/frames/0008.png").symlink_to(root / "jobs/a/frames/0008.png")

    assert not [key for key in keys if key in BEHIND_A_LINK]
    assert not [key for key in keys if key.startswith("jobs/a/inside")]
    assert not [key for key in keys if key.startswith("jobs/a/elsewhere")]
    assert ("jobs/a/frames/0006.png", 5, MINUTES[1]) in as_listed(storage, "")
    for behind_a_link in (
        "jobs/a/inside/",
        "jobs/a/inside/frames/deep/",
        "jobs/a/elsewhere/",
        "jobs/a/elsewhere/frames/",
        "jobs/a/frames/0003.png",
        "jobs/a/frames/0007.png/",
    ):
        assert as_listed(storage, behind_a_link) == []
    assert [key for key, _, _ in as_listed(storage, "jobs/a/frames/000")] == [
        "jobs/a/frames/0001.png",
        "jobs/a/frames/0002.png",
        "jobs/a/frames/0006.png",
    ]


def test_list_fails_on_a_link_that_leads_to_itself_only_where_its_name_is_a_key(
    follows_links: LocalFolderStorage, root: Path
) -> None:
    storage = follows_links
    storage.put("frames/0001.png", b"frame")
    (root / "frames" / ".round and round").symlink_to(root / "frames/.round and round")

    assert [stored.key for stored in storage.list()] == ["frames/0001.png"]

    (root / "frames" / "0002.png").symlink_to(root / "frames" / "0002.png")
    with pytest.raises(OSError, match="Too many levels of symbolic links"):
        storage.list()


def test_list_passes_over_a_file_that_is_gone_by_the_time_it_is_looked_at(
    storage: LocalFolderStorage, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage.put("frames/0001.png", b"frame")
    storage.put("frames/0002.png", b"frame")
    looked_at = os.stat

    def gone_meanwhile(path: Any, *arguments: Any, **settings: Any) -> os.stat_result:
        if os.fspath(path).endswith("0001.png"):
            (root / "frames" / "0001.png").unlink(missing_ok=True)
        return looked_at(path, *arguments, **settings)

    monkeypatch.setattr(os, "stat", gone_meanwhile)

    assert [stored.key for stored in storage.list()] == ["frames/0002.png"]


def test_list_looks_at_no_file_whose_name_is_no_key_or_is_outside_the_prefix(
    storage: LocalFolderStorage, root: Path, tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    looked_at: list[str] = []
    stat_of = os.stat

    def seen(path: Any, *arguments: Any, **settings: Any) -> os.stat_result:
        if settings.get("follow_symlinks", True) and not arguments:
            looked_at.append(Path(path).relative_to(root.resolve()).as_posix())
        elif "dir_fd" in settings and Path(path).suffix:
            looked_at.append(f"jobs/a/frames/{path}")
        return stat_of(path, *arguments, **settings)

    monkeypatch.setattr(os, "stat", seen)

    storage.list("jobs/a/frames/000")

    assert sorted(looked_at) == [
        f"jobs/a/frames/000{number}.png" for number in range(1, 8)
    ]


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
