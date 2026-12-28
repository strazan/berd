import asyncio
import io
import re
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import timedelta
from functools import partial
from pathlib import Path

import modal
import pytest
from mcp.server.fastmcp.exceptions import ToolError
from modal.exception import ConflictError
from modal.volume import FileEntry, FileEntryType

from berd import job_fetch, mcp_server, operations
from berd.cli import main
from berd.core import modal_storage, snapshot
from berd.core.job import JobSpec, frame_key, spec_key, video_key
from berd.core.live_blender import PORT_VARIABLE, LiveBlender
from berd.core.modal_storage import (
    ModalStorageError,
    ModalVolumeStorage,
    NoAnswerError,
    StillReadByAnUpload,
)
from berd.core.snapshot import Manifest, manifest_key
from berd.core.storage import ObjectExistsError
from berd.core.storage_setting import STORAGE_VARIABLE
from berd.core.time_limit import TookTooLongError, within
from berd.operations import OperationError

PATIENCE = 0.3
LONG_PATIENCE = 10
SECOND_TRY = 0.1
NEW_CONNECTION = "a new connection"
HANG_SECONDS = 20
LATE_SECONDS = 5
PIECE = 4
LOOKUP_OF_THE_VOLUME = "lookup of the volume"
LIST = "list"
READ = "read"
UPLOAD = "upload"
COPY = "copy"
REMOVE = "remove"
DICT_PUT = "put into the dict"
DICT_GET = "get from the dict"
DICT_POP = "pop from the dict"
ADDRESS_OF_THE_LINKS = "address of the links"
VOLUME = "renders"
STORAGE = f"modal://{VOLUME}"
KEY = "jobs/a/job.json"
OTHER_KEY = "jobs/a/moved.json"
CREATED_KEY = "jobs/a/claim"
CONTENT = b"twelve bytes" * 2
OTHER_CONTENT = b"other bytes!" * 2
JOB_ID = "5c07d2e9a1b4"
SPEC = JobSpec(
    snapshot_id="3f9a1c0b77e2",
    blender_version="5.2.5",
    frame_start=1,
    frame_end=2,
    frame_rate=24,
)
NO_ANSWER = "Modal did not answer within 0.3 seconds when"
TRY_AGAIN = f"the Volume {VOLUME}. Try again."
SAVE_AGAIN = "No snapshot was saved, and saving again is safe: it makes a new snapshot."
OF_A_SNAPSHOT = "snapshots/[0-9a-f]{12}/"


class Stopped(Exception):
    pass


class ModalStandIn:
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.created: dict[str, bytes] = {}
        self.never_answers: set[str] = set()
        self.answers_after_all = threading.Event()
        self.seconds_before_a_byte = 0.0
        self.seconds_between_pieces = 0.0
        self.stops_after_pieces: int | None = None
        self.never_takes: str | None = None
        self.uploads_without_an_answer = 0
        self.uploads_through: list[object] = []
        self.uploads_ended: list[object] = []

    def answer(self, request: str) -> None:
        if request in self.never_answers:
            self.answers_after_all.wait(HANG_SECONDS)

    def moved_in_pieces(
        self, data: bytes, moved: Callable[..., object]
    ) -> Iterator[bytes]:
        time.sleep(self.seconds_before_a_byte)
        for sent, start in enumerate(range(0, len(data), PIECE)):
            if sent == self.stops_after_pieces:
                self.answers_after_all.wait(HANG_SECONDS)
            yield data[start : start + PIECE]
            moved(advance=PIECE)
            time.sleep(self.seconds_between_pieces)

    def hydrate(self) -> "ModalStandIn":
        self.answer(LOOKUP_OF_THE_VOLUME)
        return self

    def listdir(self, path: str, recursive: bool = False) -> list[FileEntry]:
        self.answer(LIST)
        key = path.strip("/")
        below = [name for name in self.files if name.startswith(f"{key}/") or not key]
        if not below and key not in self.files:
            raise FileNotFoundError(key)
        return [
            FileEntry(name, FileEntryType.FILE, 0, len(self.files[name]))
            for name in sorted(below or [key])
        ]

    def read_file_into_fileobj(
        self, path: str, fileobj: io.BufferedIOBase, progress_cb: Callable[..., object]
    ) -> None:
        self.answer(READ)
        if path not in self.files:
            raise FileNotFoundError(path)
        for piece in self.moved_in_pieces(self.files[path], progress_cb):
            fileobj.write(piece)

    def copy_files(self, sources: list[str], destination: str) -> None:
        self.answer(COPY)
        (source,) = sources
        if source not in self.files:
            raise FileNotFoundError(source)
        self.files[destination] = self.files[source]

    def remove_file(self, path: str) -> None:
        self.answer(REMOVE)
        if path not in self.files:
            raise FileNotFoundError(path)
        del self.files[path]

    def upload(
        self,
        volume: "ModalStandIn",
        source: io.BytesIO | Path,
        path: str,
        moved: Callable[..., object],
    ) -> None:
        self.uploads_through.append(volume)
        silent = len(self.uploads_through) <= self.uploads_without_an_answer
        try:
            self.answer(UPLOAD)
            if self.never_takes is not None and path.endswith(self.never_takes):
                self.answers_after_all.wait(HANG_SECONDS)
            if silent:
                self.answers_after_all.wait(HANG_SECONDS)
            if isinstance(source, Path):
                data = source.read_bytes()
            else:
                data = source.getvalue()
            self.files[path.lstrip("/")] = b"".join(self.moved_in_pieces(data, moved))
        finally:
            self.uploads_ended.append(volume)

    def put(self, key: str, value: bytes, *, skip_if_exists: bool = False) -> bool:
        self.answer(DICT_PUT)
        if skip_if_exists and key in self.created:
            return False
        self.created[key] = value
        return True

    def get(self, key: str) -> bytes | None:
        self.answer(DICT_GET)
        return self.created.get(key)

    def pop(self, key: str, default: None = None) -> bytes | None:
        self.answer(DICT_POP)
        return self.created.pop(key, default)

    def links_address(self, app: str) -> str:
        self.answer(ADDRESS_OF_THE_LINKS)
        return "https://links.example"


