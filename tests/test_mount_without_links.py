import os
import shutil
import socket
import stat
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from berd.core import modal_storage
from berd.core.local_storage import LocalFolderStorage
from berd.core.modal_storage import ModalStorageError, ModalVolumeStorage
from berd.core.mount_without_links import (
    FolderWithoutLinks,
    MountWithoutLinks,
    kind_of,
)
from berd.core.storage import (
    InvalidKeyError,
    LinkInTheWayError,
    ObjectExistsError,
    ObjectNotFoundError,
)

OUTSIDE_THE_JOB = {
    "jobs/b/called/frames_0001_0004": b"a mark of job b",
    "jobs/b/frames/frame_0001.png": b"a frame of job b",
    "jobs/b/job.json": b"the job file of b",
    "jobs/b/started/frames_0001_0004": b"a start of job b",
    "jobs/b/video/render.mp4": b"the video of job b",
    "snapshots/s/scene.blend": b"a scene",
}
IN_THE_JOB = {
    "jobs/a/frames/frame_0001.png": b"a frame of job a",
    "jobs/a/job.json": b"the job file of a",
}
OUTSIDE_THE_VOLUME = {"folder/render.mp4": b"a file outside", "secret": b"a secret"}
WHERE_A_FOLDER_LINK_LEADS = [
    "../b/video",
    "../../snapshots/s",
    "{volume}/jobs/b/called",
    "{outside}/folder",
    "../b/no-such-folder",
    "frames",
]
WHERE_A_FILE_LINK_LEADS = [
    "../b/job.json",
    "{volume}/snapshots/s/scene.blend",
    "{outside}/secret",
    "no-such-file",
    "frames",
    "job.json",
]


def files_under(folder: Path) -> dict[str, bytes]:
    """Every file below a folder with what it holds, and every link with where it points."""
    found = {}
    for path in sorted(folder.rglob("*")):
        name = path.relative_to(folder).as_posix()
        if path.is_symlink():
            found[name] = f"a link to {path.readlink()}".encode()
        elif path.is_file():
            found[name] = path.read_bytes()
    return found


@pytest.fixture
def volume(tmp_path: Path) -> Path:
    """The folder a Volume is mounted at, with a job `a`, a job `b` and a snapshot."""
    root = tmp_path / "volume"
    for name, data in {**OUTSIDE_THE_JOB, **IN_THE_JOB}.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(data)
    return root


@pytest.fixture
def outside(tmp_path: Path) -> Path:
    folder = tmp_path / "outside"
    for name, data in OUTSIDE_THE_VOLUME.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(data)
    return folder


@pytest.fixture
def storage(volume: Path) -> FolderWithoutLinks:
    return FolderWithoutLinks(volume)


@pytest.fixture
def link(volume: Path, outside: Path) -> Callable[[str, str], Path]:
    """Puts a link at a name in the folder of job `a`, as something other than berd would."""

    def put(name: str, leads_to: str) -> Path:
        at = volume / "jobs" / "a" / name
        at.parent.mkdir(parents=True, exist_ok=True)
        at.symlink_to(leads_to.format(volume=volume, outside=outside))
        return at

    return put


@pytest.fixture
def untouched(volume: Path, outside: Path) -> Callable[[], None]:
    """Fails where anything outside the folder of job `a` is not as the fixtures left it."""

    def check() -> None:
        left = files_under(volume)
        assert {
            name: data for name, data in left.items() if not name.startswith("jobs/a/")
        } == OUTSIDE_THE_JOB
        assert files_under(outside) == OUTSIDE_THE_VOLUME

    return check


@pytest.fixture
def source(tmp_path: Path) -> Path:
    path = tmp_path / "source.bin"
    path.write_bytes(b"from a file")
    return path


def open_files() -> int:
    return len(list(Path("/proc/self/fd").iterdir()))


