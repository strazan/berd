import threading
import time
import urllib.request
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from berd.core.storage import (
    InvalidKeyError,
    ObjectExistsError,
    ObjectNotFoundError,
    Storage,
    StoredObject,
    validate_key,
    validate_prefix,
)

LINK_LIFETIME = timedelta(minutes=5)
CLOCK_TOLERANCE = timedelta(seconds=2)
CREATE_ROUNDS = 40


class Stopped(Exception):
    pass


@pytest.fixture
def storage(each_storage: Storage) -> Storage:
    return each_storage


@pytest.fixture
def source(tmp_path: Path) -> Path:
    path = tmp_path / "source.bin"
    path.write_bytes(b"from a file")
    return path


def keys(objects: Sequence[StoredObject]) -> list[str]:
    return [stored.key for stored in objects]


def put_directly(storage: Storage, key: str, data: bytes) -> None:
    storage.put(key, data)


def put_then_rename(storage: Storage, key: str, data: bytes) -> None:
    storage.put(f"incoming/{key}", data)
    storage.rename(f"incoming/{key}", key)


def test_get_returns_what_put_stored(storage: Storage) -> None:
    storage.put("jobs/a/job.json", b"{}")

    assert storage.get("jobs/a/job.json") == b"{}"


def test_put_replaces_an_existing_object(storage: Storage) -> None:
    storage.put("jobs/a/job.json", b"first")

    storage.put("jobs/a/job.json", b"second")

    assert storage.get("jobs/a/job.json") == b"second"


def test_put_all_stores_every_object_and_replaces_those_that_were_there(
    storage: Storage,
) -> None:
    storage.put("jobs/a/frames/0002.png", b"an earlier try")
    together = {
        "jobs/a/devices/frames_0001_0002.json": b"{}",
        "jobs/a/frames/0001.png": b"one",
        "jobs/a/frames/0002.png": b"two",
        "jobs/a/started/frames_0001_0002": b"",
    }

    storage.put_all(together)

    assert {key: storage.get(key) for key in keys(storage.list())} == together


def test_put_all_with_one_key_that_is_none_stores_nothing(storage: Storage) -> None:
    with pytest.raises(InvalidKeyError):
        storage.put_all({"jobs/a/frames/0001.png": b"one", "../escape.bin": b"two"})

    assert list(storage.list()) == []


def test_put_all_of_no_object_stores_nothing(storage: Storage) -> None:
    storage.put_all({})

    assert list(storage.list()) == []


def test_create_stores_an_object_where_there_is_none(storage: Storage) -> None:
    storage.create("jobs/a/claim", b"cancel")

    assert storage.get("jobs/a/claim") == b"cancel"
    assert list(storage.list()) == [StoredObject("jobs/a/claim", 6)]


@pytest.mark.parametrize("written_with", ["put", "create"])
def test_create_refuses_a_key_that_has_an_object_and_keeps_that_object(
    storage: Storage, written_with: str
) -> None:
    getattr(storage, written_with)("jobs/a/claim", b"first")

    with pytest.raises(ObjectExistsError):
        storage.create("jobs/a/claim", b"second")

    assert storage.get("jobs/a/claim") == b"first"
    assert list(storage.list()) == [StoredObject("jobs/a/claim", 5)]


def test_only_one_create_of_a_key_succeeds_when_several_run_at_once(
    storage: Storage,
) -> None:
    contenders = [b"cancel", b"job", b"third", b"fourth"]

    def create_together(together: threading.Barrier, key: str, data: bytes) -> bool:
        together.wait()
        try:
            storage.create(key, data)
        except ObjectExistsError:
            return False
        return True

    with ThreadPoolExecutor(max_workers=len(contenders)) as pool:
        for round_number in range(CREATE_ROUNDS):
            key = f"race/{round_number}/claim"
            together = threading.Barrier(len(contenders))

            creates = [
                pool.submit(create_together, together, key, data) for data in contenders
            ]
            created = [create.result() for create in creates]

            assert sorted(created) == [False, False, False, True]
            assert storage.get(key) == contenders[created.index(True)]


def test_a_reader_sees_an_object_being_created_only_as_a_whole(
    storage: Storage,
) -> None:
    data = bytes([1]) * 1_000_000
    created = threading.Event()

    def sizes_of_partial_reads() -> list[int]:
        sizes = []
        round_number = 0
        while not created.is_set():
            try:
                found = storage.get(f"whole/{round_number}.bin")
            except ObjectNotFoundError:
                time.sleep(0)
                continue
            if found != data:
                sizes.append(len(found))
            round_number += 1
        return sizes

    with ThreadPoolExecutor(max_workers=1) as executor:
        reader = executor.submit(sizes_of_partial_reads)
        try:
            for round_number in range(CREATE_ROUNDS):
                storage.create(f"whole/{round_number}.bin", data)
        finally:
            created.set()

    assert reader.result() == []


