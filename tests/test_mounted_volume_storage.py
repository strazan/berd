import shutil
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path

import modal
import pytest
from modal._utils.async_utils import synchronizer
from modal.exception import ConflictError, InvalidError, NotFoundError
from modal.volume import _VolumeMountOptions

from berd.backends.job_process import open_job
from berd.backends.modal_app import remove_the_kernels_of_the_job
from berd.core import modal_storage, storage_setting
from berd.core.job import JobSpec, frame_key, video_key
from berd.core.local_storage import STAGING_DIRECTORY, LocalFolderStorage
from berd.core.modal_sign_in import NO_TOKEN
from berd.core.modal_storage import (
    ModalStorageError,
    ModalVolumeStorage,
    MountedVolumeStorage,
    MountOnlyStorage,
    NoLinkError,
    folder_to_mount,
    mount_folder,
    remove_folder,
    remove_staged,
    volume_to_hand_on,
    volumes_to_mount,
)
from berd.core.mount_without_links import FolderWithoutLinks, MountWithoutLinks
from berd.core.storage import (
    InvalidKeyError,
    ObjectExistsError,
    ObjectNotFoundError,
    StoredObject,
)
from berd.core.storage_setting import on_its_mount, on_its_mount_alone
from berd.worker.kernel_caches import NONE_KEPT, KernelCaches, pack
from berd.worker.render_chunk import render_chunk, scene_key
from berd.worker.stitch import stitch

COMMIT = "commit"
RELOAD = "reload"


def files_under(folder: Path) -> list[str]:
    return [
        path.relative_to(folder).as_posix()
        for path in folder.rglob("*")
        if path.is_file()
    ]


def files_in(folder: Path) -> set[str]:
    return {
        path.relative_to(folder).as_posix()
        for path in folder.rglob("*")
        if path.is_file() and STAGING_DIRECTORY not in path.parts
    }


def contents_in(folder: Path) -> set[bytes]:
    return {path.read_bytes() for path in folder.rglob("*") if path.is_file()}


def seen_outside(view: Path, committed: set[bytes], key: str) -> bytes | None:
    """What a reader outside Modal got of a file in a container, on real Modal.

    The name and the size of a file reach the outside by themselves within
    seconds. Its bytes do so only once a commit has taken them; until then a
    reader gets zeros of the full length.
    """
    file = view / key
    if not file.is_file():
        return None
    data = file.read_bytes()
    return data if data in committed else bytes(len(data))


class Container(MountedVolumeStorage):
    files_as = LocalFolderStorage

    def __init__(self, decides: ModalVolumeStorage, view: Path, volume: Path) -> None:
        super().__init__(decides, self.files_as(view))
        volume.mkdir(exist_ok=True)
        object.__setattr__(self, "view", view)
        object.__setattr__(self, "volume", volume)
        object.__setattr__(self, "known", set())
        object.__setattr__(self, "did", [])
        object.__setattr__(self, "committed", set())
        object.__setattr__(self, "outside_at_each_commit", [])
        object.__setattr__(self, "watched", [])

    def seen_outside(self, key: str) -> bytes | None:
        return seen_outside(self.view, self.committed, key)

    def _commit(self) -> None:
        self.did.append(COMMIT)
        self.outside_at_each_commit.extend(map(self.seen_outside, self.watched))
        self.committed.update(contents_in(self.view))
        present = files_in(self.view)
        for name in self.known - present:
            (self.volume / name).unlink(missing_ok=True)
        self._copy(present, self.view, self.volume)

    def _reload(self) -> None:
        self.did.append(RELOAD)
        present = files_in(self.volume)
        for name in files_in(self.view) - present:
            (self.view / name).unlink()
        self._copy(present, self.volume, self.view)

    def _copy(self, names: set[str], source: Path, destination: Path) -> None:
        for name in names:
            (destination / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source / name, destination / name)
        self.known.clear()
        self.known.update(names)


class ContainerWithoutLinks(Container, MountWithoutLinks):
    """A container whose storage follows no link on its mount, as the job process's."""

    files_as = FolderWithoutLinks


@pytest.fixture(
    params=[Container, ContainerWithoutLinks],
    ids=["follows-links", "follows-no-link"],
)
def containers(
    request: pytest.FixtureRequest, decides_here: ModalVolumeStorage, tmp_path: Path
) -> tuple[Container, Container]:
    volume = tmp_path / "volume"
    return (
        request.param(decides_here, tmp_path / "view-a", volume),
        request.param(decides_here, tmp_path / "view-b", volume),
    )


def test_every_write_is_committed_before_it_returns(
    containers: tuple[Container, Container], tmp_path: Path
) -> None:
    writer, other = containers
    source = tmp_path / "source.bin"
    source.write_bytes(b"from a file")

    writer.put("jobs/a/job.json", b"{}")
    writer.put_file("jobs/a/video/render.mp4", source)
    writer.create("jobs/a/claim", b"result")
    writer.rename("jobs/a/job.json", "jobs/a/moved.json")

    assert writer.did.count(COMMIT) == 7
    assert files_in(other.volume) == {
        "jobs/a/claim",
        "jobs/a/moved.json",
        "jobs/a/video/render.mp4",
    }


def test_frame_put_then_renamed_by_one_container_is_stored_without_a_reload(
    containers: tuple[Container, Container],
) -> None:
    worker, other = containers

    worker.put("jobs/a/incoming/frame_0001.png", b"frame")
    worker.rename("jobs/a/incoming/frame_0001.png", "jobs/a/frames/frame_0001.png")

    assert worker.did == [COMMIT, COMMIT, COMMIT]
    assert other.get("jobs/a/frames/frame_0001.png") == b"frame"


