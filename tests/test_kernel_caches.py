import io
import tarfile
from collections.abc import Callable
from itertools import count
from pathlib import Path

import pytest

from blendercloud.core.local_storage import LocalFolderStorage
from blendercloud.core.storage import Storage
from blendercloud.worker.kernel_caches import (
    HELD_ALREADY,
    NONE_IN_STORAGE,
    NOT_CHANGED,
    NOT_FETCHED,
    NOT_KEPT,
    Folders,
    KernelCaches,
    fingerprint,
    kept_key,
    kernels_key,
    pack,
)

JOB_ID = "3f9a1c0b77e2"
OTHER_JOB_ID = "8d41e6a2c905"
BACKEND = "OPTIX"
OPTIX_DATABASE = b"optix" * 1000
COMPILED_KERNEL = b"kernel" * 5000
AS_ON_MODAL = {
    "optix/optix7cache.db": OPTIX_DATABASE,
    "compute/.metadata": b"8 bytes.",
    "compute/34/0af9a99a00fd3a7b.bin": COMPILED_KERNEL,
    "compute/ac/76c39d35a7a2048f.bin": b"a smaller kernel",
}


class StorageDownError(Exception):
    pass


class GoesDown(LocalFolderStorage):
    def get_file(self, key: str, destination: Path) -> None:
        raise StorageDownError

    def put_file(self, key: str, source: Path) -> None:
        raise StorageDownError


class CountsWrites(LocalFolderStorage):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.written: list[str] = []

    def put_file(self, key: str, source: Path) -> None:
        self.written.append(key)
        super().put_file(key, source)


@pytest.fixture
def storage(tmp_path: Path) -> CountsWrites:
    return CountsWrites(tmp_path / "storage")


@pytest.fixture
def container(tmp_path: Path) -> Callable[[], Folders]:
    made = count()

    def new_container() -> Folders:
        root = tmp_path / f"container-{next(made)}"
        return {"optix": root / "optix", "compute": root / "home" / "ComputeCache"}

    return new_container


def compile_kernels(folders: Folders, files: dict[str, bytes] = AS_ON_MODAL) -> None:
    for name, content in files.items():
        folder, _, below = name.partition("/")
        path = folders[folder] / below
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)


def held_by(folders: Folders) -> dict[str, bytes]:
    return {
        f"{name}/{path.relative_to(folder).as_posix()}": path.read_bytes()
        for name, folder in folders.items()
        if folder.is_dir()
        for path in folder.rglob("*")
        if path.is_file()
    }


def caches_of(
    storage: Storage, folders: Folders, told: list[str], job_id: str = JOB_ID
) -> KernelCaches:
    return KernelCaches(storage, job_id, BACKEND, folders, told.append)


def archive_of(tmp_path: Path, members: dict[str, bytes | None]) -> Path:
    archive = tmp_path / "made-by-hand.tar"
    with tarfile.open(archive, "w") as packed:
        for name, content in members.items():
            member = tarfile.TarInfo(name)
            if content is None:
                member.type, member.linkname = tarfile.SYMTYPE, "/etc/passwd"
                packed.addfile(member)
            else:
                member.size = len(content)
                packed.addfile(member, io.BytesIO(content))
    return archive


def test_kernel_caches_live_beside_the_jobs_and_a_job_keeps_its_own_below_itself() -> (
    None
):
    assert kernels_key("OPTIX") == "kernels/OPTIX.tar"
    assert kept_key(JOB_ID, "OPTIX") == "jobs/3f9a1c0b77e2/kernels-kept/OPTIX.tar"


def test_what_one_container_compiled_is_what_the_next_container_of_the_job_starts_with(
    storage: CountsWrites, container: Callable[[], Folders]
) -> None:
    first, second, told = container(), container(), []
    in_the_first = caches_of(storage, first, told)

    in_the_first.fetch()
    compile_kernels(first)
    in_the_first.keep()
    caches_of(storage, second, told).fetch()

    assert held_by(second) == AS_ON_MODAL
    assert storage.written == [kept_key(JOB_ID, BACKEND)]
    assert told[0] == NONE_IN_STORAGE
    assert told[1].startswith("the kernel caches are kept in storage: 0.0 MB in ")
    assert told[2].startswith("the kernel caches are fetched from storage: 0.0 MB in ")