@pytest.mark.parametrize("leads_to", WHERE_A_FOLDER_LINK_LEADS)
def test_key_below_a_link_is_not_there_for_any_read(
    storage: FolderWithoutLinks,
    link: Callable[[str, str], Path],
    untouched: Callable[[], None],
    tmp_path: Path,
    leads_to: str,
) -> None:
    link("video", leads_to)
    key = "jobs/a/video/render.mp4"
    before = open_files()

    for read in (
        lambda: storage.get(key),
        lambda: storage.get_file(key, tmp_path / "fetched"),
        lambda: storage.link(key, timedelta(minutes=5)),
    ):
        with pytest.raises(ObjectNotFoundError, match="No object at 'jobs/a/video/"):
            read()

    assert not storage.holds(key)
    assert not (tmp_path / "fetched").exists()
    assert list(storage.list("jobs/a/video/")) == []
    assert list(storage.list("jobs/a/video/render")) == []
    assert [stored.key for stored in storage.list("jobs/a/")] == sorted(IN_THE_JOB)
    assert open_files() == before
    untouched()


@pytest.mark.parametrize("leads_to", WHERE_A_FILE_LINK_LEADS)
def test_key_whose_own_name_is_a_link_is_not_there_for_any_read(
    storage: FolderWithoutLinks,
    link: Callable[[str, str], Path],
    untouched: Callable[[], None],
    tmp_path: Path,
    leads_to: str,
) -> None:
    link("estimate.json", leads_to)
    key = "jobs/a/estimate.json"

    for read in (
        lambda: storage.get(key),
        lambda: storage.get_file(key, tmp_path / "fetched"),
        lambda: storage.link(key, timedelta(minutes=5)),
    ):
        with pytest.raises(ObjectNotFoundError, match="No object at 'jobs/a/estimate"):
            read()

    assert not storage.holds(key)
    assert storage.kind_at(key) == stat.S_IFLNK
    assert not (tmp_path / "fetched").exists()
    assert [stored.key for stored in storage.list("jobs/a/")] == sorted(IN_THE_JOB)
    assert list(storage.list("jobs/a/estimate.json/")) == []
    untouched()


def writes_below(
    storage: FolderWithoutLinks, folder: str, source: Path
) -> dict[str, Callable[[], object]]:
    """Every way the storage writes, moves or removes, each at a key below a folder of job `a`."""
    key = f"jobs/a/{folder}/render.mp4"
    return {
        "put": lambda: storage.put(key, b"written"),
        "put_all": lambda: storage.put_all({"jobs/a/beside": b"1", key: b"2"}),
        "put_file": lambda: storage.put_file(key, source),
        "create": lambda: storage.create(key, b"created"),
        "rename to": lambda: storage.rename("jobs/a/job.json", key),
        "rename from": lambda: storage.rename(key, "jobs/a/moved"),
        "delete": lambda: storage.delete(key),
        "put deeper": lambda: storage.put(f"jobs/a/{folder}/new/er/render.mp4", b"w"),
    }


@pytest.mark.parametrize("leads_to", WHERE_A_FOLDER_LINK_LEADS)
@pytest.mark.parametrize("write", list(writes_below(None, "", None)))
def test_write_move_and_removal_below_a_link_are_refused_and_change_nothing(
    storage: FolderWithoutLinks,
    volume: Path,
    link: Callable[[str, str], Path],
    untouched: Callable[[], None],
    source: Path,
    write: str,
    leads_to: str,
) -> None:
    link("video", leads_to)
    in_the_job = files_under(volume / "jobs" / "a")
    before = open_files()

    with pytest.raises(LinkInTheWayError, match="'jobs/a/video' is a link"):
        writes_below(storage, "video", source)[write]()

    untouched()
    in_the_job_now = files_under(volume / "jobs" / "a")
    assert in_the_job_now.pop("beside", b"1") == b"1"
    assert in_the_job_now == in_the_job
    assert not list((volume / ".staging").glob("*"))
    assert open_files() == before