def test_list_shows_what_other_containers_committed(
    containers: tuple[Container, Container],
) -> None:
    worker, job_process = containers
    assert list(job_process.list("jobs/a/frames/")) == []

    worker.put("jobs/a/frames/frame_0001.png", b"frame")

    assert list(job_process.list("jobs/a/frames/")) == [
        StoredObject("jobs/a/frames/frame_0001.png", 5)
    ]


def test_object_the_container_does_not_have_is_looked_for_in_the_volume(
    containers: tuple[Container, Container], tmp_path: Path
) -> None:
    writer, reader = containers
    writer.put("jobs/a/job.json", b"{}")
    writer.put("jobs/a/frames/frame_0001.png", b"frame")
    destination = tmp_path / "frame.png"

    assert reader.get("jobs/a/job.json") == b"{}"
    reader.get_file("jobs/a/frames/frame_0001.png", destination)
    reader.rename("jobs/a/frames/frame_0001.png", "jobs/a/frames/frame_0002.png")

    assert destination.read_bytes() == b"frame"
    assert reader.did == [RELOAD, COMMIT]
    assert files_in(writer.volume) == {
        "jobs/a/job.json",
        "jobs/a/frames/frame_0002.png",
    }


def test_object_the_container_has_is_read_as_it_was_at_its_last_reload(
    containers: tuple[Container, Container],
) -> None:
    writer, reader = containers
    writer.put("jobs/a/job.json", b"first")
    assert reader.get("jobs/a/job.json") == b"first"

    writer.put("jobs/a/job.json", b"second")

    assert reader.get("jobs/a/job.json") == b"first"
    reader.list("jobs/a/")
    assert reader.get("jobs/a/job.json") == b"second"


def test_create_refuses_a_key_that_another_container_wrote(
    containers: tuple[Container, Container], decides_here: ModalVolumeStorage
) -> None:
    writer, other = containers
    writer.put("jobs/a/claim", b"cancel")

    with pytest.raises(ObjectExistsError):
        other.create("jobs/a/claim", b"result")

    assert other.get("jobs/a/claim") == b"cancel"
    assert decides_here.created == {}


def test_only_one_container_creates_a_key(
    containers: tuple[Container, Container], decides_here: ModalVolumeStorage
) -> None:
    first, second = containers
    second.list()

    first.create("jobs/a/claim", b"result")
    with pytest.raises(ObjectExistsError):
        second.create("jobs/a/claim", b"cancel")

    assert second.get("jobs/a/claim") == b"result"
    assert decides_here.created == {"jobs/a/claim": b"result"}


def test_container_counts_the_bytes_of_a_file_and_of_an_object_only_the_dict_holds(
    containers: tuple[Container, Container],
    decides_here: ModalVolumeStorage,
    tmp_path: Path,
) -> None:
    writer, reader = containers
    writer.put("jobs/a/frames/frame_0001.png", b"frame")
    decides_here._decide("jobs/a/claim", b"cancel")
    counts: list[int] = []

    reader.get_file("jobs/a/frames/frame_0001.png", tmp_path / "frame", counts.append)
    reader.get_file("jobs/a/claim", tmp_path / "claim", counts.append)

    assert counts == [len(b"frame"), len(b"cancel")]
    assert (tmp_path / "frame").read_bytes() == b"frame"
    assert (tmp_path / "claim").read_bytes() == b"cancel"


def test_object_created_elsewhere_is_read_before_its_file_is_in_the_volume(
    containers: tuple[Container, Container],
    decides_here: ModalVolumeStorage,
    tmp_path: Path,
) -> None:
    container, other = containers
    decides_here._decide("jobs/a/claim", b"cancel")
    destination = tmp_path / "claim"

    assert container.get("jobs/a/claim") == b"cancel"
    container.get_file("jobs/a/claim", destination)
    with pytest.raises(ObjectExistsError):
        container.create("jobs/a/claim", b"result")
    container.rename("jobs/a/claim", "jobs/a/claimed")

    assert destination.read_bytes() == b"cancel"
    assert other.get("jobs/a/claimed") == b"cancel"
    assert decides_here.created == {}
    with pytest.raises(ObjectNotFoundError):
        container.get("jobs/a/claim")


def test_key_can_be_created_again_once_its_object_was_renamed_away(
    containers: tuple[Container, Container],
) -> None:
    container, other = containers
    container.create("jobs/a/claim", b"first")
    container.rename("jobs/a/claim", "jobs/a/old-claim")

    other.create("jobs/a/claim", b"second")

    assert container.get("jobs/a/claim") == b"second"


def test_key_that_is_the_start_of_other_keys_or_below_an_object_cannot_be_written(
    containers: tuple[Container, Container],
    decides_here: ModalVolumeStorage,
    tmp_path: Path,
) -> None:
    storage, _ = containers
    source = tmp_path / "source.bin"
    source.write_bytes(b"from a file")
    storage.put("jobs/a/job.json", b"{}")
    storage.put("frame.png", b"frame")

    for key in ("jobs/a", "jobs", "jobs/a/job.json/below"):
        for write in (
            lambda key=key: storage.put(key, b"data"),
            lambda key=key: storage.put_file(key, source),
            lambda key=key: storage.create(key, b"data"),
            lambda key=key: storage.rename("frame.png", key),
        ):
            with pytest.raises(ModalStorageError, match="beside the other keys"):
                write()
        with pytest.raises(ObjectNotFoundError):
            storage.get(key)
        with pytest.raises(ObjectNotFoundError):
            storage.rename(key, "moved.bin")

    assert list(storage.list()) == [
        StoredObject("frame.png", 5),
        StoredObject("jobs/a/job.json", 2),
    ]
    assert decides_here.created == {}


def test_link_is_the_one_the_volume_gives(
    containers: tuple[Container, Container],
    decides_here: ModalVolumeStorage,
    tmp_path: Path,
) -> None:
    container, _ = containers
    decides_here.serve_links_from(LocalFolderStorage(container.volume))
    container.put("jobs/a/video/render.mp4", b"video")

    link = container.link("jobs/a/video/render.mp4", timedelta(minutes=5))

    assert link == (container.volume / "jobs/a/video/render.mp4").as_uri()


