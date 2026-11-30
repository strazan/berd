import io
import lzma
import os
import sqlite3
import tarfile
import tempfile
from collections.abc import Callable
from contextlib import closing
from itertools import count
from pathlib import Path

import pytest

from berd.core.local_storage import LocalFolderStorage
from berd.core.storage import Storage
from berd.worker.kernel_caches import (
    HELD_ALREADY,
    NONE_KEPT,
    NOT_CHANGED,
    NOT_FETCHED,
    NOT_KEPT,
    Folders,
    KernelCaches,
    fingerprint,
    kept_key,
    kept_prefix,
    pack,
)

JOB_ID = "3f9a1c0b77e2"
OTHER_JOB_ID = "8d41e6a2c905"
BACKEND = "OPTIX"
CARD = "A10"
OTHER_CARD = "L40S"
OF_EARLIER_JOBS = "kernels/OPTIX.tar"
OPTIX_DATABASE = b"optix" * 1000
COMPILED_KERNEL = b"kernel" * 5000
AS_ON_MODAL = {
    "optix/optix7cache.db": OPTIX_DATABASE,
    "compute/.metadata": b"8 bytes.",
    "compute/34/0af9a99a00fd3a7b.bin": COMPILED_KERNEL,
    "compute/ac/76c39d35a7a2048f.bin": b"a smaller kernel",
}


REAL_DATABASES = Path(__file__).resolve().parent / "optix_cache_databases"
KEPT_BY_JOB_1 = REAL_DATABASES / "kept-by-job-1-optix7cache.db.xz"
LEFT_BY_JOB_2 = REAL_DATABASES / "left-by-job-2-optix7cache.db.xz"
TIME_OF_LAST_USE = "SELECT timestamp FROM cache_info"
REST_OF_THE_ENTRY = "SELECT key, optix_version, driver_version, size FROM cache_info"
THE_DRIVER_USES_IT_AGAIN = "UPDATE cache_info SET timestamp = timestamp + 600"
ANOTHER_KERNEL_OF_THE_SAME_SIZE = (
    "UPDATE cache_data SET value = zeroblob(length(value))"
)
ONE_MORE_KERNEL = "INSERT INTO cache_data VALUES ('ptx-of-another-scene', x'00')"
A_THIRD_KERNEL = "INSERT INTO cache_data VALUES ('ptx-of-a-third-scene', x'01')"
KERNEL_OF_A_NEW_DRIVER = "UPDATE cache_info SET driver_version = '621.00.01'"
NO_KERNEL_LEFT = "DELETE FROM cache_info"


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


def real_database(packed: Path) -> bytes:
    return lzma.decompress(packed.read_bytes())


def asked_of(database: Path, question: str) -> list[tuple]:
    with closing(sqlite3.connect(database)) as held:
        return held.execute(question).fetchall()


def database_after(tmp_path: Path, *statements: str) -> bytes:
    scratch = Path(tempfile.mkdtemp(dir=tmp_path))
    database = scratch / "optix7cache.db"
    database.write_bytes(real_database(KEPT_BY_JOB_1))
    with closing(sqlite3.connect(database)) as held:
        for statement in statements:
            held.execute(statement)
        held.commit()
    assert [left.name for left in scratch.iterdir()] == ["optix7cache.db"]
    return database.read_bytes()


def held_by(folders: Folders) -> dict[str, bytes]:
    return {
        f"{name}/{path.relative_to(folder).as_posix()}": path.read_bytes()
        for name, folder in folders.items()
        if folder.is_dir()
        for path in folder.rglob("*")
        if path.is_file()
    }


def caches_of(
    storage: Storage,
    folders: Folders,
    told: list[str],
    job_id: str = JOB_ID,
    card: str = CARD,
) -> KernelCaches:
    return KernelCaches(storage, job_id, BACKEND, card, folders, told.append)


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