@pytest.fixture
def on_modal(monkeypatch: pytest.MonkeyPatch) -> Iterator[ModalStandIn]:
    on_modal = ModalStandIn()
    monkeypatch.setattr(modal_storage, "volume_named", lambda name, create: on_modal)
    monkeypatch.setattr(modal_storage, "created_in", lambda name, create: on_modal)
    monkeypatch.setattr(modal_storage, "upload", on_modal.upload)
    monkeypatch.setattr(modal_storage, "links_address", on_modal.links_address)
    monkeypatch.setattr(modal_storage, "ANSWER_SECONDS", LONG_PATIENCE)
    yield on_modal
    on_modal.answers_after_all.set()


@contextmanager
def short_patience() -> Iterator[None]:
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(modal_storage, "ANSWER_SECONDS", PATIENCE)
        yield


@pytest.fixture
def storage(on_modal: ModalStandIn) -> ModalVolumeStorage:
    storage = ModalVolumeStorage(VOLUME)
    storage.put(KEY, CONTENT)
    storage.create(CREATED_KEY, b"result")
    del on_modal.files[CREATED_KEY]
    return storage


def eventually(happened: Callable[[], bool]) -> bool:
    deadline = time.monotonic() + LATE_SECONDS
    while not happened() and time.monotonic() < deadline:
        time.sleep(0.01)
    return happened()


def get_file(storage: ModalVolumeStorage, folder: Path) -> None:
    storage.get_file(KEY, folder / "destination")


def put_file(storage: ModalVolumeStorage, folder: Path) -> None:
    source = folder / "source"
    source.write_bytes(OTHER_CONTENT)
    storage.put_file(KEY, source)


OPERATIONS: dict[str, Callable[[ModalVolumeStorage, Path], object]] = {
    "get": lambda storage, folder: storage.get(KEY),
    "get of a created object": lambda storage, folder: storage.get(CREATED_KEY),
    "get_file": get_file,
    "list": lambda storage, folder: storage.list("jobs/a/"),
    "put": lambda storage, folder: storage.put(KEY, OTHER_CONTENT),
    "put_file": put_file,
    "create": lambda storage, folder: storage.create("jobs/a/open", b""),
    "rename": lambda storage, folder: storage.rename(KEY, OTHER_KEY),
    "rename of a created object": lambda storage, folder: storage.rename(
        CREATED_KEY, OTHER_KEY
    ),
    "delete": lambda storage, folder: storage.delete(KEY),
    "link": lambda storage, folder: storage.link(KEY, timedelta(minutes=5)),
}
READ_OF_THE_KEY = f"{KEY!r} was read from"
WRITE_OF_THE_KEY = f"{KEY!r} was written to"
LOOKUP_FOR_A_WRITE = "a write looked up"