def test_commit_and_reload_are_those_of_the_volume_of_the_storage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    did = []
    monkeypatch.setattr(
        modal.Volume, "commit", lambda volume: did.append((COMMIT, volume.name))
    )
    monkeypatch.setattr(
        modal.Volume, "reload", lambda volume: did.append((RELOAD, volume.name))
    )
    storage = MountedVolumeStorage(
        ModalVolumeStorage("renders"), LocalFolderStorage(tmp_path / "mount")
    )

    storage.put("jobs/a/job.json", b"{}")
    listed = storage.list()

    assert did == [(COMMIT, "renders"), (COMMIT, "renders"), (RELOAD, "renders")]
    assert list(listed) == [StoredObject("jobs/a/job.json", 2)]


def test_storage_in_a_container_with_its_volume_mounted_works_on_the_mount(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        storage_setting, "mount_folder", lambda volume: str(tmp_path / volume)
    )
    (tmp_path / "renders").mkdir()
    renders = ModalVolumeStorage("renders")
    folder = LocalFolderStorage(tmp_path / "folder")

    mounted = on_its_mount(renders)

    assert mounted == MountWithoutLinks(renders, mounted.files)
    assert type(mounted.files) is FolderWithoutLinks
    assert mounted.files.root == tmp_path / "renders"
    assert on_its_mount(mounted) is mounted
    assert on_its_mount(ModalVolumeStorage("not-mounted")) == ModalVolumeStorage(
        "not-mounted"
    )
    assert on_its_mount(folder) is folder


def test_volume_of_a_storage_is_mounted_at_a_folder_with_its_name(
    tmp_path: Path,
) -> None:
    renders = ModalVolumeStorage("renders")

    assert mount_folder("renders") == "/mnt/modal-volume-renders"
    assert volumes_to_mount(renders) == {
        "/mnt/modal-volume-renders": modal_storage.volume_named("renders", create=False)
    }
    assert volumes_to_mount(LocalFolderStorage(tmp_path)) == {}


@dataclass
class MountedCopy:
    """The Volume as one container has it: a folder that commit and reload keep in step."""

    view: Path
    volume: Path
    did: list[str] = field(default_factory=list)
    known: set[str] = field(default_factory=set)
    committed: set[bytes] = field(default_factory=set)
    outside_at_each_commit: list[bytes | None] = field(default_factory=list)
    watched: list[str] = field(default_factory=list)

    def seen_outside(self, key: str) -> bytes | None:
        return seen_outside(self.view, self.committed, key)

    def commit(self) -> None:
        self.did.append(COMMIT)
        self.outside_at_each_commit.extend(map(self.seen_outside, self.watched))
        self.committed.update(contents_in(self.view))
        present = files_in(self.view)
        for name in self.known - present:
            (self.volume / name).unlink(missing_ok=True)
        self._copy(present, self.view, self.volume)

    def reload(self) -> None:
        self.did.append(RELOAD)
        present = files_in(self.volume)
        for name in files_in(self.view) - present:
            (self.view / name).unlink()
        self._copy(present, self.volume, self.view)

    def _copy(self, names: set[str], source: Path, destination: Path) -> None:
        for name in names:
            (destination / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source / name, destination / name)
        self.known = set(names)


def cut_off(tmp_path: Path, name: str) -> MountOnlyStorage:
    volume = tmp_path / "volume"
    volume.mkdir(exist_ok=True)
    view = tmp_path / name
    return MountOnlyStorage(MountedCopy(view, volume), LocalFolderStorage(view))


@pytest.fixture
def cut_off_containers(tmp_path: Path) -> tuple[MountOnlyStorage, MountOnlyStorage]:
    return cut_off(tmp_path, "view-a"), cut_off(tmp_path, "view-b")


def test_container_that_reaches_only_its_mount_commits_every_write(
    cut_off_containers: tuple[MountOnlyStorage, MountOnlyStorage], tmp_path: Path
) -> None:
    writer, other = cut_off_containers
    source = tmp_path / "source.bin"
    source.write_bytes(b"from a file")

    writer.put("jobs/a/job.json", b"{}")
    writer.put_file("jobs/a/video/render.mp4", source)
    writer.rename("jobs/a/job.json", "jobs/a/moved.json")
    writer.rename("jobs/a/moved.json", "jobs/a/moved.json")

    assert writer.volume.did == [COMMIT] * 5
    assert files_in(writer.volume.volume) == {
        "jobs/a/moved.json",
        "jobs/a/video/render.mp4",
    }
    assert list(other.list("jobs/a/")) == [
        StoredObject("jobs/a/moved.json", 2),
        StoredObject("jobs/a/video/render.mp4", 11),
    ]
    assert other.volume.did == [RELOAD]


def test_container_that_reaches_only_its_mount_counts_the_bytes_of_a_file(
    cut_off_containers: tuple[MountOnlyStorage, MountOnlyStorage], tmp_path: Path
) -> None:
    writer, reader = cut_off_containers
    writer.put("jobs/a/frames/frame_0001.png", b"frame")
    counts: list[int] = []

    reader.get_file("jobs/a/frames/frame_0001.png", tmp_path / "frame", counts.append)

    assert counts == [len(b"frame")]
    assert (tmp_path / "frame").read_bytes() == b"frame"