def test_get_file_writes_what_put_file_stored(
    storage: Storage, source: Path, tmp_path: Path
) -> None:
    destination = tmp_path / "destination.bin"

    storage.put_file("snapshots/a/pack.tar", source)
    storage.get_file("snapshots/a/pack.tar", destination)

    assert destination.read_bytes() == b"from a file"
    assert storage.get("snapshots/a/pack.tar") == b"from a file"


def test_get_file_counts_the_bytes_of_the_object_as_they_arrive(
    storage: Storage, source: Path, tmp_path: Path
) -> None:
    destination = tmp_path / "destination.bin"
    counts: list[int] = []
    storage.put_file("snapshots/a/pack.tar", source)

    storage.get_file("snapshots/a/pack.tar", destination, counts.append)

    assert sum(counts) == len(b"from a file")
    assert all(count > 0 for count in counts)
    assert destination.read_bytes() == b"from a file"


def test_get_file_counts_nothing_of_an_object_that_is_not_there(
    storage: Storage, tmp_path: Path
) -> None:
    counts: list[int] = []

    with pytest.raises(ObjectNotFoundError):
        storage.get_file("missing.bin", tmp_path / "destination.bin", counts.append)

    assert counts == []


def test_get_file_ends_with_the_error_of_what_counts_its_bytes(
    storage: Storage, source: Path, tmp_path: Path
) -> None:
    def stop(count: int) -> None:
        raise Stopped

    storage.put_file("snapshots/a/pack.tar", source)

    with pytest.raises(Stopped):
        storage.get_file("snapshots/a/pack.tar", tmp_path / "destination.bin", stop)


def test_get_file_after_one_that_was_ended_brings_the_object_whole(
    storage: Storage, source: Path, tmp_path: Path
) -> None:
    def stop(count: int) -> None:
        raise Stopped

    destination = tmp_path / "destination.bin"
    storage.put_file("snapshots/a/pack.tar", source)
    with pytest.raises(Stopped):
        storage.get_file("snapshots/a/pack.tar", destination, stop)

    storage.get_file("snapshots/a/pack.tar", destination)

    assert destination.read_bytes() == b"from a file"
    assert storage.get("snapshots/a/pack.tar") == b"from a file"


def test_put_file_that_fails_keeps_the_previous_object(
    storage: Storage, tmp_path: Path
) -> None:
    storage.put("frames/0001.png", b"previous")

    with pytest.raises(OSError):
        storage.put_file("frames/0001.png", tmp_path / "missing.png")

    assert storage.get("frames/0001.png") == b"previous"
    assert list(storage.list()) == [StoredObject("frames/0001.png", 8)]


def test_a_missing_object_cannot_be_read_renamed_or_linked(
    storage: Storage, tmp_path: Path
) -> None:
    destination = tmp_path / "destination.bin"

    with pytest.raises(ObjectNotFoundError):
        storage.get("missing.bin")
    with pytest.raises(ObjectNotFoundError):
        storage.get_file("missing.bin", destination)
    with pytest.raises(ObjectNotFoundError):
        storage.rename("missing.bin", "renamed.bin")
    with pytest.raises(ObjectNotFoundError):
        storage.delete("missing.bin")
    with pytest.raises(ObjectNotFoundError):
        storage.link("missing.bin", LINK_LIFETIME)

    assert not destination.exists()
    assert list(storage.list()) == []


def test_the_start_of_a_key_is_not_an_object(storage: Storage) -> None:
    storage.put("jobs/a/job.json", b"{}")

    with pytest.raises(ObjectNotFoundError):
        storage.get("jobs/a")
    with pytest.raises(ObjectNotFoundError):
        storage.delete("jobs/a")

    assert storage.get("jobs/a/job.json") == b"{}"


def test_list_returns_keys_and_sizes_in_key_order(storage: Storage) -> None:
    storage.put("jobs/b/job.json", b"22")
    storage.put("jobs/a/frames/0002.png", b"333")
    storage.put("jobs/a/frames/0001.png", b"1")

    assert list(storage.list()) == [
        StoredObject("jobs/a/frames/0001.png", 1),
        StoredObject("jobs/a/frames/0002.png", 3),
        StoredObject("jobs/b/job.json", 2),
    ]


