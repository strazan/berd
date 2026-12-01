import base64
import io
import os
import pickle
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import modal
import pytest
from modal.exception import ConflictError, NotFoundError
from modal.volume import FileEntryType
from PIL import Image

from berd import operations
from berd.backends.base import job_status
from berd.backends.job_process import (
    CANCEL,
    RESULT,
    claim_key,
    closed_key,
)
from berd.backends.local import LocalBackend
from berd.core import modal_storage
from berd.core.job import (
    JobSpec,
    JobState,
    JobStatus,
    frame_key,
    job_prefix,
    video_key,
)
from berd.core.modal_sign_in import NO_TOKEN, TOKEN_REFUSED
from berd.core.modal_storage import (
    LINKS_FUNCTION,
    SIGNING_KEY,
    LinkLifetimeError,
    ModalStorageError,
    ModalVolumeStorage,
    NoLinkError,
    remove_staged,
    signature,
)
from berd.core.storage import (
    InvalidKeyError,
    ObjectExistsError,
    ObjectNotFoundError,
    StoredObject,
)
from berd.worker.render_chunk import scene_key

from .conftest import DecidesHere

LINK_LIFETIME = timedelta(minutes=5)
LONGEST_LINK_LIFETIME = timedelta(hours=24)
ONE_SECOND = timedelta(seconds=1)
SHORT_LINK_LIFETIME = timedelta(seconds=20)
WAIT_SECONDS = 120
SEVERAL_BLOCKS_BYTES = 20 * 1024 * 1024
SNAPSHOT_ID = "launch-20261127"
SPEC = JobSpec(
    snapshot_id=SNAPSHOT_ID,
    blender_version="5.2.5",
    frame_start=1,
    frame_end=2,
    frame_rate=24,
    chunk_size=1,
)
RECORD_VARIABLE = "STAND_IN_RECORD"
RENDERS_GRAY_FRAMES = """#!{python}
import json
import sys
from pathlib import Path

_, _, output, *frames = sys.argv[sys.argv.index("--") + 1 :]
Path(output).mkdir()
for frame in frames:
    image = Path(output) / f"{{frame}}.png"
    image.write_bytes(bytes.fromhex("{png}"))
    report = {{"frame": int(frame), "path": str(image), "scene_device": None}}
    print("berd-frame " + json.dumps(report), flush=True)
"""
NEVER_FINISHES = """#!{python}
import os
import time
from pathlib import Path

Path(os.environ["{record}"]).write_text(str(os.getpid()))
time.sleep({patience})
"""
WITHOUT_A_TOKEN = """
import sys
from pathlib import Path

from berd.cli import main
from berd.core.modal_storage import ModalStorageError
from berd.core.storage_setting import storage_named

storage = storage_named("modal://renders")
source = Path(sys.argv[1])
for work in (
    lambda: storage.put("jobs/a/job.json", b""),
    lambda: storage.create("jobs/a/claim", b""),
    lambda: storage.put_file("jobs/a/job.json", source),
    lambda: storage.get("jobs/a/job.json"),
    lambda: storage.get_file("jobs/a/job.json", source.with_name("destination")),
    lambda: storage.rename("jobs/a/job.json", "jobs/a/other.json"),
    lambda: storage.list(),
):
    try:
        work()
    except ModalStorageError as error:
        print(error)
sys.exit(main(["status", "abc", "--storage", "modal://renders"]))
"""


def gray_png() -> bytes:
    data = io.BytesIO()
    Image.new("RGB", (16, 16), (128, 128, 128)).save(data, format="PNG")
    return data.getvalue()


def wait_until(condition: Callable[[], bool], what: str) -> None:
    deadline = time.monotonic() + WAIT_SECONDS
    while not condition():
        if time.monotonic() > deadline:
            pytest.fail(f"Gave up waiting until {what}")
        time.sleep(0.2)


def keys(storage: ModalVolumeStorage, prefix: str = "") -> list[str]:
    return [stored.key for stored in storage.list(prefix)]


def is_running(process_id: int) -> bool:
    try:
        os.kill(process_id, 0)
    except ProcessLookupError:
        return False
    return True


def fetched(
    link: str, method: str = "GET", byte_range: str | None = None
) -> tuple[int, dict[str, str], bytes]:
    headers = {} if byte_range is None else {"Range": byte_range}
    request = urllib.request.Request(link, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=WAIT_SECONDS) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as refused:
        return refused.code, dict(refused.headers), refused.read()


def status_of(link: str, method: str = "GET") -> int:
    return fetched(link, method)[0]


def expiry_of(link: str) -> int:
    (expires,) = parse_qs(urlsplit(link).query)["expires"]
    return int(expires)


def exists(modal_object: modal.Volume | modal.Dict) -> bool:
    try:
        modal_object.hydrate()
    except NotFoundError:
        return False
    return True


@pytest.fixture
def stand_in(tmp_path: Path) -> Callable[[str], Path]:
    def write(script: str) -> Path:
        path = tmp_path / f"stand-in-{len(list(tmp_path.glob('stand-in-*')))}"
        path.write_text(
            script.format(
                python=sys.executable,
                png=gray_png().hex(),
                record=RECORD_VARIABLE,
                patience=WAIT_SECONDS,
            )
        )
        path.chmod(0o755)
        return path

    return write