def test_container_that_reaches_only_its_mount_reloads_for_an_object_it_has_not(
    cut_off_containers: tuple[MountOnlyStorage, MountOnlyStorage], tmp_path: Path
) -> None:
    writer, reader = cut_off_containers
    writer.put("jobs/a/job.json", b"first")
    writer.put("jobs/a/frames/frame_0001.png", b"frame")
    destination = tmp_path / "frame.png"

    assert reader.get("jobs/a/job.json") == b"first"
    reader.get_file("jobs/a/frames/frame_0001.png", destination)
    writer.put("jobs/a/job.json", b"second")
    writer.put("jobs/a/cancelled", b"")
    as_it_was = reader.get("jobs/a/job.json")
    listed = [stored.key for stored in reader.list("jobs/a/")]
    reader.rename("jobs/a/frames/frame_0001.png", "jobs/a/frames/frame_0002.png")

    assert destination.read_bytes() == b"frame"
    assert as_it_was == b"first"
    assert listed == [
        "jobs/a/cancelled",
        "jobs/a/frames/frame_0001.png",
        "jobs/a/job.json",
    ]
    assert reader.get("jobs/a/job.json") == b"second"
    assert reader.volume.did == [RELOAD, RELOAD, COMMIT]
    assert "jobs/a/frames/frame_0002.png" in files_in(reader.volume.volume)


def test_object_that_is_nowhere_is_not_found_after_one_reload(
    cut_off_containers: tuple[MountOnlyStorage, MountOnlyStorage], tmp_path: Path
) -> None:
    storage, _ = cut_off_containers

    for read in (
        lambda: storage.get("jobs/a/job.json"),
        lambda: storage.get_file("jobs/a/job.json", tmp_path / "job.json"),
        lambda: storage.rename("jobs/a/job.json", "jobs/a/moved.json"),
    ):
        with pytest.raises(ObjectNotFoundError):
            read()

    assert storage.volume.did == [RELOAD, RELOAD, RELOAD]
    assert files_in(storage.volume.volume) == set()
    assert not (tmp_path / "job.json").exists()


def test_container_that_reaches_only_its_mount_creates_nothing_and_gives_no_link(
    cut_off_containers: tuple[MountOnlyStorage, MountOnlyStorage],
) -> None:
    storage, _ = cut_off_containers
    storage.put("jobs/a/video/render.mp4", b"video")

    with pytest.raises(ModalStorageError, match="decided by the Dict of the Volume"):
        storage.create("jobs/a/claim", b"cancel")
    with pytest.raises(NoLinkError, match="links are made with the Dict"):
        storage.link("jobs/a/video/render.mp4", timedelta(minutes=5))

    assert storage.volume.did == [COMMIT, COMMIT]
    assert files_in(storage.volume.volume) == {"jobs/a/video/render.mp4"}


def test_container_that_reaches_only_its_mount_refuses_what_is_not_a_key(
    cut_off_containers: tuple[MountOnlyStorage, MountOnlyStorage], tmp_path: Path
) -> None:
    storage, _ = cut_off_containers
    storage.put("jobs/a/job.json", b"{}")
    outside = "jobs/../../outside"

    for operation in (
        lambda: storage.put(outside, b"data"),
        lambda: storage.create(outside, b"data"),
        lambda: storage.put_file(outside, tmp_path / "volume" / "jobs/a/job.json"),
        lambda: storage.get(outside),
        lambda: storage.get_file(outside, tmp_path / "taken"),
        lambda: storage.rename(outside, "jobs/a/taken"),
        lambda: storage.rename("jobs/a/job.json", outside),
        lambda: storage.link(outside, timedelta(minutes=5)),
        lambda: storage.list("jobs/../"),
    ):
        with pytest.raises(InvalidKeyError):
            operation()
    with pytest.raises(ValueError, match="lifetime"):
        storage.link("jobs/a/job.json", timedelta(0))

    assert storage.volume.did == [COMMIT, COMMIT]
    assert files_in(tmp_path) == {"volume/jobs/a/job.json", "view-a/jobs/a/job.json"}


def test_container_that_reaches_only_its_mount_keeps_objects_apart_from_folders(
    cut_off_containers: tuple[MountOnlyStorage, MountOnlyStorage], tmp_path: Path
) -> None:
    storage, _ = cut_off_containers
    storage.put("jobs/a/job.json", b"{}")
    source = tmp_path / "source.bin"
    source.write_bytes(b"data")

    for write in (
        lambda: storage.put("jobs/a", b"data"),
        lambda: storage.put("jobs/a/job.json/below", b"data"),
        lambda: storage.put_file("jobs", source),
        lambda: storage.rename("jobs/a/job.json", "jobs"),
        lambda: storage.rename("jobs/a/job.json", "jobs/a/job.json/below"),
    ):
        with pytest.raises(ModalStorageError, match="beside the other keys"):
            write()

    assert storage.volume.did == [COMMIT, COMMIT]
    assert storage.get("jobs/a/job.json") == b"{}"


def test_chunk_is_rendered_and_the_job_stitched_by_containers_that_reach_only_their_mount(
    cut_off_containers: tuple[MountOnlyStorage, MountOnlyStorage],
    scene_file: Path,
    blender: Path,
    blender_version: str,
    ffmpeg: Path,
) -> None:
    worker, stitcher = cut_off_containers
    job = JobSpec(
        snapshot_id="launch-20261127",
        blender_version=blender_version,
        frame_start=1,
        frame_end=2,
        frame_rate=24,
    )
    worker.put_file(scene_key(job.snapshot_id), scene_file)
    job_id = open_job(worker, job)
    worker.volume.did.clear()

    rendered = render_chunk(worker, job_id, job.chunks()[0], blender=blender)
    stitch(stitcher, job_id, ffmpeg=ffmpeg)

    assert rendered == [1, 2]
    assert set(worker.volume.did) == set(stitcher.volume.did) == {RELOAD, COMMIT}
    assert worker.volume.did.count(COMMIT) >= 4
    assert {frame_key(job_id, 1), frame_key(job_id, 2), video_key(job_id)} <= files_in(
        worker.volume.volume
    )


KEY = "jobs/a/devices/frames_0001_0008.json"
OLD = b"what the object held before"
NEW = b"what the object holds now"


