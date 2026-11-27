import io
import os
import pickle
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from azure.core.exceptions import ResourceNotFoundError
from PIL import Image

from blendercloud.backends.base import job_status
from blendercloud.backends.job_process import (
    CANCEL,
    RESULT,
    claim_key,
    closed_key,
)
from blendercloud.backends.local import LocalBackend
from blendercloud.core.azure_storage import AzureBlobStorage, split_container_url
from blendercloud.core.job import (
    JobSpec,
    JobState,
    JobStatus,
    frame_key,
    job_prefix,
    video_key,
)
from blendercloud.core.storage import ObjectNotFoundError
from blendercloud.worker.render_chunk import scene_key

LINK_LIFETIME = timedelta(minutes=5)
LONGEST_LINK_LIFETIME = timedelta(hours=24)
ONE_SECOND = timedelta(seconds=1)
CLOCK_DIFFERENCE_ALLOWED = timedelta(minutes=10)
WAIT_SECONDS = 60
REFUSED = 403
BLOCK_UPLOAD_BYTES = 70 * 1024 * 1024
SNAPSHOT_ID = "launch-20261126"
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


def gray_png() -> bytes:
    data = io.BytesIO()
    Image.new("RGB", (16, 16), (128, 128, 128)).save(data, format="PNG")
    return data.getvalue()


def wait_until(condition: Callable[[], bool], what: str) -> None:
    deadline = time.monotonic() + WAIT_SECONDS
    while not condition():
        if time.monotonic() > deadline:
            pytest.fail(f"Gave up waiting until {what}")
        time.sleep(0.02)


def status_of(request: urllib.request.Request | str) -> int:
    try:
        with urllib.request.urlopen(request) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code


def keys(storage: AzureBlobStorage, prefix: str = "") -> list[str]:
    return [stored.key for stored in storage.list(prefix)]


def is_running(process_id: int) -> bool:
    try:
        os.kill(process_id, 0)
    except ProcessLookupError:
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
def started_jobs(
    azure_storage_with_the_account_key: AzureBlobStorage,
) -> Iterator[list[str]]:
    storage = azure_storage_with_the_account_key
    storage.put(scene_key(SNAPSHOT_ID), b"scene")
    job_ids: list[str] = []
    yield job_ids
    for job_id in job_ids:
        LocalBackend(storage).cancel(job_id)
        wait_until(lambda job_id=job_id: closed_key(job_id) in keys(storage), "it ends")


def test_link_serves_the_one_object_and_does_nothing_else(
    azure_blob_storage: AzureBlobStorage,
) -> None:
    storage = azure_blob_storage
    storage.put("jobs/a/video/render.mp4", b"video")
    storage.put("jobs/b/video/render.mp4", b"another video")

    link = storage.link("jobs/a/video/render.mp4", LINK_LIFETIME)

    address, _, permission = link.partition("?")
    other = address.replace("jobs/a/", "jobs/b/")
    replace = urllib.request.Request(
        link, data=b"replaced", method="PUT", headers={"x-ms-blob-type": "BlockBlob"}
    )
    with urllib.request.urlopen(link) as response:
        assert response.read() == b"video"
    assert address == f"{storage.container_url}/jobs/a/video/render.mp4"
    assert status_of(address) != 200
    assert status_of(f"{other}?{permission}") == REFUSED
    assert status_of(replace) == REFUSED
    assert status_of(urllib.request.Request(link, method="DELETE")) == REFUSED
    assert (
        status_of(f"{storage.container_url}?restype=container&comp=list&{permission}")
        == REFUSED
    )
    assert storage.get("jobs/a/video/render.mp4") == b"video"
    assert parse_qs(permission)["sp"] == ["r"]
    assert parse_qs(permission)["sr"] == ["b"]


def test_link_stops_serving_the_object_when_its_lifetime_is_over(
    azure_blob_storage: AzureBlobStorage,
) -> None:
    storage = azure_blob_storage
    storage.put("jobs/a/video/render.mp4", b"video")

    link = storage.link("jobs/a/video/render.mp4", timedelta(seconds=1))

    assert status_of(link) == 200
    wait_until(lambda: status_of(link) != 200, "the link has expired")
    assert status_of(link) == REFUSED
    assert storage.get("jobs/a/video/render.mp4") == b"video"