def test_job_keeps_the_kernel_caches_of_each_card_below_itself() -> None:
    assert (
        kept_key(JOB_ID, "OPTIX", "A10")
        == "jobs/3f9a1c0b77e2/kernels-kept-OPTIX-A10.tar"
    )
    assert (
        kept_key(JOB_ID, "OPTIX", "L40S")
        == "jobs/3f9a1c0b77e2/kernels-kept-OPTIX-L40S.tar"
    )
    assert kept_prefix(JOB_ID, "OPTIX") == "jobs/3f9a1c0b77e2/kernels-kept-OPTIX-"


@pytest.mark.parametrize(
    "card",
    ["../../snapshots/a", "/etc/passwd", "A10/../../b", "..", ".", "", "A10:2", "a b"],
)
def test_no_name_of_a_card_puts_what_a_worker_kept_outside_the_folder_of_its_job(
    card: str,
) -> None:
    key = kept_key(JOB_ID, BACKEND, card)

    name = key.removeprefix(kept_prefix(JOB_ID, BACKEND))
    assert key == f"{kept_prefix(JOB_ID, BACKEND)}{name}"
    assert name.endswith(".tar")
    assert len(name) > len(".tar")
    assert "/" not in name
    assert not name.startswith(".")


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
    assert storage.written == [kept_key(JOB_ID, BACKEND, CARD)]
    assert told[0] == NONE_KEPT
    assert told[1].startswith("the kernel caches are kept in storage: 0.1 MB in ")
    assert told[2].startswith("the kernel caches are fetched from storage: 0.1 MB in ")


def test_container_of_another_job_starts_with_nothing_a_worker_kept(
    storage: CountsWrites, container: Callable[[], Folders], tmp_path: Path
) -> None:
    compiled_earlier, new, told = container(), container(), []
    compile_kernels(compiled_earlier)
    pack(compiled_earlier, tmp_path / "kernels.tar")
    storage.put_file(kept_key(JOB_ID, BACKEND, CARD), tmp_path / "kernels.tar")
    storage.put_file(OF_EARLIER_JOBS, tmp_path / "kernels.tar")
    storage.put_file(f"jobs/{OTHER_JOB_ID}/{OF_EARLIER_JOBS}", tmp_path / "kernels.tar")

    caches_of(storage, new, told, OTHER_JOB_ID).fetch()

    assert held_by(new) == {}
    assert told == [NONE_KEPT]


class SetOfBerd:
    """Stands where the kernels berd compiled stand: it unpacks its files, or has none."""

    def __init__(self, files: dict[str, bytes] | None) -> None:
        self.files = files
        self.asked = 0

    def unpack_into(self, folders: Folders) -> bool:
        self.asked += 1
        if self.files is None:
            return False
        compile_kernels(folders, self.files)
        return True


def with_the_set_of_berd(
    storage: Storage,
    folders: Folders,
    told: list[str],
    of_berd: SetOfBerd,
    card: str = CARD,
) -> KernelCaches:
    return KernelCaches(
        storage, JOB_ID, BACKEND, card, folders, told.append, compiled_by_berd=of_berd
    )


def test_container_starts_with_the_kernels_berd_compiled_and_not_with_those_of_another_job(
    storage: CountsWrites, container: Callable[[], Folders], tmp_path: Path
) -> None:
    of_a_job, new, told = container(), container(), []
    compile_kernels(of_a_job, {"optix/optix7cache.db": b"kept by a worker"})
    pack(of_a_job, tmp_path / "of-a-job.tar")
    storage.put_file(kept_key(OTHER_JOB_ID, BACKEND, CARD), tmp_path / "of-a-job.tar")
    storage.put_file(OF_EARLIER_JOBS, tmp_path / "of-a-job.tar")
    of_berd = SetOfBerd({"optix/optix7cache.db": b"compiled by berd"})

    with_the_set_of_berd(storage, new, told, of_berd).fetch()

    assert held_by(new) == {"optix/optix7cache.db": b"compiled by berd"}
    assert told == []