def put_file(storage: MountedVolumeStorage | MountOnlyStorage, folder: Path) -> None:
    source = folder / "source.bin"
    source.write_bytes(NEW)
    storage.put_file(KEY, source)


def rename_of_a_created_object(storage: MountedVolumeStorage, folder: Path) -> None:
    storage.through_modal._decide("jobs/a/claim", NEW)
    storage.rename("jobs/a/claim", KEY)


WRITES_OF_AN_OBJECT = {
    "put": lambda storage, folder: storage.put(KEY, NEW),
    "put_file": put_file,
    "create": lambda storage, folder: storage.create(KEY, NEW),
    "rename of an object that only the Dict holds": rename_of_a_created_object,
}


def test_file_a_container_wrote_and_has_not_committed_reads_as_zeros_outside(
    containers: tuple[Container, Container],
) -> None:
    writer, _ = containers

    writer.files.put(KEY, NEW)
    before_the_commit = writer.seen_outside(KEY)
    writer._commit()

    assert before_the_commit == bytes(len(NEW))
    assert writer.seen_outside(KEY) == NEW


@pytest.mark.parametrize("write", WRITES_OF_AN_OBJECT)
def test_reader_outside_gets_an_object_whole_or_not_at_all_while_it_is_written(
    containers: tuple[Container, Container], tmp_path: Path, write: str
) -> None:
    writer, _ = containers
    writer.watched.append(KEY)

    WRITES_OF_AN_OBJECT[write](writer, tmp_path)

    assert writer.outside_at_each_commit == [None, NEW]
    assert writer.seen_outside(KEY) == NEW


@pytest.mark.parametrize("write", ["put", "put_file"])
def test_reader_outside_gets_the_old_object_until_the_new_one_is_whole(
    containers: tuple[Container, Container],
    cut_off_containers: tuple[MountOnlyStorage, MountOnlyStorage],
    tmp_path: Path,
    write: str,
) -> None:
    for writer, mount in (
        (containers[0], containers[0]),
        (cut_off_containers[0], cut_off_containers[0].volume),
    ):
        writer.put(KEY, OLD)
        mount.outside_at_each_commit.clear()
        mount.watched.append(KEY)

        WRITES_OF_AN_OBJECT[write](writer, tmp_path)

        assert mount.outside_at_each_commit == [OLD, NEW]
        assert mount.seen_outside(KEY) == NEW


@pytest.mark.parametrize("write", ["put", "put_file"])
def test_reader_outside_gets_whole_what_a_container_that_reaches_only_its_mount_writes(
    cut_off_containers: tuple[MountOnlyStorage, MountOnlyStorage],
    tmp_path: Path,
    write: str,
) -> None:
    writer, _ = cut_off_containers
    writer.volume.watched.append(KEY)

    WRITES_OF_AN_OBJECT[write](writer, tmp_path)

    assert writer.volume.outside_at_each_commit == [None, NEW]
    assert writer.volume.seen_outside(KEY) == NEW


def test_object_without_bytes_is_committed_once(
    containers: tuple[Container, Container],
    cut_off_containers: tuple[MountOnlyStorage, MountOnlyStorage],
) -> None:
    for writer, mount in (
        (containers[0], containers[0]),
        (cut_off_containers[0], cut_off_containers[0].volume),
    ):
        mount.watched.append("jobs/a/closed")

        writer.put("jobs/a/closed", b"")

        assert mount.did == [COMMIT]
        assert mount.outside_at_each_commit == [b""]
        assert mount.seen_outside("jobs/a/closed") == b""


def three_together(job: str) -> dict[str, bytes]:
    return {
        f"jobs/{job}/devices/frames_0001_0002.json": b"{}",
        f"jobs/{job}/frames/frame_0001.png": NEW,
        f"jobs/{job}/frames/frame_0002.png": OLD,
    }


def test_objects_put_together_take_two_commits_for_all_of_them(
    containers: tuple[Container, Container],
    cut_off_containers: tuple[MountOnlyStorage, MountOnlyStorage],
) -> None:
    for writer, mount, job in (
        (containers[0], containers[0], "a"),
        (cut_off_containers[0], cut_off_containers[0].volume, "b"),
    ):
        together = three_together(job)
        mount.watched.extend(together)

        writer.put_all(together)

        assert mount.did == [COMMIT, COMMIT]
        assert mount.outside_at_each_commit == [None] * 3 + list(together.values())
        assert set(together) <= files_in(mount.volume)


def test_objects_put_together_replace_the_old_ones_only_once_they_are_whole(
    containers: tuple[Container, Container],
    cut_off_containers: tuple[MountOnlyStorage, MountOnlyStorage],
) -> None:
    for writer, mount in (
        (containers[0], containers[0]),
        (cut_off_containers[0], cut_off_containers[0].volume),
    ):
        writer.put(KEY, OLD)
        mount.outside_at_each_commit.clear()
        mount.watched.append(KEY)

        writer.put_all({KEY: NEW, "jobs/a/frames/frame_0002.png": NEW})

        assert mount.outside_at_each_commit == [OLD, NEW]


def test_objects_without_bytes_put_together_are_committed_once(
    containers: tuple[Container, Container],
    cut_off_containers: tuple[MountOnlyStorage, MountOnlyStorage],
) -> None:
    for writer, mount in (
        (containers[0], containers[0]),
        (cut_off_containers[0], cut_off_containers[0].volume),
    ):
        writer.put_all({"jobs/a/started/frames_0001_0008": b"", "jobs/a/open": b""})

        assert mount.did == [COMMIT]
        assert files_in(mount.volume) == {
            "jobs/a/started/frames_0001_0008",
            "jobs/a/open",
        }