def test_container_of_another_job_starts_with_the_caches_of_storage(
    storage: CountsWrites, container: Callable[[], Folders], tmp_path: Path
) -> None:
    compiled_earlier, new, told = container(), container(), []
    compile_kernels(compiled_earlier)
    pack(compiled_earlier, tmp_path / "kernels.tar")
    storage.put_file(kernels_key(BACKEND), tmp_path / "kernels.tar")

    caches_of(storage, new, told, OTHER_JOB_ID).fetch()

    assert held_by(new) == AS_ON_MODAL


def test_caches_a_worker_of_the_job_kept_come_before_those_of_storage(
    storage: CountsWrites, container: Callable[[], Folders], tmp_path: Path
) -> None:
    older, newer, new = container(), container(), container()
    compile_kernels(older, {"optix/optix7cache.db": b"older"})
    compile_kernels(newer, {"optix/optix7cache.db": b"newer"})
    pack(older, tmp_path / "older.tar")
    pack(newer, tmp_path / "newer.tar")
    storage.put_file(kernels_key(BACKEND), tmp_path / "older.tar")
    storage.put_file(kept_key(JOB_ID, BACKEND), tmp_path / "newer.tar")

    caches_of(storage, new, []).fetch()

    assert held_by(new) == {"optix/optix7cache.db": b"newer"}


def test_container_that_holds_caches_already_fetches_none(
    storage: CountsWrites, container: Callable[[], Folders], tmp_path: Path
) -> None:
    in_storage, warm, told = container(), container(), []
    compile_kernels(in_storage)
    pack(in_storage, tmp_path / "kernels.tar")
    storage.put_file(kernels_key(BACKEND), tmp_path / "kernels.tar")
    compile_kernels(warm, {"optix/optix7cache.db": b"of this container"})

    caches_of(storage, warm, told).fetch()

    assert held_by(warm) == {"optix/optix7cache.db": b"of this container"}
    assert told == [HELD_ALREADY]


def test_caches_are_kept_only_when_a_render_changed_them(
    storage: CountsWrites, container: Callable[[], Folders]
) -> None:
    folders, told = container(), []
    caches = caches_of(storage, folders, told)
    caches.fetch()

    caches.keep()
    compile_kernels(folders)
    caches.keep()
    caches.keep()
    compile_kernels(folders, {"optix/optix7cache.db": OPTIX_DATABASE[::-1]})
    caches.keep()

    assert storage.written == [kept_key(JOB_ID, BACKEND)] * 2
    kept = [line.startswith("the kernel caches are kept") for line in told[1:]]
    assert kept == [False, True, False, True]
    assert told[1] == told[3] == NOT_CHANGED


def test_caches_that_are_gone_after_a_render_are_not_kept_as_an_empty_archive(
    storage: CountsWrites, container: Callable[[], Folders]
) -> None:
    folders = container()
    compile_kernels(folders, {"optix/optix7cache.db": OPTIX_DATABASE})
    caches = caches_of(storage, folders, [])
    caches.fetch()

    (folders["optix"] / "optix7cache.db").unlink()
    caches.keep()

    assert storage.written == []


def test_chunk_that_starts_in_a_container_with_caches_keeps_none_it_did_not_change(
    storage: CountsWrites, container: Callable[[], Folders]
) -> None:
    folders = container()
    compile_kernels(folders)
    caches = caches_of(storage, folders, [])

    caches.fetch()
    caches.keep()

    assert storage.written == []


