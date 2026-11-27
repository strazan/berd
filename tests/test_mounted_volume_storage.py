import shutil
from datetime import timedelta
from pathlib import Path

import modal
import pytest

from blendercloud.core import modal_storage, storage_setting
from blendercloud.core.local_storage import STAGING_DIRECTORY, LocalFolderStorage
from blendercloud.core.modal_storage import (
    ModalStorageError,
    ModalVolumeStorage,
    MountedVolumeStorage,
    mount_folder,
    volumes_to_mount,
)
from blendercloud.core.storage import (
    ObjectExistsError,
    ObjectNotFoundError,
    StoredObject,
)
from blendercloud.core.storage_setting import on_its_mount

COMMIT = "commit"
RELOAD = "reload"


def files_in(folder: Path) -> set[str]:
    return {
        path.relative_to(folder).as_posix()
        for path in folder.rglob("*")
        if path.is_file() and STAGING_DIRECTORY not in path.parts
    }


class Container(MountedVolumeStorage):
    def __init__(self, decides: ModalVolumeStorage, view: Path, volume: Path) -> None:
        super().__init__(decides, LocalFolderStorage(view))
        volume.mkdir(exist_ok=True)
        object.__setattr__(self, "view", view)
        object.__setattr__(self, "volume", volume)
        object.__setattr__(self, "known", set())
        object.__setattr__(self, "did", [])

    def _commit(self) -> None:
        self.did.append(COMMIT)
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


@pytest.fixture
def containers(
    decides_here: ModalVolumeStorage, tmp_path: Path
) -> tuple[Container, Container]:
    volume = tmp_path / "volume"
    return (
        Container(decides_here, tmp_path / "view-a", volume),
        Container(decides_here, tmp_path / "view-b", volume),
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

    assert writer.did.count(COMMIT) == 4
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

    assert worker.did == [COMMIT, COMMIT]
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

    assert did == [(COMMIT, "renders"), (RELOAD, "renders")]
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

    assert mounted == MountedVolumeStorage(renders, mounted.files)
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