def test_objects_put_together_beside_a_key_that_cannot_be_written_are_not_stored(
    containers: tuple[Container, Container],
    cut_off_containers: tuple[MountOnlyStorage, MountOnlyStorage],
) -> None:
    for writer, mount in (
        (containers[0], containers[0]),
        (cut_off_containers[0], cut_off_containers[0].volume),
    ):
        writer.put("jobs/a/job.json", b"{}")
        mount.did.clear()

        with pytest.raises(ModalStorageError, match="it lies below one of them"):
            writer.put_all(
                {"jobs/a/frames/frame_0001.png": NEW, "jobs/a/job.json/below": NEW}
            )

        assert mount.did == []
        assert files_in(mount.volume) == {"jobs/a/job.json"}


def test_frame_renamed_to_its_key_is_whole_outside_before_the_rename_is_committed(
    cut_off_containers: tuple[MountOnlyStorage, MountOnlyStorage],
) -> None:
    worker, _ = cut_off_containers
    frame = "jobs/a/frames/frame_0001.png"
    worker.volume.watched.append(frame)

    worker.put("jobs/a/incoming/frame_0001.png", NEW)
    worker.rename("jobs/a/incoming/frame_0001.png", frame)

    assert worker.volume.outside_at_each_commit == [None, None, NEW]


def test_container_that_may_write_below_one_folder_writes_nothing_outside_it(
    tmp_path: Path,
) -> None:
    volume = MountedCopy(tmp_path / "view", tmp_path / "volume")
    files = LocalFolderStorage(tmp_path / "view")
    files.put("jobs/b/job.json", b"of another job")
    files.put("snapshots/s/scene.blend", b"scene")
    storage = MountOnlyStorage(volume, files, writes_below="jobs/a")
    source = tmp_path / "source.bin"
    source.write_bytes(b"data")
    storage.put("jobs/a/job.json", b"{}")
    volume.did.clear()

    for write in (
        lambda: storage.put("jobs/b/job.json", b"changed"),
        lambda: storage.put("jobs/ab/job.json", b"{}"),
        lambda: storage.put("jobs/a", b"{}"),
        lambda: storage.put_file("snapshots/s/scene.blend", source),
        lambda: storage.put_all({"jobs/a/frame.png": b"a", "jobs/b/frame.png": b"b"}),
        lambda: storage.rename("jobs/a/job.json", "jobs/b/job.json"),
        lambda: storage.rename("jobs/b/job.json", "jobs/a/taken.json"),
        lambda: storage.delete("snapshots/s/scene.blend"),
    ):
        with pytest.raises(ModalStorageError, match="may write below 'jobs/a' only"):
            write()

    assert volume.did == []
    assert storage.get("jobs/b/job.json") == b"of another job"
    assert storage.get("snapshots/s/scene.blend") == b"scene"
    assert storage.get("jobs/a/job.json") == b"{}"


def test_container_with_the_folder_of_a_job_stages_its_writes_in_that_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        storage_setting, "mount_folder", lambda volume: str(tmp_path / volume)
    )
    (tmp_path / "renders" / "jobs" / "a").mkdir(parents=True)
    handed = MountedCopy(tmp_path / "renders", tmp_path / "volume")
    renders = ModalVolumeStorage("renders")
    staged = []
    handed.watched.append("jobs/a/frames/frame_0001.png")
    commit = handed.commit

    def look_then_commit() -> None:
        staged.append(sorted(files_under(tmp_path / "renders")))
        commit()

    handed.commit = look_then_commit

    alone = on_its_mount_alone(renders, handed, "jobs/a")
    alone.put("jobs/a/frames/frame_0001.png", NEW)

    assert alone == MountOnlyStorage(handed, alone.files, writes_below="jobs/a")
    assert [[name.rpartition("/")[0] for name in names] for names in staged] == [
        ["jobs/a/.staging"],
        ["jobs/a/frames"],
    ]
    assert handed.outside_at_each_commit == [None, NEW]
    with pytest.raises(ModalStorageError, match="It is not mounted there"):
        on_its_mount_alone(renders, handed, "jobs/b")


def test_container_with_the_folder_of_a_job_reads_a_snapshot_from_its_copy_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        storage_setting, "mount_folder", lambda volume: str(tmp_path / volume)
    )
    handed = MountedCopy(tmp_path / "renders", tmp_path / "volume")
    renders = ModalVolumeStorage("renders")
    in_the_job = LocalFolderStorage(tmp_path / "renders" / "jobs" / "a")
    in_the_job.put("snapshots/s/scene.blend", b"scene")
    in_the_job.put("snapshots/s/manifest.json", b"{}")
    handed.commit()

    for _ in range(2):
        alone = on_its_mount_alone(renders, handed, "jobs/a", ["snapshots"])

    assert alone.get("snapshots/s/scene.blend") == b"scene"
    assert [stored.key for stored in alone.list("snapshots/s/")] == [
        "snapshots/s/manifest.json",
        "snapshots/s/scene.blend",
    ]
    alone.get_file("snapshots/s/scene.blend", tmp_path / "fetched")
    assert (tmp_path / "fetched").read_bytes() == b"scene"
    with pytest.raises(ModalStorageError, match="may write below 'jobs/a' only"):
        alone.put("snapshots/s/scene.blend", b"changed")
    assert in_the_job.get("snapshots/s/scene.blend") == b"scene"