def test_kept_caches_hold_what_was_fetched_and_what_the_render_added(
    storage: CountsWrites, container: Callable[[], Folders]
) -> None:
    first, second, third = container(), container(), container()
    for_another_scene = {"compute/bc/274081ff8ee22bd2.bin": b"kernels for hair"}
    in_the_first = caches_of(storage, first, [])
    in_the_first.fetch()
    compile_kernels(first)
    in_the_first.keep()
    in_the_second = caches_of(storage, second, [])

    in_the_second.fetch()
    compile_kernels(second, for_another_scene)
    in_the_second.keep()
    caches_of(storage, third, []).fetch()

    assert held_by(third) == {**AS_ON_MODAL, **for_another_scene}


def test_lock_file_of_the_driver_is_neither_kept_nor_a_change(
    storage: CountsWrites, container: Callable[[], Folders]
) -> None:
    first, second = container(), container()
    caches = caches_of(storage, first, [])
    caches.fetch()
    compile_kernels(first, {**AS_ON_MODAL, "compute/.gclock": b""})
    caches.keep()

    compile_kernels(first, {"compute/.gclock": b"locked"})
    caches.keep()
    caches_of(storage, second, []).fetch()

    assert storage.written == [kept_key(JOB_ID, BACKEND)]
    assert held_by(second) == AS_ON_MODAL


def test_fingerprint_is_the_same_for_the_same_files_and_none_for_no_file(
    container: Callable[[], Folders],
) -> None:
    one, other, renamed, empty = container(), container(), container(), container()
    compile_kernels(one)
    compile_kernels(other)
    compile_kernels(renamed, {"compute/optix7cache.db": OPTIX_DATABASE})
    empty["optix"].mkdir(parents=True)

    assert fingerprint(one) == fingerprint(other) != fingerprint(renamed)
    assert fingerprint(renamed) != fingerprint(
        {"optix": renamed["compute"], "compute": renamed["optix"]}
    )
    assert fingerprint(empty) is None


def test_archive_puts_nothing_outside_the_folders_of_the_driver(
    storage: CountsWrites, container: Callable[[], Folders], tmp_path: Path
) -> None:
    folders, told = container(), []
    outside = folders["optix"].parent / "outside"
    archive = archive_of(
        tmp_path,
        {
            "optix/a-link": None,
            "elsewhere/kernel.bin": b"a folder the driver does not have",
            "kernel.bin": b"in no folder",
            "compute": b"a file in the place of a folder",
            "optix/../outside": b"one folder up",
            f"optix/{outside}": b"by its whole path",
            "compute/../../outside": b"two folders up",
            "optix/optix7cache.db": OPTIX_DATABASE,
        },
    )
    storage.put_file(kernels_key(BACKEND), archive)

    caches_of(storage, folders, told).fetch()

    assert held_by(folders) == {"optix/optix7cache.db": OPTIX_DATABASE}
    assert not outside.exists()
    assert sorted(path.name for path in folders["optix"].parent.iterdir()) == ["optix"]
    assert [line.partition(":")[0] for line in told] == [
        "the kernel caches are fetched from storage"
    ]


def test_archive_that_cannot_be_read_is_told_and_replaced_by_what_the_render_compiles(
    storage: CountsWrites, container: Callable[[], Folders], tmp_path: Path
) -> None:
    first, second, told = container(), container(), []
    broken = tmp_path / "broken.tar"
    broken.write_bytes(b"not a tar archive")
    storage.put_file(kernels_key(BACKEND), broken)
    caches = caches_of(storage, first, told)

    caches.fetch()
    compile_kernels(first)
    caches.keep()
    caches_of(storage, second, []).fetch()

    assert told[0].startswith(f"{NOT_FETCHED} ReadError(")
    assert held_by(second) == AS_ON_MODAL


def test_storage_that_is_down_fails_neither_the_fetch_nor_the_keep(
    tmp_path: Path, container: Callable[[], Folders]
) -> None:
    folders, told = container(), []
    caches = caches_of(GoesDown(tmp_path / "storage"), folders, told)

    caches.fetch()
    compile_kernels(folders)
    caches.keep()

    assert told == [
        f"{NOT_FETCHED} StorageDownError()",
        f"{NOT_KEPT} StorageDownError()",
    ]
    assert held_by(folders) == AS_ON_MODAL