@pytest.fixture
def started_jobs(modal_volume_storage: ModalVolumeStorage) -> Iterator[list[str]]:
    storage = modal_volume_storage
    storage.put(scene_key(SNAPSHOT_ID), b"scene")
    job_ids: list[str] = []
    yield job_ids
    for job_id in job_ids:
        LocalBackend(storage).cancel(job_id)
        wait_until(lambda job_id=job_id: closed_key(job_id) in keys(storage), "it ends")


@pytest.fixture
def writes_no_file(monkeypatch: pytest.MonkeyPatch) -> None:
    def stop(storage: ModalVolumeStorage, key: str, source: object) -> None:
        raise ConnectionResetError(f"Stopped before {key} was written")

    monkeypatch.setattr(ModalVolumeStorage, "_upload", stop)


class WithSomethingAtAKey(DecidesHere):
    """A Modal Volume as its requests answer for one key, with a Dict that decides here.

    `at_the_key` is what Modal finds there: nothing, a file, a folder, or the
    refusal Modal gives where a link stands.
    """

    def __init__(self, at_the_key: object = None) -> None:
        super().__init__("renders")
        object.__setattr__(self, "at_the_key", at_the_key)
        object.__setattr__(self, "uploaded", {})
        object.__setattr__(self, "upload_fails", None)

    def _volume_to_write(self) -> None:
        return None

    def _found(self, key: str) -> FileEntryType | None:
        if isinstance(self.at_the_key, Exception):
            raise self.at_the_key
        return self.at_the_key

    def _upload(self, key: str, source: Any) -> None:
        with modal_storage.writing(key):
            if self.upload_fails:
                raise self.upload_fails
            if isinstance(self.at_the_key, Exception):
                raise self.at_the_key
            if self.at_the_key is FileEntryType.DIRECTORY:
                raise ConflictError(f'path "/{key}" is a directory')
            self.uploaded[key] = source.getvalue()

    def _read(self, key: str, file: Any, arrived: Any = None) -> Any:
        if key not in self.uploaded:
            raise FileNotFoundError(key)
        file.write(self.uploaded[key])
        return file


A_LINK = ConflictError(
    'path "/jobs/a/claim" contains a symlink parent: "/jobs/a/claim"'
)


def test_create_is_decided_by_the_dict_and_then_written_as_a_file() -> None:
    storage = WithSomethingAtAKey()

    storage.create("jobs/a/claim", b"cancel")

    assert storage.created == {"jobs/a/claim": b"cancel"}
    assert storage.uploaded == {"jobs/a/claim": b"cancel"}
    with pytest.raises(ObjectExistsError):
        storage.create("jobs/a/claim", b"result")
    assert storage.get("jobs/a/claim") == b"cancel"


def test_create_where_a_file_is_decides_nothing() -> None:
    storage = WithSomethingAtAKey(FileEntryType.FILE)

    with pytest.raises(ObjectExistsError, match="already an object at 'jobs/a/claim'"):
        storage.create("jobs/a/claim", b"cancel")

    assert storage.created == {}
    assert storage.uploaded == {}


@pytest.mark.parametrize(
    "in_the_way", [FileEntryType.DIRECTORY, A_LINK], ids=["a folder", "a link"]
)
def test_create_where_the_key_can_be_no_file_is_decided_all_the_same_and_held_by_the_dict(
    in_the_way: object,
) -> None:
    storage = WithSomethingAtAKey(in_the_way)

    storage.create("jobs/a/claim", b"cancel")

    assert storage.created == {"jobs/a/claim": b"cancel"}
    assert storage.uploaded == {}
    assert storage.get("jobs/a/claim") == b"cancel"
    with pytest.raises(ObjectExistsError):
        storage.create("jobs/a/claim", b"result")
    assert storage.created == {"jobs/a/claim": b"cancel"}


def test_create_whose_key_stops_being_free_for_a_file_once_it_is_decided_stands() -> (
    None
):
    storage = WithSomethingAtAKey()
    object.__setattr__(
        storage, "upload_fails", ConflictError('path "/jobs/a/claim" is a directory')
    )

    storage.create("jobs/a/claim", b"cancel")

    assert storage.created == {"jobs/a/claim": b"cancel"}
    assert storage.get("jobs/a/claim") == b"cancel"


@pytest.mark.parametrize(
    "failure",
    [
        modal_storage.NoAnswerError("Modal did not answer within 60 seconds"),
        OSError("The connection was lost"),
    ],
)
def test_create_passes_on_what_is_no_refusal_of_a_file_at_the_key(
    failure: Exception,
) -> None:
    asked = WithSomethingAtAKey(failure)
    written = WithSomethingAtAKey()
    object.__setattr__(written, "upload_fails", failure)

    with pytest.raises(type(failure)):
        asked.create("jobs/a/claim", b"cancel")
    with pytest.raises(type(failure)):
        written.create("jobs/a/claim", b"cancel")

    assert asked.created == {}
    assert written.created == {"jobs/a/claim": b"cancel"}