def test_link_lasts_as_long_as_asked_for_and_less_than_a_second_longer(
    azure_blob_storage: AzureBlobStorage,
) -> None:
    storage = azure_blob_storage
    storage.put("jobs/a/video/render.mp4", b"video")

    asked = datetime.now(UTC)
    link = storage.link("jobs/a/video/render.mp4", LINK_LIFETIME)
    answered = datetime.now(UTC)

    (expiry,) = parse_qs(urlsplit(link).query)["se"]
    expires = datetime.fromisoformat(expiry)
    assert asked + LINK_LIFETIME <= expires <= answered + LINK_LIFETIME + ONE_SECOND


def test_link_lasts_a_day_at_most(azure_blob_storage: AzureBlobStorage) -> None:
    storage = azure_blob_storage
    storage.put("jobs/a/video/render.mp4", b"video")

    link = storage.link("jobs/a/video/render.mp4", LONGEST_LINK_LIFETIME)

    assert status_of(link) == 200
    with pytest.raises(ValueError, match="lifetime"):
        storage.link(
            "jobs/a/video/render.mp4", LONGEST_LINK_LIFETIME + timedelta(seconds=1)
        )


def test_link_made_with_the_account_key_is_signed_with_it(
    azure_storage_with_the_account_key: AzureBlobStorage,
) -> None:
    storage = azure_storage_with_the_account_key
    storage.put("jobs/a/video/render.mp4", b"video")

    link = storage.link("jobs/a/video/render.mp4", LINK_LIFETIME)

    assert not {"skoid", "sktid", "ske"} & set(parse_qs(urlsplit(link).query))


def test_link_made_with_an_identity_is_signed_with_a_key_of_that_identity(
    azure_storage_with_an_identity: AzureBlobStorage,
) -> None:
    storage = azure_storage_with_an_identity
    storage.put("jobs/a/video/render.mp4", b"video")

    asked = datetime.now(UTC)
    link = storage.link("jobs/a/video/render.mp4", LINK_LIFETIME)

    permission = parse_qs(urlsplit(link).query)
    (key_valid_from,) = permission["skt"]
    assert storage.account_key is None
    assert {"skoid", "sktid"} <= set(permission)
    assert permission["ske"] == permission["se"]
    assert datetime.fromisoformat(key_valid_from) <= asked - CLOCK_DIFFERENCE_ALLOWED
    assert permission["spr"] == ["https"]


@pytest.mark.parametrize(
    ("key", "content_type"),
    [
        ("jobs/a/video/render.mp4", "video/mp4"),
        ("jobs/a/frames/frame_0001.png", "image/png"),
        ("jobs/a/job.json", "application/json"),
        ("snapshots/a/scene.blend", "application/octet-stream"),
        ("snapshots/a/files.tar.zst", "application/octet-stream"),
        ("snapshots/a/files.tar.gz", "application/octet-stream"),
    ],
)
def test_link_tells_what_kind_of_file_it_serves(
    azure_blob_storage: AzureBlobStorage, key: str, content_type: str
) -> None:
    storage = azure_blob_storage
    storage.put(f"incoming/{key}", b"data")
    storage.rename(f"incoming/{key}", key)

    with urllib.request.urlopen(storage.link(key, LINK_LIFETIME)) as response:
        assert response.headers["Content-Type"] == content_type


def test_put_file_replaces_an_existing_object(
    azure_blob_storage: AzureBlobStorage, tmp_path: Path
) -> None:
    storage = azure_blob_storage
    source = tmp_path / "source.bin"
    source.write_bytes(b"second render")
    storage.put("jobs/a/video/render.mp4", b"first render")

    storage.put_file("jobs/a/video/render.mp4", source)

    assert storage.get("jobs/a/video/render.mp4") == b"second render"


def test_rename_of_a_missing_object_onto_its_own_key_says_that_it_is_missing(
    azure_blob_storage: AzureBlobStorage,
) -> None:
    with pytest.raises(ObjectNotFoundError):
        azure_blob_storage.rename("missing.bin", "missing.bin")

    assert keys(azure_blob_storage) == []