def test_what_a_worker_of_the_job_kept_comes_before_the_kernels_berd_compiled(
    storage: CountsWrites, container: Callable[[], Folders], tmp_path: Path
) -> None:
    of_the_job, new = container(), container()
    compile_kernels(of_the_job, {"optix/optix7cache.db": b"kept in this job"})
    pack(of_the_job, tmp_path / "of-the-job.tar")
    storage.put_file(kept_key(JOB_ID, BACKEND, CARD), tmp_path / "of-the-job.tar")
    of_berd = SetOfBerd({"optix/optix7cache.db": b"compiled by berd"})

    with_the_set_of_berd(storage, new, [], of_berd).fetch()

    assert held_by(new) == {"optix/optix7cache.db": b"kept in this job"}
    assert of_berd.asked == 0


def test_container_takes_the_set_of_its_card_and_not_what_a_worker_with_another_card_kept(
    storage: CountsWrites, container: Callable[[], Folders], tmp_path: Path
) -> None:
    of_the_other_card, new, told = container(), container(), []
    compile_kernels(of_the_other_card, {"optix/optix7cache.db": b"kept on an A10"})
    pack(of_the_other_card, tmp_path / "of-the-a10.tar")
    storage.put_file(kept_key(JOB_ID, BACKEND, CARD), tmp_path / "of-the-a10.tar")
    of_berd = SetOfBerd({"optix/optix7cache.db": b"compiled by berd for an L40S"})

    with_the_set_of_berd(storage, new, told, of_berd, OTHER_CARD).fetch()

    assert held_by(new) == {"optix/optix7cache.db": b"compiled by berd for an L40S"}
    assert of_berd.asked == 1
    assert told == []


def test_container_with_no_set_starts_with_nothing_a_worker_with_another_card_kept(
    storage: CountsWrites, container: Callable[[], Folders], tmp_path: Path
) -> None:
    of_the_other_card, new, told = container(), container(), []
    compile_kernels(of_the_other_card)
    pack(of_the_other_card, tmp_path / "of-the-a10.tar")
    storage.put_file(kept_key(JOB_ID, BACKEND, CARD), tmp_path / "of-the-a10.tar")

    caches_of(storage, new, told, card=OTHER_CARD).fetch()

    assert held_by(new) == {}
    assert told == [NONE_KEPT]


def test_each_card_of_a_job_keeps_its_own_and_the_next_container_takes_that_of_its_card(
    storage: CountsWrites, container: Callable[[], Folders]
) -> None:
    on_the_a10, on_the_l40s = container(), container()
    of_the_a10 = caches_of(storage, on_the_a10, [])
    of_the_l40s = caches_of(storage, on_the_l40s, [], card=OTHER_CARD)
    of_the_a10.fetch()
    of_the_l40s.fetch()
    compile_kernels(on_the_a10, {"optix/optix7cache.db": b"compiled on an A10"})
    compile_kernels(on_the_l40s, {"optix/optix7cache.db": b"compiled on an L40S"})
    of_the_a10.keep()
    of_the_l40s.keep()
    next_a10, next_l40s = container(), container()

    caches_of(storage, next_a10, []).fetch()
    caches_of(storage, next_l40s, [], card=OTHER_CARD).fetch()

    assert storage.written == [
        kept_key(JOB_ID, BACKEND, CARD),
        kept_key(JOB_ID, BACKEND, OTHER_CARD),
    ]
    assert held_by(next_a10) == {"optix/optix7cache.db": b"compiled on an A10"}
    assert held_by(next_l40s) == {"optix/optix7cache.db": b"compiled on an L40S"}


def test_card_whose_name_starts_with_that_of_another_takes_only_its_own(
    storage: CountsWrites, container: Callable[[], Folders], tmp_path: Path
) -> None:
    of_the_a10, on_an_a10g, told = container(), container(), []
    compile_kernels(of_the_a10)
    pack(of_the_a10, tmp_path / "of-the-a10.tar")
    storage.put_file(kept_key(JOB_ID, BACKEND, "A10"), tmp_path / "of-the-a10.tar")

    caches_of(storage, on_an_a10g, told, card="A10G").fetch()

    assert held_by(on_an_a10g) == {}
    assert told == [NONE_KEPT]