def test_put_where_the_key_can_be_no_file_is_refused_as_before() -> None:
    storage = WithSomethingAtAKey(FileEntryType.DIRECTORY)

    with pytest.raises(ModalStorageError) as refused:
        storage.put("jobs/a/claim", b"cancel")

    assert str(refused.value) == (
        "'jobs/a/claim' cannot be an object beside the other keys: "
        'path "/jobs/a/claim" is a directory'
    )
    assert storage.created == {}


def test_objects_put_together_are_uploaded_one_after_the_other_or_not_at_all(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uploaded = []
    monkeypatch.setattr(
        ModalVolumeStorage,
        "_upload",
        lambda storage, key, source: uploaded.append((key, source.getvalue())),
    )
    storage = ModalVolumeStorage("renders")

    storage.put_all({"jobs/a/frames/1.png": b"one", "jobs/a/frames/2.png": b"two"})
    with pytest.raises(InvalidKeyError):
        storage.put_all({"jobs/a/frames/3.png": b"three", "../escape.bin": b"four"})

    assert uploaded == [
        ("jobs/a/frames/1.png", b"one"),
        ("jobs/a/frames/2.png", b"two"),
    ]


def test_storage_is_the_name_of_its_volume_when_it_is_pickled() -> None:
    storage = ModalVolumeStorage("renders")

    pickled = pickle.dumps(storage)

    assert pickle.loads(pickled) == storage
    assert pickle.loads(pickled) != ModalVolumeStorage("other")
    assert hash(pickle.loads(pickled)) == hash(storage)
    assert repr(storage) == "ModalVolumeStorage(volume='renders')"


def test_signature_of_a_link_differs_for_another_volume_key_expiry_or_signing_key() -> (
    None
):
    signed = signature(b"signing key", "renders", "jobs/a/video/render.mp4", 1795780000)

    assert len(signed) == 64
    assert signed not in {
        signature(b"signing key", "other", "jobs/a/video/render.mp4", 1795780000),
        signature(b"signing key", "renders", "jobs/b/video/render.mp4", 1795780000),
        signature(b"signing key", "renders", "jobs/a/video/render.mp4", 1795780001),
        signature(b"another key", "renders", "jobs/a/video/render.mp4", 1795780000),
        signature(b"signing key", "renders/jobs", "a/video/render.mp4", 1795780000),
    }
    assert signed == signature(
        b"signing key", "renders", "jobs/a/video/render.mp4", 1795780000
    )


def test_key_that_signs_links_is_kept_where_no_object_can_be() -> None:
    storage = ModalVolumeStorage("renders")

    for operation in (
        lambda: storage.get(SIGNING_KEY),
        lambda: storage.create(SIGNING_KEY, b"mine"),
        lambda: storage.put(SIGNING_KEY, b"mine"),
        lambda: storage.rename(SIGNING_KEY, "jobs/a/copy"),
        lambda: storage.link(SIGNING_KEY, LINK_LIFETIME),
    ):
        with pytest.raises(InvalidKeyError):
            operation()


def test_link_that_would_last_more_than_a_day_is_refused_before_modal_is_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    storage = ModalVolumeStorage("renders")

    with pytest.raises(LinkLifetimeError, match="at most 24 hours") as refused:
        storage.link("jobs/a/video/render.mp4", LONGEST_LINK_LIFETIME + ONE_SECOND)

    assert isinstance(refused.value, ValueError)
    assert isinstance(refused.value, OSError)


@pytest.mark.parametrize(
    ("key", "lifetime", "refusal"),
    [
        ("jobs/../secret", LINK_LIFETIME, InvalidKeyError),
        ("", LINK_LIFETIME, InvalidKeyError),
        ("jobs/a/video/render.mp4", timedelta(0), ValueError),
        ("jobs/a/video/render.mp4", -ONE_SECOND, ValueError),
    ],
)
def test_link_refuses_a_key_or_lifetime_that_is_not_one_before_modal_is_asked(
    key: str,
    lifetime: timedelta,
    refusal: type[Exception],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))

    with pytest.raises(refusal) as refused:
        ModalVolumeStorage("renders").link(key, lifetime)

    assert not isinstance(refused.value, OSError)


@pytest.mark.parametrize(
    "volume",
    ["renders", "Renders_2026.11-final", "a", "a" * 64],
)
def test_name_of_letters_digits_dots_dashes_and_underscores_is_a_volume(
    volume: str,
) -> None:
    assert ModalVolumeStorage(volume).volume == volume


@pytest.mark.parametrize(
    "volume",
    ["", "a" * 65, "my volume", "renders/2026", "/renders", "renders\n", "émile"],
)
def test_name_that_modal_would_refuse_is_refused_when_the_storage_is_made(
    volume: str,
) -> None:
    with pytest.raises(ModalStorageError, match="not the name of a Modal Volume"):
        ModalVolumeStorage(volume)


def test_file_to_put_is_looked_at_only_after_modal_took_the_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    storage = ModalVolumeStorage("renders")

    with pytest.raises(ModalStorageError) as refused:
        storage.put_file("jobs/a/video/render.mp4", tmp_path / "not-there.mp4")

    assert str(refused.value) == NO_TOKEN