@pytest.mark.parametrize(
    "key",
    [
        "jobs/a/called/frames_0001_0004",
        "jobs/a/started/frames_0001_0004",
        "jobs/a/incoming/0123456789abcdef0123456789abcdef/render.mp4",
        "jobs/a/video/render.mp4",
    ],
)
def test_no_write_of_the_job_process_lands_in_another_job_through_a_link(
    storage: FolderWithoutLinks,
    link: Callable[[str, str], Path],
    untouched: Callable[[], None],
    source: Path,
    key: str,
) -> None:
    """The four keys below a folder of the job that the job process writes, moves to or removes."""
    folder = key.split("/")[2]
    link(folder, f"../b/{'video' if folder == 'incoming' else folder}")
    storage.put("jobs/a/staged.mp4", b"the video of job a")

    for refused in (
        lambda: storage.put_all({key: b""}),
        lambda: storage.put_file(key, source),
        lambda: storage.rename("jobs/a/staged.mp4", key),
        lambda: storage.delete(key),
    ):
        with pytest.raises(LinkInTheWayError):
            refused()

    untouched()
    assert storage.get("jobs/a/staged.mp4") == b"the video of job a"


@pytest.mark.parametrize("leads_to", WHERE_A_FILE_LINK_LEADS)
@pytest.mark.parametrize("write", ["put", "put_all", "put_file", "rename"])
def test_write_onto_a_name_that_is_a_link_replaces_the_link_and_leaves_what_it_names(
    storage: FolderWithoutLinks,
    link: Callable[[str, str], Path],
    untouched: Callable[[], None],
    source: Path,
    write: str,
    leads_to: str,
) -> None:
    at = link("error.txt", leads_to)
    key = "jobs/a/error.txt"
    storage.put("jobs/a/staged", b"from a file")

    {
        "put": lambda: storage.put(key, b"from a file"),
        "put_all": lambda: storage.put_all({key: b"from a file"}),
        "put_file": lambda: storage.put_file(key, source),
        "rename": lambda: storage.rename("jobs/a/staged", key),
    }[write]()

    assert not at.is_symlink()
    assert storage.get(key) == b"from a file"
    assert storage.get("jobs/a/job.json") == IN_THE_JOB["jobs/a/job.json"]
    assert (at.parent / "frames").is_dir()
    untouched()


@pytest.mark.parametrize("leads_to", WHERE_A_FILE_LINK_LEADS)
def test_delete_of_a_name_that_is_a_link_removes_the_link_and_leaves_what_it_names(
    storage: FolderWithoutLinks,
    volume: Path,
    link: Callable[[str, str], Path],
    untouched: Callable[[], None],
    leads_to: str,
) -> None:
    link("closed", leads_to)

    storage.delete("jobs/a/closed")

    assert files_under(volume / "jobs" / "a") == {
        name.removeprefix("jobs/a/"): data for name, data in IN_THE_JOB.items()
    }
    with pytest.raises(ObjectNotFoundError):
        storage.delete("jobs/a/closed")
    untouched()


def test_create_takes_a_link_at_its_key_for_something_that_is_there(
    storage: FolderWithoutLinks,
    link: Callable[[str, str], Path],
    untouched: Callable[[], None],
) -> None:
    at = link("claim", "../b/job.json")

    with pytest.raises(ObjectExistsError, match="already an object at 'jobs/a/claim'"):
        storage.create("jobs/a/claim", b"result")

    assert at.is_symlink()
    untouched()


def test_link_below_a_folder_and_a_link_to_a_link_are_no_way_out_either(
    storage: FolderWithoutLinks,
    link: Callable[[str, str], Path],
    untouched: Callable[[], None],
) -> None:
    link("incoming/deep/er", "../../../b/video")
    link("first", "second")
    link("second", "../b/video")

    with pytest.raises(LinkInTheWayError, match="'jobs/a/incoming/deep/er' is a link"):
        storage.put("jobs/a/incoming/deep/er/render.mp4", b"written")
    with pytest.raises(LinkInTheWayError, match="'jobs/a/first' is a link"):
        storage.put("jobs/a/first/render.mp4", b"written")
    with pytest.raises(ObjectNotFoundError):
        storage.get("jobs/a/first/render.mp4")

    assert list(storage.list("jobs/a/incoming/")) == []
    untouched()