@pytest.mark.parametrize(
    ("operation", "request_to_modal", "what"),
    [
        ("get", READ, READ_OF_THE_KEY),
        ("get of a created object", DICT_GET, f"{CREATED_KEY!r} was read from"),
        ("get_file", READ, READ_OF_THE_KEY),
        ("list", LIST, "the objects under 'jobs/a/' were listed in"),
        ("put", LOOKUP_OF_THE_VOLUME, LOOKUP_FOR_A_WRITE),
        ("put", UPLOAD, WRITE_OF_THE_KEY),
        ("put_file", LOOKUP_OF_THE_VOLUME, LOOKUP_FOR_A_WRITE),
        ("put_file", UPLOAD, WRITE_OF_THE_KEY),
        ("create", LOOKUP_OF_THE_VOLUME, LOOKUP_FOR_A_WRITE),
        ("create", LIST, "'jobs/a/open' was looked for in"),
        ("create", DICT_PUT, "'jobs/a/open' was created in"),
        ("create", UPLOAD, "'jobs/a/open' was written to"),
        ("rename", LIST, f"{OTHER_KEY!r} was looked for in"),
        ("rename", COPY, f"{KEY!r} was copied to {OTHER_KEY!r} in"),
        ("rename", REMOVE, f"{KEY!r} was removed from"),
        ("rename", DICT_POP, f"{KEY!r} was removed from"),
        ("rename of a created object", DICT_GET, f"{CREATED_KEY!r} was read from"),
        ("rename of a created object", UPLOAD, f"{OTHER_KEY!r} was written to"),
        ("delete", LIST, f"{KEY!r} was looked for in"),
        ("delete", REMOVE, f"{KEY!r} was removed from"),
        ("delete", DICT_POP, f"{KEY!r} was removed from"),
        ("link", LIST, f"{KEY!r} was looked for in"),
        ("link", ADDRESS_OF_THE_LINKS, "the address of a link was looked up for"),
        ("link", DICT_PUT, "a link was signed for"),
        ("link", DICT_GET, "a link was signed for"),
    ],
)
def test_operation_whose_request_modal_never_answers_fails_in_time_with_one_line(
    storage: ModalVolumeStorage,
    on_modal: ModalStandIn,
    tmp_path: Path,
    operation: str,
    request_to_modal: str,
    what: str,
) -> None:
    on_modal.never_answers = {request_to_modal}
    began = time.monotonic()

    with short_patience(), pytest.raises(NoAnswerError) as failed:
        OPERATIONS[operation](storage, tmp_path)

    assert time.monotonic() - began < HANG_SECONDS / 2
    assert str(failed.value) == f"{NO_ANSWER} {what} {TRY_AGAIN}"


@pytest.mark.parametrize("operation", OPERATIONS)
def test_every_operation_does_its_work_when_modal_answers(
    storage: ModalVolumeStorage, tmp_path: Path, operation: str
) -> None:
    OPERATIONS[operation](storage, tmp_path)


def test_write_that_modal_never_answers_stores_nothing(
    storage: ModalVolumeStorage, on_modal: ModalStandIn
) -> None:
    on_modal.never_answers = {UPLOAD}

    with short_patience(), pytest.raises(NoAnswerError):
        storage.put("jobs/b/job.json", b"{}")

    assert storage.list("jobs/b/") == []


def test_create_whose_upload_modal_never_answers_has_still_created_the_object(
    storage: ModalVolumeStorage, on_modal: ModalStandIn
) -> None:
    on_modal.never_answers = {UPLOAD}

    with short_patience(), pytest.raises(NoAnswerError):
        storage.create("jobs/b/claim", b"cancel")

    assert storage.get("jobs/b/claim") == b"cancel"
    with pytest.raises(ObjectExistsError):
        storage.create("jobs/b/claim", b"result")


def test_get_file_that_modal_never_answers_keeps_the_file_that_was_there_and_adds_none(
    storage: ModalVolumeStorage, on_modal: ModalStandIn, tmp_path: Path
) -> None:
    destination = tmp_path / "destination"
    destination.write_bytes(b"what was there")
    on_modal.never_answers = {READ}

    with short_patience(), pytest.raises(NoAnswerError):
        storage.get_file(KEY, destination)

    assert destination.read_bytes() == b"what was there"
    assert [path.name for path in tmp_path.iterdir()] == ["destination"]