def test_without_a_token_each_operation_and_a_command_say_how_to_give_one(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source.bin"
    source.write_bytes(b"from a file")
    without_a_token = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith("MODAL")
    }

    completed = subprocess.run(
        [sys.executable, "-c", WITHOUT_A_TOKEN, source],
        env={**without_a_token, "HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=WAIT_SECONDS,
    )

    assert completed.stdout.splitlines() == [NO_TOKEN] * 7
    assert completed.stderr == f"berd status: {NO_TOKEN}\n"
    assert completed.returncode == 1
    assert sorted(path.name for path in tmp_path.iterdir()) == ["source.bin"]


@pytest.mark.modal
def test_token_that_modal_does_not_know_is_told_in_one_line(tmp_path: Path) -> None:
    completed = subprocess.run(
        [sys.executable, "-c", WITHOUT_A_TOKEN, tmp_path / "source.bin"],
        env={
            **os.environ,
            "HOME": str(tmp_path),
            "MODAL_TOKEN_ID": "ak-0000000000000000000000",
            "MODAL_TOKEN_SECRET": "as-0000000000000000000000",
        },
        capture_output=True,
        text=True,
        timeout=WAIT_SECONDS,
    )

    refused = f"berd status: {TOKEN_REFUSED} Modal said: Token not found"
    assert completed.stderr.startswith(refused)
    assert completed.stderr.count("\n") == 1
    assert completed.returncode == 1


@pytest.mark.modal
def test_volume_and_dict_are_made_by_the_first_write_that_needs_them(
    modal_volume_storage: ModalVolumeStorage, tmp_path: Path
) -> None:
    storage = modal_volume_storage
    volume = modal.Volume.from_name(storage.volume)
    created = modal.Dict.from_name(storage.volume)

    assert list(storage.list()) == []
    assert list(storage.list("jobs/a/")) == []
    with pytest.raises(ObjectNotFoundError):
        storage.get("jobs/a/job.json")
    with pytest.raises(ObjectNotFoundError):
        storage.get_file("jobs/a/job.json", tmp_path / "destination")
    with pytest.raises(ObjectNotFoundError):
        storage.rename("jobs/a/job.json", "jobs/a/other.json")
    assert not exists(volume)
    assert not exists(created)

    storage.put("jobs/a/job.json", b"{}")
    storage.rename("jobs/a/job.json", "jobs/a/other.json")
    assert exists(volume)
    assert not exists(created)

    storage.create("jobs/a/claim", b"cancel")
    assert exists(created)
    assert keys(storage) == ["jobs/a/claim", "jobs/a/other.json"]


@pytest.mark.modal
def test_create_is_decided_although_its_creator_stopped_before_the_file_was_written(
    modal_volume_storage: ModalVolumeStorage,
    writes_no_file: None,
    tmp_path: Path,
) -> None:
    storage = modal_volume_storage
    destination = tmp_path / "destination"

    with pytest.raises(ConnectionResetError):
        storage.create("jobs/a/claim", b"cancel")

    assert storage.get("jobs/a/claim") == b"cancel"
    storage.get_file("jobs/a/claim", destination)
    assert destination.read_bytes() == b"cancel"
    with pytest.raises(ObjectExistsError):
        storage.create("jobs/a/claim", b"result")
    assert storage.get("jobs/a/claim") == b"cancel"


@pytest.mark.modal
def test_empty_object_whose_creator_stopped_is_still_an_object(
    modal_volume_storage: ModalVolumeStorage, writes_no_file: None
) -> None:
    storage = modal_volume_storage

    with pytest.raises(ConnectionResetError):
        storage.create("jobs/a/claim", b"")

    assert storage.get("jobs/a/claim") == b""
    with pytest.raises(ObjectExistsError):
        storage.create("jobs/a/claim", b"result")


@pytest.mark.modal
def test_object_whose_creator_stopped_before_the_file_was_written_can_be_renamed(
    modal_volume_storage: ModalVolumeStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = modal_volume_storage
    with monkeypatch.context() as stopped:
        stopped.setattr(ModalVolumeStorage, "_upload", lambda *arguments: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            storage.create("jobs/a/claim", b"cancel")

    storage.rename("jobs/a/claim", "jobs/a/claim")
    storage.rename("jobs/a/claim", "jobs/a/moved")

    assert list(storage.list()) == [StoredObject("jobs/a/moved", 6)]
    assert storage.get("jobs/a/moved") == b"cancel"
    with pytest.raises(ObjectNotFoundError):
        storage.get("jobs/a/claim")


@pytest.mark.modal
def test_key_can_be_created_again_once_its_object_was_renamed_away(
    modal_volume_storage: ModalVolumeStorage,
) -> None:
    storage = modal_volume_storage
    storage.create("jobs/a/claim", b"first")

    storage.rename("jobs/a/claim", "jobs/a/moved")

    with pytest.raises(ObjectNotFoundError):
        storage.get("jobs/a/claim")
    with pytest.raises(ObjectNotFoundError):
        storage.rename("jobs/a/claim", "jobs/a/claim")
    storage.create("jobs/a/claim", b"second")
    assert storage.get("jobs/a/claim") == b"second"
    assert storage.get("jobs/a/moved") == b"first"


@pytest.mark.modal
def test_object_put_over_a_created_one_is_the_one_that_is_read(
    modal_volume_storage: ModalVolumeStorage,
) -> None:
    storage = modal_volume_storage
    storage.create("jobs/a/claim", b"created")

    storage.put("jobs/a/claim", b"put")

    assert storage.get("jobs/a/claim") == b"put"
    with pytest.raises(ObjectExistsError):
        storage.create("jobs/a/claim", b"again")
    assert storage.get("jobs/a/claim") == b"put"


@pytest.mark.modal
def test_key_that_is_the_start_of_other_keys_or_below_an_object_is_no_file_and_is_created_in_the_dict_alone(
    modal_volume_storage: ModalVolumeStorage, tmp_path: Path
) -> None:
    storage = modal_volume_storage
    source = tmp_path / "source.bin"
    source.write_bytes(b"from a file")
    storage.put("jobs/a/job.json", b"{}")
    storage.put("frame.png", b"frame")

    no_files = ("jobs/a", "jobs", "jobs/a/job.json/below")
    for key in no_files:
        for write in (
            lambda key=key: storage.put(key, b"data"),
            lambda key=key: storage.put_file(key, source),
            lambda key=key: storage.rename("frame.png", key),
        ):
            with pytest.raises(ModalStorageError, match="beside the other keys"):
                write()
        with pytest.raises(ObjectNotFoundError):
            storage.get(key)
        with pytest.raises(ObjectNotFoundError):
            storage.rename(key, "moved.bin")

    as_they_were = [StoredObject("frame.png", 5), StoredObject("jobs/a/job.json", 2)]
    assert list(storage.list()) == as_they_were
    assert list(storage.list("jobs/a/job.json/below/")) == []
    assert not exists(modal.Dict.from_name(storage.volume))
    for key in no_files:
        storage.create(key, b"decided")
        with pytest.raises(ObjectExistsError):
            storage.create(key, b"again")
        assert storage.get(key) == b"decided"
    assert list(storage.list()) == as_they_were
    assert storage.get("jobs/a/job.json") == b"{}"


@pytest.mark.modal
def test_volume_of_version_1_is_not_written_to_and_nothing_is_created_in_it(
    modal_volume_storage: ModalVolumeStorage, tmp_path: Path
) -> None:
    storage = modal_volume_storage
    source = tmp_path / "source.bin"
    source.write_bytes(b"from a file")
    modal.Volume.objects.create(storage.volume, version=1)

    for write in (
        lambda: storage.put("jobs/a/job.json", b"{}"),
        lambda: storage.put_file("jobs/a/job.json", source),
        lambda: storage.create("jobs/a/claim", b"cancel"),
    ):
        with pytest.raises(ModalStorageError, match="has version v1, not v2"):
            write()

    assert list(storage.list()) == []
    with pytest.raises(ObjectNotFoundError):
        storage.get("jobs/a/claim")
    assert not exists(modal.Dict.from_name(storage.volume))


@pytest.mark.modal
def test_file_of_several_blocks_is_stored_moved_and_read_whole(
    modal_volume_storage: ModalVolumeStorage, tmp_path: Path
) -> None:
    storage = modal_volume_storage
    source, destination = tmp_path / "source.bin", tmp_path / "destination.bin"
    source.write_bytes(os.urandom(SEVERAL_BLOCKS_BYTES))

    storage.put_file("snapshots/a/files.tar.zst", source)
    storage.rename("snapshots/a/files.tar.zst", "snapshots/b/files.tar.zst")
    storage.get_file("snapshots/b/files.tar.zst", destination)

    assert destination.read_bytes() == source.read_bytes()
    assert list(storage.list()) == [
        StoredObject("snapshots/b/files.tar.zst", SEVERAL_BLOCKS_BYTES)
    ]
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "destination.bin",
        "source.bin",
    ]


@pytest.mark.modal
def test_file_copied_inside_the_volume_is_whole_under_both_keys(
    modal_volume_storage: ModalVolumeStorage, tmp_path: Path
) -> None:
    storage = modal_volume_storage
    source, destination = tmp_path / "source.bin", tmp_path / "destination.bin"
    source.write_bytes(os.urandom(SEVERAL_BLOCKS_BYTES))
    storage.put_file("snapshots/a/scene.blend", source)
    storage.put("jobs/j/job.json", b"{}")

    for _ in range(2):
        storage.copy("snapshots/a/scene.blend", "jobs/j/snapshots/a/scene.blend")
    storage.get_file("jobs/j/snapshots/a/scene.blend", destination)

    assert destination.read_bytes() == source.read_bytes()
    assert list(storage.list()) == [
        StoredObject("jobs/j/job.json", 2),
        StoredObject("jobs/j/snapshots/a/scene.blend", SEVERAL_BLOCKS_BYTES),
        StoredObject("snapshots/a/scene.blend", SEVERAL_BLOCKS_BYTES),
    ]
    with pytest.raises(ObjectNotFoundError):
        storage.copy("snapshots/b/scene.blend", "jobs/j/snapshots/b/scene.blend")


@pytest.mark.modal
def test_what_was_left_aside_in_a_folder_is_removed_and_its_objects_stay(
    modal_volume_storage: ModalVolumeStorage,
    leave_aside: Callable[[ModalVolumeStorage, str], str],
    left_aside: Callable[[ModalVolumeStorage, str], list[str]],
) -> None:
    storage = modal_volume_storage
    storage.put("jobs/a/job.json", b"{}")
    storage.put("jobs/a/frames/frame_0001.png", b"a frame")
    leave_aside(storage, "jobs/a")
    leave_aside(storage, "jobs/a")
    of_another_job = leave_aside(storage, "jobs/b")

    for _ in range(2):
        remove_staged(storage, "jobs/a")
    remove_staged(storage, "jobs/none")

    assert left_aside(storage, "jobs/a") == []
    assert left_aside(storage, "jobs/b") == [of_another_job]
    assert [stored.key for stored in storage.list()] == [
        "jobs/a/frames/frame_0001.png",
        "jobs/a/job.json",
    ]


@pytest.mark.modal
def test_get_file_that_fails_keeps_the_file_that_was_there(
    modal_volume_storage: ModalVolumeStorage, tmp_path: Path
) -> None:
    destination = tmp_path / "destination.bin"
    destination.write_bytes(b"previous")

    with pytest.raises(ObjectNotFoundError):
        modal_volume_storage.get_file("missing.bin", destination)

    assert destination.read_bytes() == b"previous"
    assert [path.name for path in tmp_path.iterdir()] == ["destination.bin"]


@pytest.mark.modal
def test_list_leaves_out_files_whose_names_are_not_keys(
    modal_volume_storage: ModalVolumeStorage,
) -> None:
    storage = modal_volume_storage
    storage.put("jobs/a/job.json", b"{}")
    with modal.Volume.from_name(storage.volume).batch_upload() as batch:
        batch.put_file(io.BytesIO(b"not ours"), "/jobs/a/notes of mine.txt")
        batch.put_file(io.BytesIO(b"not ours"), "/jobs/.hidden/job.json")

    assert list(storage.list()) == [StoredObject("jobs/a/job.json", 2)]
    assert list(storage.list("jobs/a/")) == [StoredObject("jobs/a/job.json", 2)]


@pytest.mark.modal
def test_link_opens_without_a_modal_token_and_serves_the_one_object(
    modal_volume_storage: ModalVolumeStorage, links_are_served: str
) -> None:
    storage = modal_volume_storage
    storage.put("jobs/a/video/render.mp4", b"video")
    storage.put("jobs/a/job.json", b"{}")

    link = storage.link("jobs/a/video/render.mp4", LINK_LIFETIME)

    without_a_token = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith("MODAL")
    }
    by_curl = subprocess.run(
        ["curl", "--silent", "--show-error", "--fail", link],
        env=without_a_token,
        capture_output=True,
        timeout=WAIT_SECONDS,
        check=True,
    )
    assert by_curl.stdout == b"video"
    status, headers, body = fetched(link)
    assert (status, body) == (200, b"video")
    assert headers["Content-Type"] == "video/mp4"
    assert headers["Content-Length"] == "5"
    address, _, query = link.partition("?")
    assert address == f"{links_are_served}/{storage.volume}/jobs/a/video/render.mp4"
    assert address.startswith("https://")
    for other in (
        f"{links_are_served}/{storage.volume}/jobs/a/job.json?{query}",
        f"{links_are_served}/{storage.volume}/jobs/a/video/?{query}",
        f"{links_are_served}/{storage.volume}/?{query}",
        f"{links_are_served}/{storage.volume}?{query}",
        f"{links_are_served}/?{query}",
        address,
        link[:-1] + ("0" if link[-1] != "0" else "1"),
    ):
        assert fetched(other)[::2] == (403, b"This link is not valid.\n")
    for method in ("PUT", "POST", "DELETE"):
        assert status_of(link, method) == 405
    assert status_of(link, "HEAD") == 200
    assert storage.get("jobs/a/video/render.mp4") == b"video"
    assert keys(storage) == ["jobs/a/job.json", "jobs/a/video/render.mp4"]


@pytest.mark.modal
def test_link_does_not_carry_the_key_that_signs_it(
    modal_volume_storage: ModalVolumeStorage, links_are_served: str
) -> None:
    storage = modal_volume_storage
    storage.put("jobs/a/video/render.mp4", b"video")

    link = storage.link("jobs/a/video/render.mp4", LINK_LIFETIME)

    signing_key = modal.Dict.from_name(storage.volume).get(SIGNING_KEY)
    assert len(signing_key) == 32
    _, headers, body = fetched(link[:-1] + ("0" if link[-1] != "0" else "1"))
    for told in (link, repr(headers), body.decode()):
        assert signing_key.hex() not in told
        assert base64.b64encode(signing_key).decode() not in told
        assert base64.urlsafe_b64encode(signing_key).decode() not in told
    (signed,) = parse_qs(urlsplit(link).query)["signature"]
    assert signed == signature(
        signing_key, storage.volume, "jobs/a/video/render.mp4", expiry_of(link)
    )
    assert storage.link("jobs/a/video/render.mp4", LINK_LIFETIME).startswith(
        link.partition("?")[0]
    )
    assert modal.Dict.from_name(storage.volume).get(SIGNING_KEY) == signing_key
    assert keys(storage) == ["jobs/a/video/render.mp4"]


@pytest.mark.modal
def test_link_cannot_be_given_a_later_expiry_and_stops_when_its_lifetime_is_over(
    modal_volume_storage: ModalVolumeStorage, links_are_served: str
) -> None:
    storage = modal_volume_storage
    storage.put("jobs/a/video/render.mp4", b"video")
    assert status_of(storage.link("jobs/a/video/render.mp4", LINK_LIFETIME)) == 200

    link = storage.link("jobs/a/video/render.mp4", SHORT_LINK_LIFETIME)

    expires = expiry_of(link)
    later = link.replace(f"expires={expires}", f"expires={expires + 3600}")
    assert status_of(link) == 200
    assert status_of(later) == 403
    wait_until(lambda: status_of(link) != 200, "the link has expired")
    assert time.time() >= expires
    assert fetched(link)[::2] == (410, b"This link has expired.\n")
    assert status_of(later) == 403


@pytest.mark.modal
def test_link_lasts_as_long_as_asked_for_and_less_than_a_second_longer(
    modal_volume_storage: ModalVolumeStorage, links_are_served: str
) -> None:
    storage = modal_volume_storage
    storage.put("jobs/a/video/render.mp4", b"video")
    lifetime = timedelta(minutes=5, milliseconds=1)

    before = time.time()
    link = storage.link("jobs/a/video/render.mp4", lifetime)
    after = time.time()

    assert expiry_of(link) >= before + lifetime.total_seconds()
    assert expiry_of(link) < after + lifetime.total_seconds() + 1


@pytest.mark.modal
def test_link_lasts_a_day_at_most(
    modal_volume_storage: ModalVolumeStorage, links_are_served: str
) -> None:
    storage = modal_volume_storage
    storage.put("jobs/a/video/render.mp4", b"video")

    link = storage.link("jobs/a/video/render.mp4", LONGEST_LINK_LIFETIME)

    assert status_of(link) == 200
    with pytest.raises(LinkLifetimeError, match="at most 24 hours"):
        storage.link("jobs/a/video/render.mp4", LONGEST_LINK_LIFETIME + ONE_SECOND)


@pytest.mark.modal
def test_link_of_one_volume_does_not_open_another(
    modal_volume_storage: ModalVolumeStorage, links_are_served: str
) -> None:
    storage = modal_volume_storage
    other = ModalVolumeStorage(f"{storage.volume}-other")
    try:
        for each in (storage, other):
            each.put("jobs/a/video/render.mp4", each.volume.encode())
        link = storage.link("jobs/a/video/render.mp4", LINK_LIFETIME)
        link_of_the_other = other.link("jobs/a/video/render.mp4", LINK_LIFETIME)

        moved = link.replace(f"/{storage.volume}/", f"/{other.volume}/")
        nowhere = link.replace(f"/{storage.volume}/", f"/{storage.volume}-none/")

        assert fetched(link)[::2] == (200, storage.volume.encode())
        assert fetched(link_of_the_other)[::2] == (200, other.volume.encode())
        assert status_of(moved) == 403
        assert fetched(nowhere)[::2] == (403, b"This link is not valid.\n")
        assert not exists(modal.Volume.from_name(f"{storage.volume}-none"))
        assert not exists(modal.Dict.from_name(f"{storage.volume}-none"))
        assert modal.Dict.from_name(storage.volume).get(
            SIGNING_KEY
        ) != modal.Dict.from_name(other.volume).get(SIGNING_KEY)
    finally:
        modal.Volume.objects.delete(other.volume, allow_missing=True)
        modal.Dict.objects.delete(other.volume, allow_missing=True)


@pytest.mark.modal
def test_links_stop_when_the_key_that_signed_them_is_taken_away(
    modal_volume_storage: ModalVolumeStorage, links_are_served: str
) -> None:
    storage = modal_volume_storage
    storage.put("jobs/a/video/render.mp4", b"video")
    link = storage.link("jobs/a/video/render.mp4", LINK_LIFETIME)
    assert status_of(link) == 200

    modal.Dict.from_name(storage.volume).pop(SIGNING_KEY)

    assert status_of(link) == 403
    new_link = storage.link("jobs/a/video/render.mp4", LINK_LIFETIME)
    assert fetched(new_link)[::2] == (200, b"video")
    assert status_of(link) == 403


@pytest.mark.modal
def test_link_to_an_object_that_was_removed_since_says_that_it_is_gone(
    modal_volume_storage: ModalVolumeStorage, links_are_served: str
) -> None:
    storage = modal_volume_storage
    storage.put("jobs/a/video/render.mp4", b"video")
    link = storage.link("jobs/a/video/render.mp4", LINK_LIFETIME)

    modal.Volume.from_name(storage.volume).remove_file("jobs/a/video/render.mp4")

    assert fetched(link)[::2] == (404, b"The object is gone.\n")


@pytest.mark.modal
def test_link_serves_an_object_whose_creator_stopped_before_the_file_was_written(
    modal_volume_storage: ModalVolumeStorage,
    links_are_served: str,
    writes_no_file: None,
) -> None:
    storage = modal_volume_storage
    with pytest.raises(ConnectionResetError):
        storage.create("jobs/a/claim", b"cancel")

    link = storage.link("jobs/a/claim", LINK_LIFETIME)

    status, headers, body = fetched(link)
    assert (status, body) == (200, b"cancel")
    assert headers["Content-Length"] == "6"
    assert headers["Content-Type"] == "application/octet-stream"
    assert fetched(link, byte_range="bytes=2-3")[::2] == (206, b"nc")


@pytest.mark.modal
def test_link_serves_a_part_of_a_file_of_several_blocks(
    modal_volume_storage: ModalVolumeStorage, links_are_served: str, tmp_path: Path
) -> None:
    storage = modal_volume_storage
    source = tmp_path / "render.mp4"
    data = os.urandom(SEVERAL_BLOCKS_BYTES)
    source.write_bytes(data)
    storage.put_file("jobs/a/video/render.mp4", source)
    link = storage.link("jobs/a/video/render.mp4", LINK_LIFETIME)
    block = 8 * 1024 * 1024

    across_blocks = fetched(link, byte_range=f"bytes={block - 3}-{block + 2}")
    the_end = fetched(link, byte_range="bytes=-7")
    whole = fetched(link)

    assert across_blocks[::2] == (206, data[block - 3 : block + 3])
    assert across_blocks[1]["Content-Range"] == (
        f"bytes {block - 3}-{block + 2}/{SEVERAL_BLOCKS_BYTES}"
    )
    assert the_end[::2] == (206, data[-7:])
    assert whole[0] == 200
    assert whole[2] == data
    assert whole[1]["Accept-Ranges"] == "bytes"


@pytest.mark.modal
def test_link_says_to_deploy_the_app_when_the_workspace_has_none_that_serves_links(
    modal_volume_storage: ModalVolumeStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = modal_volume_storage
    storage.put("jobs/a/video/render.mp4", b"video")
    monkeypatch.setattr(modal_storage, "LINKS_APP", f"{storage.volume}-no-app")

    with pytest.raises(NoLinkError) as refused:
        storage.link("jobs/a/video/render.mp4", LINK_LIFETIME)

    assert str(refused.value) == (
        f"The Modal app {storage.volume}-no-app serves the links of a storage in a "
        "Modal Volume, and this workspace has no such app, or one from before it "
        "served links. Deploy it: berd deploy"
    )
    assert not exists(modal.Dict.from_name(storage.volume))
    assert LINKS_FUNCTION == "links"


@pytest.mark.modal
def test_job_of_the_local_backend_renders_into_a_modal_volume(
    modal_volume_storage: ModalVolumeStorage,
    links_are_served: str,
    started_jobs: list[str],
    stand_in: Callable[[str], Path],
    ffmpeg: Path,
) -> None:
    storage = modal_volume_storage
    backend = LocalBackend(
        storage, blender=stand_in(RENDERS_GRAY_FRAMES), ffmpeg=ffmpeg
    )

    job_id = backend.submit(SPEC)
    started_jobs.append(job_id)
    wait_until(lambda: closed_key(job_id) in keys(storage), "the job has ended")

    assert job_status(storage, job_id) == JobStatus(JobState.DONE, 2, 2)
    assert storage.get(claim_key(job_id)) == RESULT
    assert claim_key(job_id) in keys(storage)
    assert storage.get(frame_key(job_id, 2)) == gray_png()
    assert keys(storage, f"{job_prefix(job_id)}incoming/") == []
    video = operations.fetch_video(storage, job_id, LINK_LIFETIME)
    status, headers, body = fetched(video["link"])
    assert status == 200
    assert headers["Content-Type"] == "video/mp4"
    assert body == storage.get(video_key(job_id))
    assert body[4:8] == b"ftyp"
    assert video["size"] == len(body)
    backend.cancel(job_id)
    assert job_status(storage, job_id) == JobStatus(JobState.DONE, 2, 2)


@pytest.mark.modal
def test_cancel_stops_a_job_of_the_local_backend_in_a_modal_volume(
    modal_volume_storage: ModalVolumeStorage,
    started_jobs: list[str],
    stand_in: Callable[[str], Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = modal_volume_storage
    record = tmp_path / "record"
    monkeypatch.setenv(RECORD_VARIABLE, str(record))
    backend = LocalBackend(storage, blender=stand_in(NEVER_FINISHES))
    job_id = backend.submit(SPEC)
    started_jobs.append(job_id)
    wait_until(lambda: record.is_file() and record.read_text(), "the render started")

    backend.cancel(job_id)

    assert backend.status(job_id) == JobStatus(JobState.CANCELLED, 0, 2)
    wait_until(lambda: closed_key(job_id) in keys(storage), "the job has ended")
    assert not is_running(int(record.read_text()))
    assert storage.get(claim_key(job_id)) == CANCEL
    assert backend.status(job_id) == JobStatus(JobState.CANCELLED, 0, 2)