def test_folder_that_becomes_a_link_while_a_write_waits_to_appear_is_refused(
    storage: FolderWithoutLinks, volume: Path, untouched: Callable[[], None]
) -> None:
    storage.put("jobs/a/video/earlier.mp4", b"earlier")

    def becomes_a_link() -> None:
        if not (volume / "jobs/a/video").is_symlink():
            shutil.rmtree(volume / "jobs/a/video")
            (volume / "jobs/a/video").symlink_to("../b/video")

    with pytest.raises(LinkInTheWayError):
        storage.put("jobs/a/video/render.mp4", b"x", before_it_appears=becomes_a_link)
    with pytest.raises(LinkInTheWayError):
        storage.put_all(
            {"jobs/a/video/render.mp4": b"x"}, before_they_appear=becomes_a_link
        )

    untouched()
    assert not list((volume / ".staging").glob("*"))


def test_folder_that_becomes_a_link_once_it_is_held_takes_the_write_itself(
    storage: FolderWithoutLinks,
    volume: Path,
    untouched: Callable[[], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Nothing is looked at before the act: the write lands in the folder that was opened."""
    storage.put("jobs/a/video/earlier.mp4", b"earlier")
    replace = os.replace

    def becomes_a_link_first(staged: Any, name: Any, **settings: Any) -> None:
        (volume / "jobs/a/video").rename(volume / "jobs/a/was-the-video")
        (volume / "jobs/a/video").symlink_to("../b/video")
        replace(staged, name, **settings)

    monkeypatch.setattr(os, "replace", becomes_a_link_first)

    storage.put("jobs/a/video/render.mp4", b"the video of job a")

    untouched()
    assert (volume / "jobs/a/was-the-video/render.mp4").read_bytes() == (
        b"the video of job a"
    )


@pytest.mark.parametrize("write", ["put", "rename", "delete"])
def test_folder_that_becomes_a_link_while_the_folders_are_opened_is_not_gone_through(
    storage: FolderWithoutLinks,
    volume: Path,
    untouched: Callable[[], None],
    monkeypatch: pytest.MonkeyPatch,
    write: str,
) -> None:
    storage.put("jobs/a/called/frames_0001_0004", b"")
    opened = os.open

    def becomes_a_link_behind(
        path: Any, flags: int, *more: Any, **settings: Any
    ) -> int:
        if path == "a" and not (volume / "jobs/a/called").is_symlink():
            shutil.rmtree(volume / "jobs/a/called")
            (volume / "jobs/a/called").symlink_to("../b/called")
        return opened(path, flags, *more, **settings)

    monkeypatch.setattr(os, "open", becomes_a_link_behind)

    with pytest.raises(LinkInTheWayError):
        {
            "put": lambda: storage.put("jobs/a/called/frames_0005_0008", b""),
            "rename": lambda: storage.rename(
                "jobs/a/job.json", "jobs/a/called/frames_0001_0004"
            ),
            "delete": lambda: storage.delete("jobs/a/called/frames_0001_0004"),
        }[write]()

    monkeypatch.undo()
    untouched()


def test_folder_that_is_made_on_the_way_and_becomes_a_link_at_once_is_refused(
    storage: FolderWithoutLinks,
    volume: Path,
    untouched: Callable[[], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    make = os.mkdir

    def made_then_a_link(path: Any, *more: Any, **settings: Any) -> None:
        make(path, *more, **settings)
        if path == "incoming":
            (volume / "jobs/a/incoming").rmdir()
            (volume / "jobs/a/incoming").symlink_to("../b/video")

    monkeypatch.setattr(os, "mkdir", made_then_a_link)

    with pytest.raises(LinkInTheWayError, match="'jobs/a/incoming' is a link"):
        storage.put("jobs/a/incoming/0123/render.mp4", b"the video of job a")

    monkeypatch.undo()
    untouched()


def test_folder_another_writer_makes_first_is_used_as_it_is(
    storage: FolderWithoutLinks, volume: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make = os.mkdir

    def made_by_another_first(path: Any, *more: Any, **settings: Any) -> None:
        make(path, *more, **settings)
        make(path, *more, **settings)

    monkeypatch.setattr(os, "mkdir", made_by_another_first)

    storage.put("jobs/a/incoming/0123/render.mp4", b"the video of job a")

    assert storage.get("jobs/a/incoming/0123/render.mp4") == b"the video of job a"


def test_name_that_is_a_pipe_or_a_socket_is_no_object_and_no_read_waits_for_it(
    storage: FolderWithoutLinks, volume: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    os.mkfifo(volume / "jobs/a/frames/frame_0002.png")
    listens = socket.socket(socket.AF_UNIX)
    monkeypatch.chdir(volume / "jobs/a/frames")
    listens.bind("frame_0003.png")

    for key in ("jobs/a/frames/frame_0002.png", "jobs/a/frames/frame_0003.png"):
        with pytest.raises(ObjectNotFoundError):
            storage.get(key)
        with pytest.raises(ObjectNotFoundError):
            storage.delete(key)
        assert not storage.holds(key)

    listens.close()
    assert [stored.key for stored in storage.list("jobs/a/frames/")] == [
        "jobs/a/frames/frame_0001.png"
    ]


def test_what_is_at_a_key_is_told_of_the_name_itself(
    storage: FolderWithoutLinks, link: Callable[[str, str], Path], volume: Path
) -> None:
    link("to-a-file", "job.json")
    link("to-a-folder", "frames")
    held = os.open(volume / "jobs" / "a", os.O_RDONLY)

    assert storage.kind_at("jobs/a/job.json") == stat.S_IFREG
    assert storage.kind_at("jobs/a/frames") == stat.S_IFDIR
    assert storage.kind_at("jobs/a/to-a-file") == stat.S_IFLNK
    assert storage.kind_at("jobs/a/to-a-folder") == stat.S_IFLNK
    assert storage.kind_at("jobs/a/nothing") is None
    assert storage.kind_at("jobs/a/no-folder/nothing") is None
    assert kind_of("to-a-folder", held) == stat.S_IFLNK
    assert kind_of("nothing", held) is None
    os.close(held)
    with pytest.raises(NotADirectoryError):
        storage.kind_at("jobs/a/job.json/below")
    with pytest.raises(LinkInTheWayError):
        storage.kind_at("jobs/a/to-a-folder/frame_0001.png")
    assert storage.holds("jobs/a/job.json")
    assert not storage.holds("jobs/a/frames")
    assert not storage.holds("jobs/a/job.json/below")


def test_error_other_than_nothing_there_is_passed_on(
    storage: FolderWithoutLinks, volume: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened = os.open

    def refuses(path: Any, flags: int, *more: Any, **settings: Any) -> int:
        if path in ("job.json", "frames"):
            raise PermissionError(13, "Permission denied")
        return opened(path, flags, *more, **settings)

    monkeypatch.setattr(os, "open", refuses)

    with pytest.raises(PermissionError):
        storage.get("jobs/a/job.json")
    with pytest.raises(PermissionError):
        storage.get("jobs/a/frames/frame_0001.png")
    with pytest.raises(PermissionError):
        storage.list("jobs/a/")


def test_folder_that_is_gone_when_the_listing_comes_to_it_is_passed_over(
    storage: FolderWithoutLinks, volume: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened = os.open

    def gone_meanwhile(path: Any, flags: int, *more: Any, **settings: Any) -> int:
        if path == "frames":
            shutil.rmtree(volume / "jobs/a/frames")
        return opened(path, flags, *more, **settings)

    monkeypatch.setattr(os, "open", gone_meanwhile)

    assert [stored.key for stored in storage.list("jobs/a/")] == ["jobs/a/job.json"]


def test_folder_that_becomes_a_link_when_the_listing_comes_to_it_is_passed_over(
    storage: FolderWithoutLinks,
    volume: Path,
    untouched: Callable[[], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opened = os.open

    def becomes_a_link(path: Any, flags: int, *more: Any, **settings: Any) -> int:
        if path == "frames" and not (volume / "jobs/a/frames").is_symlink():
            shutil.rmtree(volume / "jobs/a/frames")
            (volume / "jobs/a/frames").symlink_to("../b/frames")
        return opened(path, flags, *more, **settings)

    monkeypatch.setattr(os, "open", becomes_a_link)

    assert [stored.key for stored in storage.list("jobs/a/")] == ["jobs/a/job.json"]
    monkeypatch.undo()
    untouched()


def test_move_of_a_name_that_is_a_link_moves_nothing(
    storage: FolderWithoutLinks,
    volume: Path,
    link: Callable[[str, str], Path],
    untouched: Callable[[], None],
) -> None:
    at = link("incoming/0123/render.mp4", "../../../b/video/render.mp4")

    with pytest.raises(ObjectNotFoundError, match="No object at 'jobs/a/incoming/"):
        storage.rename("jobs/a/incoming/0123/render.mp4", "jobs/a/video/render.mp4")

    assert at.is_symlink()
    assert not (volume / "jobs/a/video").exists()
    untouched()


def test_key_below_a_file_or_in_a_folder_that_is_not_there_is_no_object_to_move_or_remove(
    storage: FolderWithoutLinks,
) -> None:
    for key in ("jobs/a/job.json/below", "jobs/a/no-folder/render.mp4"):
        with pytest.raises(ObjectNotFoundError):
            storage.delete(key)
        with pytest.raises(ObjectNotFoundError):
            storage.rename(key, "jobs/a/moved")

    assert storage.get("jobs/a/job.json") == IN_THE_JOB["jobs/a/job.json"]


def test_name_that_is_no_key_is_refused_before_anything_is_staged_or_the_caller_acts(
    storage: FolderWithoutLinks, volume: Path, source: Path
) -> None:
    acted = []

    for write in (
        lambda: storage.put(
            "jobs/a/../b/job.json", b"x", before_it_appears=acted.append
        ),
        lambda: storage.put_file("../escape", source, before_it_appears=acted.append),
        lambda: storage.put_all(
            {"jobs/a/beside": b"1", "jobs/a/.hidden": b"2"},
            before_they_appear=lambda: acted.append("all"),
        ),
        lambda: storage.create("/jobs/a/claim", b"result"),
    ):
        with pytest.raises(InvalidKeyError):
            write()

    assert acted == []
    assert not (volume / ".staging").exists()
    assert files_under(volume / "jobs" / "a") == {
        name.removeprefix("jobs/a/"): data for name, data in IN_THE_JOB.items()
    }


def test_every_way_into_the_folder_storage_is_one_that_follows_no_link() -> None:
    """A method the folder storage gains later is to be looked at here before it is used on a mount."""
    through_the_staged_write = {"put", "put_file"}
    public = {
        name
        for name, value in vars(LocalFolderStorage).items()
        if callable(value) and not name.startswith("_")
    }

    assert public - set(vars(FolderWithoutLinks)) == through_the_staged_write
    assert "_staged_write" in vars(FolderWithoutLinks)
    assert not {"_path", "_existing_path"} & set(vars(FolderWithoutLinks))


class Decides(ModalVolumeStorage):
    def __init__(self) -> None:
        super().__init__("renders")
        object.__setattr__(self, "created", {})

    def _decide(self, key: str, data: bytes) -> bool:
        return self.created.setdefault(key, data) is data

    def _created(self, key: str) -> bytes:
        if key not in self.created:
            raise ObjectNotFoundError(f"No object at {key!r}")
        return self.created[key]

    def _forget(self, key: str) -> None:
        self.created.pop(key, None)


@pytest.fixture
def did(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    done: list[str] = []
    monkeypatch.setattr(modal_storage, "commit", lambda volume: done.append("commit"))
    monkeypatch.setattr(modal_storage, "reload", lambda volume: done.append("reload"))
    return done


@pytest.fixture
def mount(storage: FolderWithoutLinks, did: list[str]) -> MountWithoutLinks:
    return MountWithoutLinks(Decides(), storage)


@pytest.mark.parametrize("write", list(writes_below(None, "", None)))
def test_mount_refuses_a_write_below_a_link_and_commits_nothing(
    mount: MountWithoutLinks,
    did: list[str],
    link: Callable[[str, str], Path],
    untouched: Callable[[], None],
    source: Path,
    write: str,
) -> None:
    link("video", "../b/video")

    if write == "rename from":
        with pytest.raises(ObjectNotFoundError):
            writes_below(mount, "video", source)[write]()
    else:
        with pytest.raises(LinkInTheWayError, match="'jobs/a/video' is a link"):
            writes_below(mount, "video", source)[write]()

    assert "commit" not in did
    assert mount.through_modal.created == {}
    untouched()


def test_mount_reads_nothing_through_a_link_and_lists_nothing_behind_one(
    mount: MountWithoutLinks,
    link: Callable[[str, str], Path],
    untouched: Callable[[], None],
    tmp_path: Path,
) -> None:
    link("video", "../b/video")
    link("frames/frame_0002.png", "../../b/frames/frame_0001.png")
    link("claim", "../b/job.json")
    mount.through_modal.created["jobs/a/claim"] = b"result"

    for key in ("jobs/a/video/render.mp4", "jobs/a/frames/frame_0002.png"):
        with pytest.raises(ObjectNotFoundError):
            mount.get(key)
        with pytest.raises(ObjectNotFoundError):
            mount.get_file(key, tmp_path / "fetched")

    assert mount.get("jobs/a/claim") == b"result"
    assert [stored.key for stored in mount.list("jobs/a/")] == sorted(IN_THE_JOB)
    assert list(mount.list("jobs/a/video/")) == []
    untouched()


def test_mount_writes_onto_a_name_that_is_a_link_and_leaves_what_it_names(
    mount: MountWithoutLinks,
    link: Callable[[str, str], Path],
    untouched: Callable[[], None],
    source: Path,
) -> None:
    for name in ("error.txt", "closed", "claim", "estimate.json", "video.mp4"):
        link(name, "../b/job.json")
    mount.put("jobs/a/staged", b"staged")

    mount.put("jobs/a/error.txt", b"an error")
    mount.put_all({"jobs/a/closed": b""})
    mount.create("jobs/a/claim", b"result")
    mount.put_file("jobs/a/estimate.json", source)
    mount.rename("jobs/a/staged", "jobs/a/video.mp4")

    assert mount.get("jobs/a/error.txt") == b"an error"
    assert mount.get("jobs/a/closed") == b""
    assert mount.get("jobs/a/claim") == b"result"
    assert mount.get("jobs/a/estimate.json") == b"from a file"
    assert mount.get("jobs/a/video.mp4") == b"staged"
    with pytest.raises(ObjectExistsError):
        mount.create("jobs/a/claim", b"cancel")
    untouched()


def test_mount_removes_a_link_at_a_key_itself_and_says_no_object_was_there(
    mount: MountWithoutLinks,
    did: list[str],
    volume: Path,
    link: Callable[[str, str], Path],
    untouched: Callable[[], None],
) -> None:
    at = link("started/frames_0001_0004", "../../b/started/frames_0001_0004")
    did.clear()

    with pytest.raises(ObjectNotFoundError):
        mount.delete("jobs/a/started/frames_0001_0004")

    assert not at.is_symlink()
    assert did.count("commit") == 1
    with pytest.raises(ObjectNotFoundError):
        mount.delete("jobs/a/job.json/below")
    mount.delete("jobs/a/job.json")
    assert not (volume / "jobs/a/job.json").exists()
    untouched()


def test_mount_tells_a_key_among_folders_and_a_key_below_a_file_as_the_other_mount_does(
    mount: MountWithoutLinks, link: Callable[[str, str], Path]
) -> None:
    link("to-a-folder", "frames")

    with pytest.raises(ModalStorageError, match="it is the start of some of them"):
        mount.put("jobs/a/frames", b"data")
    with pytest.raises(ModalStorageError, match="it lies below one of them"):
        mount.put("jobs/a/job.json/below", b"data")

    mount.put("jobs/a/to-a-folder", b"data")
    assert mount.get("jobs/a/to-a-folder") == b"data"
    assert mount.get("jobs/a/frames/frame_0001.png") == b"a frame of job a"


def test_mount_reloads_for_an_object_it_does_not_hold_and_not_for_one_it_holds(
    mount: MountWithoutLinks, did: list[str]
) -> None:
    assert mount.get("jobs/a/job.json") == b"the job file of a"
    assert did == []

    with pytest.raises(ObjectNotFoundError):
        mount.get("jobs/a/not-there")

    assert did == ["reload"]