def test_container_with_the_folder_of_a_job_fetches_and_keeps_its_kernel_caches_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        storage_setting, "mount_folder", lambda volume: str(tmp_path / volume)
    )
    handed = MountedCopy(tmp_path / "renders", tmp_path / "volume")
    renders = ModalVolumeStorage("renders")
    compiled_earlier = {"optix": tmp_path / "earlier" / "optix"}
    compiled_earlier["optix"].mkdir(parents=True)
    (compiled_earlier["optix"] / "optix7cache.db").write_bytes(b"compiled earlier")
    pack(compiled_earlier, tmp_path / "kernels.tar")
    in_the_job = LocalFolderStorage(tmp_path / "renders" / "jobs" / "a")
    in_the_job.put_file("kernels-kept-OPTIX-A10.tar", tmp_path / "kernels.tar")
    handed.commit()
    of_the_driver = {"optix": tmp_path / "container" / "optix"}
    told = []
    alone = on_its_mount_alone(renders, handed, "jobs/a", ["snapshots"])
    caches = KernelCaches(alone, "a", "OPTIX", "A10", of_the_driver, told.append)

    caches.fetch()
    fetched = (of_the_driver["optix"] / "optix7cache.db").read_bytes()
    (of_the_driver["optix"] / "optix7cache.db").write_bytes(b"and compiled now")
    caches.keep()

    assert fetched == b"compiled earlier"
    assert [line.partition(":")[0] for line in told] == [
        "the kernel caches are fetched from storage",
        "the kernel caches are kept in storage",
    ]
    assert sorted(files_under(tmp_path / "volume")) == [
        "jobs/a/kernels-kept-OPTIX-A10.tar"
    ]
    assert (tmp_path / "volume" / "jobs/a/kernels-kept-OPTIX-A10.tar").read_bytes() != (
        tmp_path / "kernels.tar"
    ).read_bytes()


def test_container_with_the_folder_of_a_job_that_has_no_kernel_caches_compiles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        storage_setting, "mount_folder", lambda volume: str(tmp_path / volume)
    )
    (tmp_path / "renders" / "jobs" / "a").mkdir(parents=True)
    handed = MountedCopy(tmp_path / "renders", tmp_path / "volume")
    of_the_driver = {"optix": tmp_path / "container" / "optix"}
    told = []
    alone = on_its_mount_alone(
        ModalVolumeStorage("renders"), handed, "jobs/a", ["snapshots"]
    )

    KernelCaches(alone, "a", "OPTIX", "A10", of_the_driver, told.append).fetch()

    assert told == [NONE_KEPT]
    assert not of_the_driver["optix"].exists()


def test_job_process_removes_on_its_mount_the_kernel_caches_a_worker_kept(
    containers: tuple[Container, Container],
) -> None:
    worker, job_process = containers
    worker.put("jobs/a/kernels-kept-OPTIX-A10.tar", b"kept first")
    seen_while_the_job_ran = job_process.get("jobs/a/kernels-kept-OPTIX-A10.tar")
    worker.put("jobs/a/kernels-kept-OPTIX-A10.tar", b"kept last")
    worker.put("jobs/a/kernels-kept-OPTIX-L40S.tar", b"kept on another card")
    worker.put(
        "jobs/a/kernels-kept-OPTIX-T4.tar", b"of a card the job did not ask with"
    )
    worker.put("jobs/b/kernels-kept-OPTIX-A10.tar", b"of another job")
    job_process.did.clear()

    remove_the_kernels_of_the_job(job_process, "a", "OPTIX", ["A10", "L40S", "A10"])

    assert seen_while_the_job_ran == b"kept first"
    assert job_process.did == [RELOAD, COMMIT, RELOAD, COMMIT]
    assert files_in(job_process.volume) == {
        "jobs/a/kernels-kept-OPTIX-T4.tar",
        "jobs/b/kernels-kept-OPTIX-A10.tar",
    }


def test_job_process_whose_workers_kept_no_kernel_caches_only_looks(
    containers: tuple[Container, Container],
) -> None:
    worker, job_process = containers
    worker.put("kernels/OPTIX.tar", b"of an earlier job")
    job_process.did.clear()

    remove_the_kernels_of_the_job(job_process, "a", "OPTIX", ["A10"])

    assert job_process.did == [RELOAD]
    assert (job_process.volume / "kernels/OPTIX.tar").read_bytes() == (
        b"of an earlier job"
    )


def test_folder_to_mount_is_one_folder_of_the_volume_where_its_keys_lie(
    tmp_path: Path,
) -> None:
    mounts = folder_to_mount(ModalVolumeStorage("renders"), "jobs/a")

    assert {
        folder: (volume.name, synchronizer._translate_in(volume)._mount_options)
        for folder, volume in mounts.items()
    } == {
        "/mnt/modal-volume-renders/jobs/a": (
            "renders",
            _VolumeMountOptions(read_only=False, sub_path="/jobs/a"),
        ),
    }
    assert folder_to_mount(LocalFolderStorage(tmp_path), "jobs/a") == {}


class TakesRemovals:
    def __init__(self, refuses: Exception | None = None) -> None:
        self.refuses = refuses
        self.removed: list[tuple[str, bool]] = []

    def remove_file(self, path: str, recursive: bool = False) -> None:
        self.removed.append((path, recursive))
        if self.refuses:
            raise self.refuses


def test_what_was_left_aside_in_a_folder_of_a_modal_volume_is_removed_through_modal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    volume = TakesRemovals()
    monkeypatch.setattr(ModalVolumeStorage, "_volume", volume)
    renders = ModalVolumeStorage("renders")
    in_a_container = MountedVolumeStorage(
        renders, LocalFolderStorage(tmp_path / "mount")
    )
    folder = LocalFolderStorage(tmp_path / "folder")
    folder.put("jobs/c/job.json", b"{}")

    remove_staged(renders, "jobs/a")
    remove_staged(in_a_container, "jobs/b")
    remove_staged(folder, "jobs/c")

    assert volume.removed == [("jobs/a/.staging", True), ("jobs/b/.staging", True)]
    assert files_under(tmp_path) == ["folder/jobs/c/job.json"]
    with pytest.raises(InvalidKeyError):
        remove_staged(renders, "jobs/a/.staging")