@pytest.mark.parametrize("publish", [put_directly, put_then_rename])
def test_list_tells_when_each_object_was_written_as_a_time_in_utc(
    storage: Storage, source: Path, publish: Callable[[Storage, str, bytes], None]
) -> None:
    before = datetime.now(UTC) - CLOCK_TOLERANCE

    publish(storage, "jobs/a/job.json", b"{}")
    storage.put_file("jobs/a/frames/0001.png", source)

    written = [stored.modified for stored in storage.list("jobs/")]
    after = datetime.now(UTC) + CLOCK_TOLERANCE
    assert len(written) == 2
    assert [time.utcoffset() for time in written] == [timedelta(0)] * 2
    assert all(before <= time <= after for time in written)


def test_objects_are_equal_whatever_time_they_were_written() -> None:
    written = datetime(2026, 11, 25, 23, 10, tzinfo=UTC)

    assert StoredObject("jobs/a/job.json", 2, written) == StoredObject(
        "jobs/a/job.json", 2
    )
    assert StoredObject("jobs/a/job.json", 2).modified is None


def test_list_keeps_the_keys_that_start_with_the_prefix(storage: Storage) -> None:
    for key in [
        "jobs/a/frames/0001.png",
        "jobs/a/frames/0010.png",
        "jobs/a/job.json",
        "jobs/ab/job.json",
        "snapshots/a/pack.tar",
    ]:
        storage.put(key, b"")

    assert keys(storage.list("jobs/a/frames/")) == [
        "jobs/a/frames/0001.png",
        "jobs/a/frames/0010.png",
    ]
    assert keys(storage.list("jobs/a/frames/000")) == ["jobs/a/frames/0001.png"]
    assert keys(storage.list("jobs/a/frames/0001.")) == ["jobs/a/frames/0001.png"]
    assert keys(storage.list("jobs/a/")) == [
        "jobs/a/frames/0001.png",
        "jobs/a/frames/0010.png",
        "jobs/a/job.json",
    ]
    assert keys(storage.list("jobs/a")) == [
        "jobs/a/frames/0001.png",
        "jobs/a/frames/0010.png",
        "jobs/a/job.json",
        "jobs/ab/job.json",
    ]
    assert keys(storage.list("jobs/a/job.json")) == ["jobs/a/job.json"]
    assert keys(storage.list("jobs/c/")) == []
    assert keys(storage.list("videos")) == []


def test_rename_moves_an_object_to_the_new_key(storage: Storage) -> None:
    storage.put("jobs/a/incoming/0001.png", b"frame")
    assert list(storage.list("jobs/a/frames/")) == []

    storage.rename("jobs/a/incoming/0001.png", "jobs/a/frames/0001.png")

    assert storage.get("jobs/a/frames/0001.png") == b"frame"
    assert list(storage.list()) == [StoredObject("jobs/a/frames/0001.png", 5)]


def test_rename_replaces_an_existing_destination(storage: Storage) -> None:
    storage.put("jobs/a/frames/0001.png", b"first render")
    storage.put("jobs/a/incoming/0001.png", b"second render")

    storage.rename("jobs/a/incoming/0001.png", "jobs/a/frames/0001.png")

    assert storage.get("jobs/a/frames/0001.png") == b"second render"
    assert keys(storage.list()) == ["jobs/a/frames/0001.png"]


def test_rename_onto_the_same_key_keeps_the_object(storage: Storage) -> None:
    storage.put("jobs/a/frames/0001.png", b"frame")

    storage.rename("jobs/a/frames/0001.png", "jobs/a/frames/0001.png")

    assert storage.get("jobs/a/frames/0001.png") == b"frame"


def test_delete_removes_one_object_and_leaves_the_others(storage: Storage) -> None:
    storage.put("jobs/a/frames/0001.png", b"first")
    storage.put("jobs/a/frames/0002.png", b"second")
    storage.put("jobs/a/job.json", b"{}")

    storage.delete("jobs/a/frames/0001.png")

    assert keys(storage.list()) == ["jobs/a/frames/0002.png", "jobs/a/job.json"]
    with pytest.raises(ObjectNotFoundError):
        storage.get("jobs/a/frames/0001.png")
    with pytest.raises(ObjectNotFoundError):
        storage.delete("jobs/a/frames/0001.png")
    assert storage.get("jobs/a/frames/0002.png") == b"second"


@pytest.mark.parametrize("write", ["put", "create"])
def test_key_of_a_deleted_object_can_be_created_again(
    storage: Storage, write: str
) -> None:
    getattr(storage, write)("jobs/a/claim", b"cancel")

    storage.delete("jobs/a/claim")
    storage.create("jobs/a/claim", b"result")

    assert storage.get("jobs/a/claim") == b"result"
    with pytest.raises(ObjectExistsError):
        storage.create("jobs/a/claim", b"cancel")