def test_get_file_counts_each_piece_that_modal_reports(
    storage: ModalVolumeStorage, tmp_path: Path
) -> None:
    counts: list[int] = []

    storage.get_file(KEY, tmp_path / "destination", counts.append)

    assert counts == [PIECE] * (len(CONTENT) // PIECE)
    assert (tmp_path / "destination").read_bytes() == CONTENT


def test_get_file_counts_an_object_that_only_the_dict_holds_as_one_piece(
    storage: ModalVolumeStorage, tmp_path: Path
) -> None:
    counts: list[int] = []

    storage.get_file(CREATED_KEY, tmp_path / "destination", counts.append)

    assert counts == [len(b"result")]
    assert (tmp_path / "destination").read_bytes() == b"result"


def test_get_file_that_is_stopped_by_what_counts_its_bytes_keeps_the_file_that_was_there(
    storage: ModalVolumeStorage, tmp_path: Path
) -> None:
    def stop(count: int) -> None:
        raise Stopped

    destination = tmp_path / "destination"
    destination.write_bytes(b"what was there")

    with pytest.raises(Stopped):
        storage.get_file(KEY, destination, stop)

    assert destination.read_bytes() == b"what was there"
    assert [path.name for path in tmp_path.iterdir()] == ["destination"]


def test_bytes_that_are_counted_keep_a_read_going_as_long_as_they_move(
    storage: ModalVolumeStorage, on_modal: ModalStandIn, tmp_path: Path
) -> None:
    on_modal.seconds_between_pieces = PATIENCE / 2
    counts: list[int] = []
    began = time.monotonic()

    with short_patience():
        storage.get_file(KEY, tmp_path / "destination", counts.append)

    assert time.monotonic() - began > 2 * PATIENCE
    assert sum(counts) == len(CONTENT)


def test_rename_whose_removal_modal_never_answers_is_completed_by_the_same_rename(
    storage: ModalVolumeStorage, on_modal: ModalStandIn
) -> None:
    on_modal.never_answers = {REMOVE}
    with short_patience(), pytest.raises(NoAnswerError):
        storage.rename(KEY, OTHER_KEY)
    on_modal.never_answers = set()

    storage.rename(KEY, OTHER_KEY)

    assert [stored.key for stored in storage.list("jobs/a/")] == [OTHER_KEY]
    assert storage.get(OTHER_KEY) == CONTENT


@pytest.mark.parametrize("operation", ["put", "put_file", "get", "get_file"])
def test_bytes_that_keep_moving_may_take_longer_than_modal_has_for_an_answer(
    storage: ModalVolumeStorage, on_modal: ModalStandIn, tmp_path: Path, operation: str
) -> None:
    on_modal.seconds_between_pieces = PATIENCE / 2
    began = time.monotonic()

    with short_patience():
        OPERATIONS[operation](storage, tmp_path)

    assert time.monotonic() - began > 2 * PATIENCE


@pytest.mark.parametrize(
    ("operation", "what"),
    [
        ("put", WRITE_OF_THE_KEY),
        ("put_file", WRITE_OF_THE_KEY),
        ("get", READ_OF_THE_KEY),
        ("get_file", READ_OF_THE_KEY),
    ],
)
def test_bytes_that_stop_moving_fail_the_operation_in_time(
    storage: ModalVolumeStorage,
    on_modal: ModalStandIn,
    tmp_path: Path,
    operation: str,
    what: str,
) -> None:
    on_modal.stops_after_pieces = 1
    began = time.monotonic()

    with short_patience(), pytest.raises(NoAnswerError) as failed:
        OPERATIONS[operation](storage, tmp_path)

    assert time.monotonic() - began < HANG_SECONDS / 2
    assert str(failed.value) == f"{NO_ANSWER} {what} {TRY_AGAIN}"
    on_modal.stops_after_pieces = None
    assert storage.get(KEY) == CONTENT


def test_upload_may_stand_still_a_second_longer_for_each_whole_mebibyte_it_sends(
    storage: ModalVolumeStorage,
    on_modal: ModalStandIn,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(modal_storage, "BYTES_FOR_A_SECOND_MORE", 10)
    on_modal.seconds_before_a_byte = 2 * PATIENCE

    with short_patience():
        storage.put(KEY, bytes(10))

        with pytest.raises(NoAnswerError, match=r"within 0\.3 seconds when"):
            storage.put(KEY, bytes(1))


def test_operation_under_a_limit_of_its_caller_is_left_to_that_limit(
    storage: ModalVolumeStorage, on_modal: ModalStandIn
) -> None:
    on_modal.never_answers = {UPLOAD}
    late = threading.Event()

    with pytest.raises(TookTooLongError):
        within(
            2 * PATIENCE,
            partial(storage.put, "jobs/b/job.json", b"{}"),
            lambda stored: late.set(),
        )

    assert not late.is_set()
    on_modal.answers_after_all.set()
    assert late.wait(LATE_SECONDS)
    assert storage.get("jobs/b/job.json") == b"{}"


@pytest.fixture
def second_try_comes_soon(
    monkeypatch: pytest.MonkeyPatch, on_modal: ModalStandIn
) -> None:
    monkeypatch.setattr(modal_storage, "SECOND_TRY_SECONDS", SECOND_TRY)
    monkeypatch.setattr(
        modal_storage, "through_a_new_connection", lambda volume: NEW_CONNECTION
    )


WRITES: dict[str, Callable[[ModalVolumeStorage, Path], object]] = {
    "put": OPERATIONS["put"],
    "put_file": put_file,
    "create": lambda storage, folder: storage.create(KEY, OTHER_CONTENT),
}


@pytest.mark.parametrize("write", WRITES)
def test_upload_that_gets_no_answer_is_sent_again_through_a_new_connection(
    on_modal: ModalStandIn,
    second_try_comes_soon: None,
    tmp_path: Path,
    write: str,
) -> None:
    storage = ModalVolumeStorage(VOLUME)
    on_modal.uploads_without_an_answer = 1
    began = time.monotonic()

    WRITES[write](storage, tmp_path)

    assert time.monotonic() - began >= SECOND_TRY
    assert on_modal.files == {KEY: OTHER_CONTENT}
    assert on_modal.uploads_through == [on_modal, NEW_CONNECTION]


def test_upload_whose_second_try_gets_no_answer_either_fails_as_one_upload_did(
    storage: ModalVolumeStorage, on_modal: ModalStandIn, second_try_comes_soon: None
) -> None:
    on_modal.uploads_through.clear()
    on_modal.uploads_without_an_answer = 2
    began = time.monotonic()

    with short_patience(), pytest.raises(NoAnswerError) as failed:
        storage.put(KEY, OTHER_CONTENT)

    assert PATIENCE <= time.monotonic() - began < 2 * PATIENCE
    assert str(failed.value) == f"{NO_ANSWER} {WRITE_OF_THE_KEY} {TRY_AGAIN}"
    assert on_modal.uploads_through == [on_modal, NEW_CONNECTION]
    assert storage.get(KEY) == CONTENT


def test_upload_whose_bytes_keep_moving_is_sent_once(
    storage: ModalVolumeStorage, on_modal: ModalStandIn, second_try_comes_soon: None
) -> None:
    on_modal.uploads_through.clear()
    on_modal.seconds_between_pieces = SECOND_TRY / 2

    storage.put(KEY, OTHER_CONTENT)

    assert on_modal.uploads_through == [on_modal]
    assert storage.get(KEY) == OTHER_CONTENT


def test_larger_upload_may_stand_still_longer_before_it_is_sent_again(
    storage: ModalVolumeStorage,
    on_modal: ModalStandIn,
    second_try_comes_soon: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(modal_storage, "BYTES_FOR_A_SECOND_MORE", 10)
    on_modal.uploads_through.clear()
    on_modal.seconds_before_a_byte = 2 * SECOND_TRY

    storage.put(KEY, bytes(10))
    larger = list(on_modal.uploads_through)
    storage.put(KEY, bytes(1))

    assert larger == [on_modal]
    assert on_modal.uploads_through == [on_modal, on_modal, NEW_CONNECTION]


def test_first_try_that_comes_back_while_the_second_runs_ends_the_upload(
    storage: ModalVolumeStorage, on_modal: ModalStandIn, second_try_comes_soon: None
) -> None:
    on_modal.uploads_through.clear()
    on_modal.uploads_ended.clear()
    on_modal.seconds_before_a_byte = 2 * SECOND_TRY

    storage.put(KEY, OTHER_CONTENT)
    on_modal.files[KEY] = b"written since"

    assert on_modal.uploads_through == [on_modal, NEW_CONNECTION]
    assert eventually(lambda: len(on_modal.uploads_ended) == 2)
    assert storage.get(KEY) == b"written since"


def test_second_try_is_stopped_when_the_first_moves_again(
    storage: ModalVolumeStorage, on_modal: ModalStandIn, second_try_comes_soon: None
) -> None:
    on_modal.uploads_through.clear()
    on_modal.uploads_ended.clear()
    on_modal.seconds_before_a_byte = 2 * SECOND_TRY
    on_modal.seconds_between_pieces = SECOND_TRY / 2

    storage.put(KEY, OTHER_CONTENT)

    assert on_modal.uploads_through == [on_modal, NEW_CONNECTION]
    assert on_modal.uploads_ended == [NEW_CONNECTION, on_modal]
    assert storage.get(KEY) == OTHER_CONTENT


def test_try_that_modal_answers_after_the_other_came_back_stores_nothing(
    storage: ModalVolumeStorage, on_modal: ModalStandIn, second_try_comes_soon: None
) -> None:
    on_modal.uploads_through.clear()
    on_modal.uploads_ended.clear()
    on_modal.uploads_without_an_answer = 1

    storage.put(KEY, OTHER_CONTENT)
    stored_by_the_second = storage.get(KEY)
    storage.put(KEY, b"written since")
    on_modal.answers_after_all.set()

    assert stored_by_the_second == OTHER_CONTENT
    assert eventually(lambda: len(on_modal.uploads_ended) == 3)
    assert storage.get(KEY) == b"written since"


def test_second_try_that_fails_does_not_end_an_upload_that_is_only_slow(
    storage: ModalVolumeStorage,
    on_modal: ModalStandIn,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_new_connection(volume: object) -> object:
        raise OSError("Could not connect to the Modal server.")

    monkeypatch.setattr(modal_storage, "SECOND_TRY_SECONDS", SECOND_TRY)
    monkeypatch.setattr(modal_storage, "through_a_new_connection", no_new_connection)
    on_modal.uploads_through.clear()
    on_modal.seconds_before_a_byte = 2 * SECOND_TRY

    storage.put(KEY, OTHER_CONTENT)

    assert on_modal.uploads_through == [on_modal]
    assert storage.get(KEY) == OTHER_CONTENT


def test_upload_that_fails_is_not_sent_again(
    storage: ModalVolumeStorage,
    on_modal: ModalStandIn,
    second_try_comes_soon: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tried = []

    def refused(volume: object, *arguments: object) -> None:
        tried.append(volume)
        raise ConflictError("jobs/a is a file")

    monkeypatch.setattr(modal_storage, "upload", refused)

    with pytest.raises(ModalStorageError, match="beside the other keys") as failed:
        storage.put(KEY, OTHER_CONTENT)

    time.sleep(2 * SECOND_TRY)
    assert tried == [on_modal]
    assert "jobs/a is a file" in str(failed.value)
    assert storage.get(KEY) == CONTENT


def test_new_connection_is_a_new_client_with_the_token_of_this_machine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked = []

    class Looked:
        object_id = "vo-123"

        def hydrate(self) -> "Looked":
            asked.append("looked up")
            return self

    def from_id(volume_id: str, client: object) -> Looked:
        asked.append((volume_id, client))
        return Looked()

    token = {"token_id": "ak-of-this-machine", "token_secret": "as-of-this-machine"}
    monkeypatch.setattr(modal_storage, "config", token)
    monkeypatch.setattr(
        modal.Client, "from_credentials", lambda *credentials: credentials
    )
    monkeypatch.setattr(modal.Volume, "from_id", from_id)
    volume = Looked()

    new = modal_storage.through_a_new_connection(volume)
    token.clear()
    same = modal_storage.through_a_new_connection(volume)

    assert new is not volume
    assert asked == [
        ("vo-123", ("ak-of-this-machine", "as-of-this-machine")),
        "looked up",
    ]
    assert same is volume


def test_bytes_an_upload_that_was_left_still_reads_can_be_let_go() -> None:
    data = StillReadByAnUpload(b"read by an upload")
    read_by_an_upload = data.getbuffer()

    data.close()

    assert bytes(read_by_an_upload) == b"read by an upload"


def a_job_that_is_done(storage: ModalVolumeStorage) -> None:
    storage.put(spec_key(JOB_ID), SPEC.to_json().encode())
    for frame in SPEC.frames:
        storage.put(frame_key(JOB_ID, frame), b"not looked at")
    storage.put(video_key(JOB_ID), b"video")


@pytest.mark.parametrize(
    ("command", "request_to_modal", "what"),
    [
        (["status"], READ, f"{spec_key(JOB_ID)!r} was read from"),
        (["status"], LIST, f"the objects under 'jobs/{JOB_ID}/' were listed in"),
        (["video"], READ, f"{spec_key(JOB_ID)!r} was read from"),
        (["video"], ADDRESS_OF_THE_LINKS, "the address of a link was looked up for"),
        (["video"], DICT_GET, "a link was signed for"),
        (["preview"], READ, f"{spec_key(JOB_ID)!r} was read from"),
        (
            ["preview"],
            LIST,
            f"the objects under 'jobs/{JOB_ID}/frames/' were listed in",
        ),
        (["cancel"], LIST, f"the objects under 'jobs/{JOB_ID}/' were listed in"),
    ],
)
def test_command_whose_storage_modal_never_answers_fails_with_one_line(
    storage: ModalVolumeStorage,
    on_modal: ModalStandIn,
    capsys: pytest.CaptureFixture[str],
    command: list[str],
    request_to_modal: str,
    what: str,
) -> None:
    a_job_that_is_done(storage)
    on_modal.never_answers = {request_to_modal}
    began = time.monotonic()

    with short_patience():
        status = main([*command, JOB_ID, "--storage", STORAGE])

    assert time.monotonic() - began < HANG_SECONDS / 2
    assert status == 1
    printed = capsys.readouterr()
    assert printed.out == ""
    assert printed.err == f"berd {command[0]}: {NO_ANSWER} {what} {TRY_AGAIN}\n"


@pytest.mark.parametrize(
    ("tool", "request_to_modal", "what"),
    [
        ("job_status", READ, f"{spec_key(JOB_ID)!r} was read from"),
        (
            "fetch_video",
            ADDRESS_OF_THE_LINKS,
            "the address of a link was looked up for",
        ),
        ("fetch_preview_frame", READ, f"{spec_key(JOB_ID)!r} was read from"),
        ("cancel_job", LIST, f"the objects under 'jobs/{JOB_ID}/' were listed in"),
    ],
)
def test_tool_whose_storage_modal_never_answers_fails_with_one_line(
    storage: ModalVolumeStorage,
    on_modal: ModalStandIn,
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
    request_to_modal: str,
    what: str,
) -> None:
    a_job_that_is_done(storage)
    monkeypatch.setenv(STORAGE_VARIABLE, STORAGE)
    on_modal.never_answers = {request_to_modal}
    began = time.monotonic()

    with short_patience(), pytest.raises(ToolError) as failed:
        asyncio.run(mcp_server.server.call_tool(tool, {"job_id": JOB_ID}))

    assert time.monotonic() - began < HANG_SECONDS / 2
    assert str(failed.value) == (
        f"Error executing tool {tool}: {NO_ANSWER} {what} {TRY_AGAIN}"
    )


def fetched_into(folder: Path) -> dict[str, bytes]:
    return {
        path.relative_to(folder).as_posix(): path.read_bytes()
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


def test_fetch_brings_the_frames_and_the_video_of_a_job_from_a_volume(
    storage: ModalVolumeStorage, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    a_job_that_is_done(storage)
    folder = tmp_path / "fetched"

    status = main(["fetch", JOB_ID, str(folder), "--storage", STORAGE])

    assert status == 0
    assert fetched_into(folder) == {
        "frames/frame_0001.png": b"not looked at",
        "frames/frame_0002.png": b"not looked at",
        "render.mp4": b"video",
    }
    assert capsys.readouterr().out == (
        f"{folder} has all 2 frames and the video of job {JOB_ID}.\n"
    )


@pytest.mark.parametrize(
    ("request_to_modal", "what"),
    [
        (READ, f"{spec_key(JOB_ID)!r} was read from"),
        (LIST, f"the objects under 'jobs/{JOB_ID}/' were listed in"),
    ],
)
def test_fetch_that_modal_never_tells_what_a_job_has_fails_with_one_line_and_no_folder(
    storage: ModalVolumeStorage,
    on_modal: ModalStandIn,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    request_to_modal: str,
    what: str,
) -> None:
    a_job_that_is_done(storage)
    on_modal.never_answers = {request_to_modal}
    folder = tmp_path / "fetched"
    began = time.monotonic()

    with short_patience():
        status = main(["fetch", JOB_ID, str(folder), "--storage", STORAGE])

    assert time.monotonic() - began < HANG_SECONDS / 2
    assert status == 1
    printed = capsys.readouterr()
    assert printed.out == ""
    assert printed.err == f"berd fetch: {NO_ANSWER} {what} {TRY_AGAIN}\n"
    assert not folder.exists()


def test_fetch_of_frames_whose_bytes_keep_moving_may_take_longer_than_modal_has(
    storage: ModalVolumeStorage,
    on_modal: ModalStandIn,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def slow_in_the_frames(
        path: str, fileobj: io.BufferedIOBase, progress_cb: Callable[..., object]
    ) -> None:
        data = on_modal.files[path]
        for start in range(0, len(data), PIECE):
            fileobj.write(data[start : start + PIECE])
            progress_cb(advance=PIECE)
            time.sleep(PATIENCE / 2 if "/frames/" in path else 0)

    monkeypatch.setattr(job_fetch, "SILENT_SECONDS", PATIENCE)
    monkeypatch.setattr(on_modal, "read_file_into_fileobj", slow_in_the_frames)
    a_job_that_is_done(storage)
    began = time.monotonic()

    with short_patience():
        status = main(
            ["fetch", JOB_ID, str(tmp_path / "fetched"), "--storage", STORAGE]
        )

    assert status == 0
    assert time.monotonic() - began > 1.5 * PATIENCE
    assert fetched_into(tmp_path / "fetched") == {
        "frames/frame_0001.png": b"not looked at",
        "frames/frame_0002.png": b"not looked at",
        "render.mp4": b"video",
    }


def test_fetch_of_a_frame_whose_bytes_stop_moving_ends_in_time_and_keeps_the_rest(
    storage: ModalVolumeStorage,
    on_modal: ModalStandIn,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    read = on_modal.read_file_into_fileobj

    def stands_still_in_one_frame(
        path: str, fileobj: io.BufferedIOBase, progress_cb: Callable[..., object]
    ) -> None:
        if path.endswith("frame_0002.png"):
            fileobj.write(on_modal.files[path][:PIECE])
            progress_cb(advance=PIECE)
            on_modal.answers_after_all.wait(HANG_SECONDS)
        read(path, fileobj, progress_cb)

    monkeypatch.setattr(job_fetch, "SILENT_SECONDS", PATIENCE)
    monkeypatch.setattr(on_modal, "read_file_into_fileobj", stands_still_in_one_frame)
    a_job_that_is_done(storage)
    folder = tmp_path / "fetched"
    began = time.monotonic()

    status = main(["fetch", JOB_ID, str(folder), "--storage", STORAGE])

    assert time.monotonic() - began < HANG_SECONDS / 2
    assert status == 1
    printed = capsys.readouterr()
    assert printed.out == ""
    assert printed.err.splitlines()[-2:] == [
        f"Ended after 2 of 3 files. What came is in {folder}, "
        "and the same command fetches the rest.",
        "berd fetch: No byte of frame_0002.png came for 0.3 seconds, "
        "so the fetch was ended.",
    ]
    assert fetched_into(folder) == {
        "frames/frame_0001.png": b"not looked at",
        "render.mp4": b"video",
    }
    assert [path.name for path in folder.iterdir() if path.name != "frames"] == [
        "render.mp4"
    ]
    assert [path.name for path in (folder / "frames").iterdir()] == ["frame_0001.png"]


def snapshots(on_modal: ModalStandIn) -> list[str]:
    return [key for key in on_modal.files if key.startswith("snapshots/")]


@pytest.mark.parametrize(
    ("request_to_modal", "what"),
    [
        (LOOKUP_OF_THE_VOLUME, LOOKUP_FOR_A_WRITE),
        (UPLOAD, f"'{OF_A_SNAPSHOT}scene.blend' was written to"),
    ],
)
def test_snapshot_whose_storage_modal_never_answers_stores_nothing_and_can_be_saved_again(
    storage: ModalVolumeStorage,
    on_modal: ModalStandIn,
    live_blender: LiveBlender,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    request_to_modal: str,
    what: str,
) -> None:
    monkeypatch.setenv(PORT_VARIABLE, str(live_blender.port))
    on_modal.never_answers = {request_to_modal}

    with short_patience():
        status = main(["snapshot", "--storage", STORAGE])

    assert status == 1
    printed = capsys.readouterr()
    assert printed.out == ""
    assert re.fullmatch(
        f"berd snapshot: {NO_ANSWER} {what} {re.escape(TRY_AGAIN)} "
        f"{re.escape(SAVE_AGAIN)}\n",
        printed.err,
    )
    assert snapshots(on_modal) == []

    on_modal.never_answers = set()
    assert main(["snapshot", "--storage", STORAGE]) == 0
    assert len(snapshots(on_modal)) == 2


def test_snapshot_whose_manifest_modal_never_takes_removes_the_scene_it_had_stored(
    storage: ModalVolumeStorage,
    on_modal: ModalStandIn,
    live_blender: LiveBlender,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(PORT_VARIABLE, str(live_blender.port))
    on_modal.never_takes = "manifest.json"

    with short_patience():
        status = main(["snapshot", "--storage", STORAGE])

    assert status == 1
    assert re.fullmatch(
        f"berd snapshot: {NO_ANSWER} '{OF_A_SNAPSHOT}manifest.json' was written to "
        f"{re.escape(TRY_AGAIN)} {re.escape(SAVE_AGAIN)}\n",
        capsys.readouterr().err,
    )
    assert snapshots(on_modal) == []


def test_snapshot_gives_up_removing_what_it_stored_from_a_modal_that_answers_nothing(
    storage: ModalVolumeStorage,
    on_modal: ModalStandIn,
    live_blender: LiveBlender,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(PORT_VARIABLE, str(live_blender.port))
    monkeypatch.setattr(snapshot, "REMOVE_SECONDS", PATIENCE)
    on_modal.never_takes = "manifest.json"
    on_modal.never_answers = {LIST}
    began = time.monotonic()

    with short_patience():
        status = main(["snapshot", "--storage", STORAGE])

    assert status == 1
    assert time.monotonic() - began < HANG_SECONDS / 2
    assert len(snapshots(on_modal)) == 1


class SubmitsBeforeModalFallsSilent:
    def __init__(self, storage: ModalVolumeStorage, on_modal: ModalStandIn) -> None:
        self.storage = storage
        self.on_modal = on_modal

    def check(self, job: JobSpec) -> None:
        pass

    def submit(self, job: JobSpec) -> str:
        self.storage.put(spec_key(JOB_ID), job.to_json().encode())
        self.on_modal.never_answers = {READ}
        return JOB_ID


def test_submit_whose_job_cannot_be_read_back_says_that_the_job_renders(
    storage: ModalVolumeStorage, on_modal: ModalStandIn
) -> None:
    manifest = Manifest(
        snapshot_id=SPEC.snapshot_id,
        created_at="2026-11-27T15:00:00+00:00",
        blender_version=SPEC.blender_version,
        source=None,
        scene="Scene",
        engine="CYCLES",
        frame_start=SPEC.frame_start,
        frame_end=SPEC.frame_end,
        frame_step=1,
        frame_rate=SPEC.frame_rate,
        resolution=(64, 36),
        size=0,
        sha256="",
        files=(),
        findings=(),
    )
    storage.put(manifest_key(SPEC.snapshot_id), manifest.to_json().encode())
    backend = SubmitsBeforeModalFallsSilent(storage, on_modal)

    with short_patience(), pytest.raises(OperationError) as failed:
        operations.submit(storage, backend, SPEC.snapshot_id)

    assert str(failed.value) == (
        f"Job {JOB_ID} is submitted and renders, and Modal did not answer when the "
        f"job was read back. Do not submit again: ask for the status of job {JOB_ID}."
    )