def test_file_that_takes_several_requests_is_stored_moved_and_read_whole(
    azure_blob_storage: AzureBlobStorage, tmp_path: Path
) -> None:
    storage = azure_blob_storage
    source, destination = tmp_path / "source.bin", tmp_path / "destination.bin"
    source.write_bytes(bytes(range(256)) * (BLOCK_UPLOAD_BYTES // 256))

    storage.put_file("incoming/files.tar.zst", source)
    storage.rename("incoming/files.tar.zst", "snapshots/a/files.tar.zst")
    storage.get_file("snapshots/a/files.tar.zst", destination)

    assert destination.read_bytes() == source.read_bytes()
    assert [(stored.key, stored.size) for stored in storage.list()] == [
        ("snapshots/a/files.tar.zst", BLOCK_UPLOAD_BYTES)
    ]


def test_list_leaves_out_blobs_whose_names_are_not_keys(
    azure_blob_storage: AzureBlobStorage,
) -> None:
    storage = azure_blob_storage
    storage.put("frames/0001.png", b"frame")
    for name in ("notes for later.txt", "frames/.hidden", "frames//0002.png"):
        storage._container.upload_blob(name, b"")

    assert keys(storage) == ["frames/0001.png"]
    assert keys(storage, "frames/") == ["frames/0001.png"]


def test_container_that_does_not_exist_is_not_reported_as_a_missing_object(
    azure_blob_storage: AzureBlobStorage,
) -> None:
    storage = AzureBlobStorage(
        f"{azure_blob_storage.container_url}-missing", azure_blob_storage.account_key
    )

    for call in (
        lambda: storage.get("job.json"),
        lambda: storage.rename("job.json", "renamed.json"),
        lambda: storage.link("job.json", LINK_LIFETIME),
        lambda: storage.list(),
        lambda: storage.put("job.json", b"{}"),
    ):
        with pytest.raises(ResourceNotFoundError):
            call()


def test_storage_is_its_settings_when_it_is_pickled_and_hides_the_account_key(
    azure_storage_with_the_account_key: AzureBlobStorage,
) -> None:
    storage = azure_storage_with_the_account_key
    storage.put("job.json", b"{}")

    copy = pickle.loads(pickle.dumps(storage))

    assert copy == storage
    assert copy.get("job.json") == b"{}"
    assert vars(copy) == {
        "container_url": storage.container_url,
        "account_key": storage.account_key,
    }
    assert storage.account_key not in repr(storage)
    assert storage.container_url in repr(storage)


@pytest.mark.parametrize(
    ("container_url", "account_url", "container"),
    [
        (
            "https://studio.blob.core.windows.net/alice",
            "https://studio.blob.core.windows.net",
            "alice",
        ),
        (
            "http://127.0.0.1:10000/devstoreaccount1/alice",
            "http://127.0.0.1:10000/devstoreaccount1",
            "alice",
        ),
    ],
)
def test_address_of_a_container_is_the_address_of_the_account_and_a_name(
    container_url: str, account_url: str, container: str
) -> None:
    assert split_container_url(container_url) == (account_url, container)
    assert AzureBlobStorage(container_url).container_url == container_url


@pytest.mark.parametrize(
    "container_url",
    [
        "",
        "alice",
        "studio.blob.core.windows.net/alice",
        "https://studio.blob.core.windows.net",
        "https://studio.blob.core.windows.net/",
        "https://studio.blob.core.windows.net/alice/",
        "https://studio.blob.core.windows.net/alice?sv=2026-10-06&sig=secret",
        "https://studio.blob.core.windows.net/alice#frames",
        "file:///home/alice/blendercloud",
        "ftp://studio.blob.core.windows.net/alice",
        "https:///alice",
    ],
)
def test_address_that_is_not_a_container_is_refused(container_url: str) -> None:
    with pytest.raises(ValueError, match="container"):
        AzureBlobStorage(container_url)


def test_job_of_the_local_backend_renders_into_azure_blob_storage(
    azure_storage_with_the_account_key: AzureBlobStorage,
    started_jobs: list[str],
    stand_in: Callable[[str], Path],
    ffmpeg: Path,
) -> None:
    storage = azure_storage_with_the_account_key
    backend = LocalBackend(
        storage, blender=stand_in(RENDERS_GRAY_FRAMES), ffmpeg=ffmpeg
    )

    job_id = backend.submit(SPEC)
    started_jobs.append(job_id)
    wait_until(lambda: closed_key(job_id) in keys(storage), "the job has ended")

    assert job_status(storage, job_id) == JobStatus(JobState.DONE, 2, 2)
    assert storage.get(claim_key(job_id)) == RESULT
    assert storage.get(frame_key(job_id, 2)) == gray_png()
    assert keys(storage, f"{job_prefix(job_id)}incoming/") == []
    link = storage.link(video_key(job_id), LINK_LIFETIME)
    with urllib.request.urlopen(link) as response:
        assert response.headers["Content-Type"] == "video/mp4"
        assert response.read() == storage.get(video_key(job_id))
    backend.cancel(job_id)
    assert job_status(storage, job_id) == JobStatus(JobState.DONE, 2, 2)


def test_cancel_stops_a_job_of_the_local_backend_in_azure_blob_storage(
    azure_storage_with_the_account_key: AzureBlobStorage,
    started_jobs: list[str],
    stand_in: Callable[[str], Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = azure_storage_with_the_account_key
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