def test_container_whose_card_has_no_kernels_of_berd_starts_with_none(
    storage: CountsWrites, container: Callable[[], Folders], tmp_path: Path
) -> None:
    of_a_job, new, told = container(), container(), []
    compile_kernels(of_a_job)
    pack(of_a_job, tmp_path / "of-a-job.tar")
    storage.put_file(kept_key(OTHER_JOB_ID, BACKEND, CARD), tmp_path / "of-a-job.tar")
    storage.put_file(OF_EARLIER_JOBS, tmp_path / "of-a-job.tar")
    of_berd = SetOfBerd(None)

    with_the_set_of_berd(storage, new, told, of_berd).fetch()

    assert held_by(new) == {}
    assert of_berd.asked == 1
    assert told == []


def test_container_with_no_kernels_of_its_job_and_no_place_of_berd_says_that_the_driver_compiles(
    storage: CountsWrites, container: Callable[[], Folders]
) -> None:
    new, told = container(), []

    caches_of(storage, new, told).fetch()

    assert held_by(new) == {}
    assert told == [NONE_KEPT]


def test_container_that_holds_caches_already_asks_for_no_kernels_of_berd(
    storage: CountsWrites, container: Callable[[], Folders]
) -> None:
    holds, told = container(), []
    compile_kernels(holds)
    of_berd = SetOfBerd({"optix/optix7cache.db": b"compiled by berd"})

    with_the_set_of_berd(storage, holds, told, of_berd).fetch()

    assert held_by(holds) == AS_ON_MODAL
    assert of_berd.asked == 0
    assert told == [HELD_ALREADY]


def test_container_that_holds_caches_already_fetches_none(
    storage: CountsWrites, container: Callable[[], Folders], tmp_path: Path
) -> None:
    in_storage, warm, told = container(), container(), []
    compile_kernels(in_storage)
    pack(in_storage, tmp_path / "kernels.tar")
    storage.put_file(kept_key(JOB_ID, BACKEND, CARD), tmp_path / "kernels.tar")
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

    assert storage.written == [kept_key(JOB_ID, BACKEND, CARD)] * 2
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

    assert storage.written == [kept_key(JOB_ID, BACKEND, CARD)]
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


def test_the_two_real_databases_differ_only_in_the_time_the_driver_last_used_them(
    tmp_path: Path,
) -> None:
    first, second = tmp_path / "job-1.db", tmp_path / "job-2.db"
    first.write_bytes(real_database(KEPT_BY_JOB_1))
    second.write_bytes(real_database(LEFT_BY_JOB_2))

    differing = sum(
        one != other
        for one, other in zip(first.read_bytes(), second.read_bytes(), strict=True)
    )
    assert differing == 3
    assert asked_of(first, TIME_OF_LAST_USE) == [(1795820841,)]
    assert asked_of(second, TIME_OF_LAST_USE) == [(1795821035,)]
    assert asked_of(first, REST_OF_THE_ENTRY) == asked_of(second, REST_OF_THE_ENTRY)
    assert asked_of(first, REST_OF_THE_ENTRY) == [
        (
            "ptx-538772-keydcc054837df4df9974e264fd7063071f-sm_120-rtc1-drv620.70.06",
            "9.1.3",
            "620.70.06",
            520242,
        )
    ]


def test_database_the_driver_only_wrote_the_time_into_has_the_same_fingerprint(
    container: Callable[[], Folders],
) -> None:
    folders = container()
    compile_kernels(folders, {"optix/optix7cache.db": real_database(KEPT_BY_JOB_1)})
    after_job_1 = fingerprint(folders)
    compile_kernels(folders, {"optix/optix7cache.db": real_database(LEFT_BY_JOB_2)})

    assert fingerprint(folders) == after_job_1
    assert sorted(path.name for path in folders["optix"].iterdir()) == [
        "optix7cache.db"
    ]