@pytest.mark.parametrize(
    "nothing_there", [FileNotFoundError("No such file"), NotFoundError("Not found")]
)
def test_folder_where_nothing_was_left_aside_is_left_as_it_is(
    monkeypatch: pytest.MonkeyPatch, nothing_there: Exception
) -> None:
    volume = TakesRemovals(refuses=nothing_there)
    monkeypatch.setattr(ModalVolumeStorage, "_volume", volume)

    remove_staged(ModalVolumeStorage("renders"), "jobs/a")

    assert volume.removed == [("jobs/a/.staging", True)]


def test_removal_that_modal_refuses_is_passed_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    volume = TakesRemovals(refuses=InvalidError("The Volume is of version 1"))
    monkeypatch.setattr(ModalVolumeStorage, "_volume", volume)

    with pytest.raises(InvalidError, match="version 1"):
        remove_staged(ModalVolumeStorage("renders"), "jobs/a")


def test_folder_of_a_modal_volume_is_removed_whole_through_modal_and_of_no_other_storage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    volume = TakesRemovals()
    monkeypatch.setattr(ModalVolumeStorage, "_volume", volume)
    renders = ModalVolumeStorage("renders")
    folder = LocalFolderStorage(tmp_path / "folder")
    folder.put("jobs/c/job.json", b"{}")

    remove_folder(renders, "jobs/a")
    remove_folder(folder, "jobs/c")

    assert volume.removed == [("jobs/a", True)]
    assert files_under(tmp_path) == ["folder/jobs/c/job.json"]
    with pytest.raises(InvalidKeyError):
        remove_folder(renders, "jobs/../snapshots")


@pytest.mark.parametrize(
    "nothing_there", [FileNotFoundError("No such file"), NotFoundError("Not found")]
)
def test_folder_that_is_not_there_is_removed_already(
    monkeypatch: pytest.MonkeyPatch, nothing_there: Exception
) -> None:
    volume = TakesRemovals(refuses=nothing_there)
    monkeypatch.setattr(ModalVolumeStorage, "_volume", volume)

    remove_folder(ModalVolumeStorage("renders"), "jobs/a")

    assert volume.removed == [("jobs/a", True)]


def test_removal_of_a_folder_that_modal_refuses_is_passed_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    volume = TakesRemovals(refuses=ConflictError("The path contains a symlink parent"))
    monkeypatch.setattr(ModalVolumeStorage, "_volume", volume)

    with pytest.raises(ConflictError, match="symlink parent"):
        remove_folder(ModalVolumeStorage("renders"), "jobs/a")


def test_container_handed_its_volume_works_on_the_mount_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        storage_setting, "mount_folder", lambda volume: str(tmp_path / volume)
    )
    (tmp_path / "renders").mkdir()
    renders = ModalVolumeStorage("renders")
    folder = LocalFolderStorage(tmp_path / "folder")
    handed = MountedCopy(tmp_path / "renders", tmp_path / "volume")

    alone = on_its_mount_alone(renders, handed)

    assert alone == MountOnlyStorage(handed, alone.files)
    assert type(alone.files) is LocalFolderStorage
    assert alone.files.root == tmp_path / "renders"
    assert on_its_mount_alone(folder, handed) is folder
    assert on_its_mount_alone(folder, None) is folder


def test_worker_reads_and_lists_its_snapshot_through_the_link_berd_puts_in_its_container(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        storage_setting, "mount_folder", lambda volume: str(tmp_path / volume)
    )
    copy = tmp_path / "renders" / "jobs" / "job-a" / "snapshots" / "launch"
    copy.mkdir(parents=True)
    (copy / "scene.blend").write_bytes(b"a scene")
    handed = MountedCopy(tmp_path / "renders", tmp_path / "volume")
    handed.commit()

    worker = on_its_mount_alone(
        ModalVolumeStorage("renders"), handed, "jobs/job-a", ["snapshots"]
    )

    assert (tmp_path / "renders" / "snapshots").is_symlink()
    assert type(worker.files) is LocalFolderStorage
    assert worker.get("snapshots/launch/scene.blend") == b"a scene"
    assert [stored.key for stored in worker.list("snapshots/launch/")] == [
        "snapshots/launch/scene.blend"
    ]


def test_volume_that_is_not_mounted_or_not_handed_over_is_not_reached_another_way(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        storage_setting, "mount_folder", lambda volume: str(tmp_path / volume)
    )
    (tmp_path / "renders").mkdir()
    handed = MountedCopy(tmp_path / "renders", tmp_path / "volume")

    with pytest.raises(ModalStorageError) as not_handed:
        on_its_mount_alone(ModalVolumeStorage("renders"), None)
    with pytest.raises(ModalStorageError) as not_mounted:
        on_its_mount_alone(ModalVolumeStorage("elsewhere"), handed)

    assert str(not_handed.value) == (
        f"The Volume renders is reached here only as the folder {tmp_path / 'renders'}, "
        "through the Volume that is handed over with the call. "
        "No Volume was handed over."
    )
    assert str(not_mounted.value) == (
        f"The Volume elsewhere is reached here only as the folder "
        f"{tmp_path / 'elsewhere'}, through the Volume that is handed over with the "
        "call. It is not mounted there."
    )
    assert handed.did == []


def test_volume_to_hand_on_is_the_one_of_the_storage_looked_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    looked_up = []
    monkeypatch.setattr(
        modal.Volume, "hydrate", lambda volume: looked_up.append(volume) or volume
    )

    handed = volume_to_hand_on(ModalVolumeStorage("renders"))

    assert handed is modal_storage.volume_named("renders", create=False)
    assert looked_up == [handed]
    assert volume_to_hand_on(LocalFolderStorage(tmp_path)) is None
    assert looked_up == [handed]


def test_volume_to_hand_on_without_a_token_says_what_the_storage_needs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))

    with pytest.raises(ModalStorageError) as refused:
        volume_to_hand_on(ModalVolumeStorage("renders-without-a-token"))

    assert str(refused.value) == NO_TOKEN
