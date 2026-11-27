import io
import os
import pickle
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path

import modal
import pytest
from modal.exception import NotFoundError
from PIL import Image

from blendercloud.backends.base import job_status
from blendercloud.backends.job_process import (
    CANCEL,
    RESULT,
    claim_key,
    closed_key,
)
from blendercloud.backends.local import LocalBackend
from blendercloud.core.job import (
    JobSpec,
    JobState,
    JobStatus,
    frame_key,
    job_prefix,
    video_key,
)
from blendercloud.core.modal_storage import (
    ModalStorageError,
    ModalVolumeStorage,
    NoLinkError,
)
from blendercloud.core.storage import (
    ObjectExistsError,
    ObjectNotFoundError,
    StoredObject,
)
from blendercloud.worker.render_chunk import scene_key

LINK_LIFETIME = timedelta(minutes=5)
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
    print("blendercloud-frame " + json.dumps(report), flush=True)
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

from blendercloud.cli import main
from blendercloud.core.modal_storage import ModalStorageError
from blendercloud.core.storage_setting import storage_named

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
NEEDS_A_TOKEN = (
    "Modal did not accept the request: Token missing. Could not authenticate client. "
    "If you have token credentials, see modal.com/docs/sdk/py/latest/config for setup "
    "help. If you are a new user, register an account at modal.com, then run "
    "`modal token new`. A storage in a Modal Volume needs a token of Modal: set "
    "MODAL_TOKEN_ID and MODAL_TOKEN_SECRET, or run `modal token new`."
)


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


def test_storage_is_the_name_of_its_volume_when_it_is_pickled() -> None:
    storage = ModalVolumeStorage("renders")

    pickled = pickle.dumps(storage)

    assert pickle.loads(pickled) == storage
    assert pickle.loads(pickled) != ModalVolumeStorage("other")
    assert hash(pickle.loads(pickled)) == hash(storage)
    assert repr(storage) == "ModalVolumeStorage(volume='renders')"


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

    assert completed.stdout.splitlines() == [NEEDS_A_TOKEN] * 7
    assert completed.stderr == f"bcloud status: {NEEDS_A_TOKEN}\n"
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

    assert completed.stderr == (
        "bcloud status: Modal did not accept the request: Token not found. "
        "A storage in a Modal Volume needs a token of Modal: set MODAL_TOKEN_ID and "
        "MODAL_TOKEN_SECRET, or run `modal token new`.\n"
    )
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
def test_key_that_is_the_start_of_other_keys_or_below_an_object_cannot_be_written(
    modal_volume_storage: ModalVolumeStorage, tmp_path: Path
) -> None:
    storage = modal_volume_storage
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
    assert list(storage.list("jobs/a/job.json/below/")) == []
    assert not exists(modal.Dict.from_name(storage.volume))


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
def test_link_says_how_to_fetch_the_object_while_no_links_are_served(
    modal_volume_storage: ModalVolumeStorage,
) -> None:
    storage = modal_volume_storage
    storage.put("jobs/a/video/render.mp4", b"video")

    with pytest.raises(NoLinkError) as refused:
        storage.link("jobs/a/video/render.mp4", LINK_LIFETIME)

    assert str(refused.value) == (
        "A storage in a Modal Volume gives no links yet. To fetch the object: "
        f"modal volume get {storage.volume} jobs/a/video/render.mp4"
    )


@pytest.mark.modal
def test_job_of_the_local_backend_renders_into_a_modal_volume(
    modal_volume_storage: ModalVolumeStorage,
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
    assert storage.get(video_key(job_id))[4:8] == b"ftyp"
    assert keys(storage, f"{job_prefix(job_id)}incoming/") == []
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