def test_render_that_compiled_nothing_keeps_nothing_although_the_driver_wrote_the_time(
    storage: CountsWrites, container: Callable[[], Folders], tmp_path: Path
) -> None:
    of_job_1, told = container(), []
    compile_kernels(of_job_1, AS_ON_MODAL)
    compile_kernels(of_job_1, {"optix/optix7cache.db": real_database(KEPT_BY_JOB_1)})
    pack(of_job_1, tmp_path / "of-job-1.tar")
    storage.put_file(kept_key(JOB_ID, BACKEND, CARD), tmp_path / "of-job-1.tar")
    storage.written.clear()
    folders = container()
    caches = caches_of(storage, folders, told)

    caches.fetch()
    compile_kernels(folders, {"optix/optix7cache.db": real_database(LEFT_BY_JOB_2)})
    caches.keep()

    assert storage.written == []
    assert told[1:] == [NOT_CHANGED]


@pytest.mark.parametrize(
    "statement",
    [
        ANOTHER_KERNEL_OF_THE_SAME_SIZE,
        ONE_MORE_KERNEL,
        KERNEL_OF_A_NEW_DRIVER,
        NO_KERNEL_LEFT,
    ],
)
def test_database_that_holds_other_kernels_has_another_fingerprint(
    container: Callable[[], Folders], tmp_path: Path, statement: str
) -> None:
    folders = container()
    compile_kernels(folders, {"optix/optix7cache.db": real_database(KEPT_BY_JOB_1)})
    before = fingerprint(folders)

    changed = database_after(tmp_path, statement)
    compile_kernels(folders, {"optix/optix7cache.db": changed})

    assert fingerprint(folders) != before


def test_time_of_last_use_written_by_hand_is_no_change_either(
    container: Callable[[], Folders], tmp_path: Path
) -> None:
    folders = container()
    compile_kernels(folders, {"optix/optix7cache.db": real_database(KEPT_BY_JOB_1)})
    before = fingerprint(folders)

    used_again = database_after(tmp_path, THE_DRIVER_USES_IT_AGAIN)
    compile_kernels(folders, {"optix/optix7cache.db": used_again})

    assert used_again != real_database(KEPT_BY_JOB_1)
    assert fingerprint(folders) == before


def test_kernels_the_driver_added_in_another_order_are_no_change(
    container: Callable[[], Folders], tmp_path: Path
) -> None:
    one, other = container(), container()
    in_one_order = database_after(tmp_path, ONE_MORE_KERNEL, A_THIRD_KERNEL)
    in_the_other = database_after(tmp_path, A_THIRD_KERNEL, ONE_MORE_KERNEL)
    compile_kernels(one, {"optix/optix7cache.db": in_one_order})
    compile_kernels(other, {"optix/optix7cache.db": in_the_other})

    assert in_one_order != in_the_other
    assert fingerprint(one) == fingerprint(other)


@pytest.mark.skipif(
    os.geteuid() == 0, reason="root writes into a folder that is closed to writes"
)
def test_database_is_read_where_nothing_can_be_written_beside_it(
    container: Callable[[], Folders],
) -> None:
    job_1, job_2 = container(), container()
    compile_kernels(job_1, {"optix/optix7cache.db": real_database(KEPT_BY_JOB_1)})
    compile_kernels(job_2, {"optix/optix7cache.db": real_database(LEFT_BY_JOB_2)})
    for folders in (job_1, job_2):
        folders["optix"].chmod(0o555)

    try:
        assert fingerprint(job_1) == fingerprint(job_2)
    finally:
        for folders in (job_1, job_2):
            folders["optix"].chmod(0o755)


def test_database_that_cannot_be_read_is_compared_byte_for_byte(
    container: Callable[[], Folders],
) -> None:
    folders = container()
    broken = real_database(KEPT_BY_JOB_1)[:5000]
    compile_kernels(folders, {"optix/optix7cache.db": broken})
    before = fingerprint(folders)
    compile_kernels(folders, {"optix/optix7cache.db": broken})
    same = fingerprint(folders)
    compile_kernels(folders, {"optix/optix7cache.db": broken[:-1] + b"!"})

    assert before == same != fingerprint(folders)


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
    storage.put_file(kept_key(JOB_ID, BACKEND, CARD), archive)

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
    storage.put_file(kept_key(JOB_ID, BACKEND, CARD), broken)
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