@pytest.mark.parametrize("publish", [put_directly, put_then_rename])
def test_a_reader_sees_an_object_being_replaced_only_as_a_whole(
    storage: Storage, publish: Callable[[Storage, str, bytes], None]
) -> None:
    versions = [bytes([fill]) * 1_000_000 for fill in (1, 2)]
    publish(storage, "frame.png", versions[0])
    replaced = threading.Event()

    def sizes_of_partial_reads() -> list[int]:
        sizes = []
        while not replaced.is_set():
            data = storage.get("frame.png")
            if data not in versions:
                sizes.append(len(data))
        return sizes

    with ThreadPoolExecutor(max_workers=1) as executor:
        reader = executor.submit(sizes_of_partial_reads)
        try:
            for round_number in range(40):
                publish(storage, "frame.png", versions[round_number % 2])
        finally:
            replaced.set()

    assert reader.result() == []


def test_link_serves_the_object(storage: Storage) -> None:
    storage.put("jobs/a/video/final.mp4", b"video")

    link = storage.link("jobs/a/video/final.mp4", LINK_LIFETIME)

    with urllib.request.urlopen(link) as response:
        assert response.read() == b"video"


@pytest.mark.parametrize("lifetime", [timedelta(0), timedelta(seconds=-1)])
def test_link_needs_a_positive_lifetime(storage: Storage, lifetime: timedelta) -> None:
    storage.put("jobs/a/video/final.mp4", b"video")

    with pytest.raises(ValueError, match="lifetime"):
        storage.link("jobs/a/video/final.mp4", lifetime)


def test_every_operation_rejects_an_invalid_key(
    storage: Storage, source: Path, tmp_path: Path
) -> None:
    destination = tmp_path / "destination.bin"
    storage.put("valid.bin", b"data")

    with pytest.raises(InvalidKeyError):
        storage.put("../escape.bin", b"data")
    with pytest.raises(InvalidKeyError):
        storage.put_all({"../escape.bin": b"data"})
    with pytest.raises(InvalidKeyError):
        storage.create("../escape.bin", b"data")
    with pytest.raises(InvalidKeyError):
        storage.put_file("../escape.bin", source)
    with pytest.raises(InvalidKeyError):
        storage.get("../valid.bin")
    with pytest.raises(InvalidKeyError):
        storage.get_file("../valid.bin", destination)
    with pytest.raises(InvalidKeyError):
        storage.rename("../valid.bin", "renamed.bin")
    with pytest.raises(InvalidKeyError):
        storage.rename("valid.bin", "../escape.bin")
    with pytest.raises(InvalidKeyError):
        storage.delete("../valid.bin")
    with pytest.raises(InvalidKeyError):
        storage.link("../valid.bin", LINK_LIFETIME)
    with pytest.raises(InvalidKeyError):
        storage.list("../")

    assert not destination.exists()
    assert list(storage.list()) == [StoredObject("valid.bin", 4)]


@pytest.mark.parametrize(
    "key",
    [
        "job.json",
        "jobs/a/frames/0001.png",
        "Snapshots/2026-11-25_a-1/pack.tar.zst",
        "_",
        "-",
    ],
)
def test_validate_key_accepts_segments_of_letters_digits_dots_dashes_and_underscores(
    key: str,
) -> None:
    validate_key(key)


@pytest.mark.parametrize(
    "key",
    [
        "",
        "/",
        "/jobs",
        "jobs/",
        "jobs//a",
        ".",
        "..",
        "../jobs",
        "jobs/../a",
        "jobs/./a",
        ".staging/a",
        "jobs/.hidden",
        "jobs/a.",
        "jobs\\a",
        "jobs/a b",
        "jobs/a\n",
        "jobs/å",
        "jobs/a?b",
    ],
)
def test_validate_key_rejects_anything_else(key: str) -> None:
    with pytest.raises(InvalidKeyError):
        validate_key(key)


@pytest.mark.parametrize(
    "prefix", ["", "jobs", "jobs/", "jobs/a/frames/00", "jobs/a/frames/0001."]
)
def test_validate_prefix_accepts_the_start_of_a_key(prefix: str) -> None:
    validate_prefix(prefix)


@pytest.mark.parametrize(
    "prefix", ["/", "/jobs", "jobs//", "..", "../", "jobs/../", ".staging", "jobs/a b"]
)
def test_validate_prefix_rejects_anything_else(prefix: str) -> None:
    with pytest.raises(InvalidKeyError):
        validate_prefix(prefix)
