import http.server
import threading
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from types import SimpleNamespace

import modal
import pytest
from modal._utils.blob_utils import BLOCK_SIZE
from modal.exception import InternalError, NotFoundError
from modal_proto import api_pb2

from berd import job_fetch
from berd.core import modal_storage
from berd.core.job import JobSpec, frame_key, spec_key, video_key
from berd.core.modal_storage import ModalVolumeStorage

VOLUME = "renders"
KEY = "jobs/a/frames/frame_0001.png"
THREE_BLOCKS = bytes(range(256)) * (2 * BLOCK_SIZE // 256) + b"the third block"
PIECE = 64 * 1024
JOB_ID = "5c07d2e9a1b4"
SPEC = JobSpec(
    snapshot_id="3f9a1c0b77e2",
    blender_version="5.2.5",
    frame_start=1,
    frame_end=2,
    frame_rate=24,
)
FRAME = b"a frame of five pieces" * (5 * PIECE // 22)
SLOW_SECONDS = 0.2
SOON_SECONDS = 1.0


class Stopped(Exception):
    pass


class ModalOnThisMachine:
    """Stands in for Modal's servers, for the Modal client itself.

    The client asks it for the files of a Volume and for the addresses of the
    blocks of a file, and reads each block from it over HTTP, as it does from
    Modal. So what the client does with a read is the client's own code.
    """

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.blocks_asked_for: list[tuple[str, int]] = []
        self.slow: set[str] = set()
        self.fails: str | None = None
        self.VolumeListFiles2 = SimpleNamespace(unary_stream=self.listed)
        on_modal = self

        class Blocks(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                index, _, key = self.path.lstrip("/").partition("/")
                on_modal.blocks_asked_for.append((key, int(index)))
                start = int(index) * BLOCK_SIZE
                block = on_modal.files[key][start : start + BLOCK_SIZE]
                self.send_response(200)
                self.send_header("Content-Length", str(len(block)))
                self.end_headers()
                try:
                    for piece in range(0, len(block), PIECE):
                        self.wfile.write(block[piece : piece + PIECE])
                        if key in on_modal.slow:
                            time.sleep(SLOW_SECONDS)
                except OSError:
                    pass

            def log_message(self, *_: object) -> None:
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Blocks)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    async def VolumeGetFile2(
        self, request: api_pb2.VolumeGetFile2Request
    ) -> api_pb2.VolumeGetFile2Response:
        if request.path == self.fails:
            raise InternalError(f"Modal has an error of its own for {request.path}")
        if request.path not in self.files:
            raise NotFoundError(f"No file {request.path}")
        size = len(self.files[request.path])
        address = f"http://127.0.0.1:{self.server.server_address[1]}"
        blocks = range(max(1, -(-size // BLOCK_SIZE)))
        return api_pb2.VolumeGetFile2Response(
            get_urls=[f"{address}/{block}/{request.path}" for block in blocks],
            size=size,
            start=0,
            len=size,
        )

    async def listed(
        self, request: api_pb2.VolumeListFiles2Request
    ) -> AsyncIterator[api_pb2.VolumeListFiles2Response]:
        folder = request.path.strip("/")
        entries = [
            api_pb2.FileEntry(
                path=key,
                type=api_pb2.FileEntry.FileType.FILE,
                mtime=1_796_000_000,
                size=len(data),
            )
            for key, data in sorted(self.files.items())
            if key.startswith(f"{folder}/")
        ]
        if not entries:
            raise NotFoundError(f"No folder {folder}")
        yield api_pb2.VolumeListFiles2Response(entries=entries)

    def asked_for_twice(self) -> list[tuple[str, int]]:
        asked = self.blocks_asked_for
        return sorted({block for block in asked if asked.count(block) > 1})


@pytest.fixture
def on_modal(monkeypatch: pytest.MonkeyPatch) -> Iterator[ModalOnThisMachine]:
    on_modal = ModalOnThisMachine()
    volume = modal.Volume._new_hydrated(
        "vo-on-this-machine",
        SimpleNamespace(_stub=on_modal, _snapshotted=False),
        api_pb2.VolumeMetadata(
            name=VOLUME, version=api_pb2.VolumeFsVersion.VOLUME_FS_VERSION_V2
        ),
    )
    created = SimpleNamespace(get=lambda key: None)
    monkeypatch.setattr(modal_storage, "volume_named", lambda name, create: volume)
    monkeypatch.setattr(modal_storage, "created_in", lambda name, create: created)
    yield on_modal
    on_modal.server.shutdown()
    on_modal.server.server_close()


@pytest.fixture
def storage(on_modal: ModalOnThisMachine) -> ModalVolumeStorage:
    on_modal.files[KEY] = THREE_BLOCKS
    return ModalVolumeStorage(VOLUME)


def test_modal_client_reads_every_block_of_a_file_once_and_tells_its_bytes(
    storage: ModalVolumeStorage, on_modal: ModalOnThisMachine, tmp_path: Path
) -> None:
    counts: list[int] = []

    storage.get_file(KEY, tmp_path / "frame", counts.append)

    assert (tmp_path / "frame").read_bytes() == THREE_BLOCKS
    assert sum(counts) == len(THREE_BLOCKS)
    assert sorted(on_modal.blocks_asked_for) == [(KEY, 0), (KEY, 1), (KEY, 2)]


def test_read_that_is_stopped_ends_at_once_and_asks_for_no_block_again(
    storage: ModalVolumeStorage, on_modal: ModalOnThisMachine, tmp_path: Path
) -> None:
    stopped = Stopped()
    stopped_at: list[float] = []
    every_block = [(KEY, 0), (KEY, 1), (KEY, 2)]
    on_modal.slow = {KEY}

    def stop_once_every_block_is_asked_for(count: int) -> None:
        if stopped_at or sorted(on_modal.blocks_asked_for) == every_block:
            stopped_at.append(time.monotonic())
            raise stopped

    with pytest.raises(Stopped) as failed:
        storage.get_file(KEY, tmp_path / "frame", stop_once_every_block_is_asked_for)
    ended_at = time.monotonic()

    assert ended_at - stopped_at[0] < SOON_SECONDS
    assert failed.value is stopped
    assert sorted(on_modal.blocks_asked_for) == every_block
    assert list(tmp_path.iterdir()) == []


def test_read_after_one_that_was_stopped_brings_the_file_whole(
    storage: ModalVolumeStorage, on_modal: ModalOnThisMachine, tmp_path: Path
) -> None:
    def stop(count: int) -> None:
        raise Stopped

    with pytest.raises(Stopped):
        storage.get_file(KEY, tmp_path / "frame", stop)
    storage.get_file(KEY, tmp_path / "frame")

    assert (tmp_path / "frame").read_bytes() == THREE_BLOCKS
    assert storage.get(KEY) == THREE_BLOCKS


def store_job(on_modal: ModalOnThisMachine) -> None:
    on_modal.files = {
        spec_key(JOB_ID): SPEC.to_json().encode(),
        frame_key(JOB_ID, 1): FRAME,
        frame_key(JOB_ID, 2): THREE_BLOCKS,
        video_key(JOB_ID): b"the video",
    }


def test_fetch_brings_a_job_through_the_modal_client(
    on_modal: ModalOnThisMachine, tmp_path: Path
) -> None:
    store_job(on_modal)
    said: list[str] = []

    last = job_fetch.fetch(ModalVolumeStorage(VOLUME), JOB_ID, tmp_path, said.append)

    assert last == f"{tmp_path} has all 2 frames and the video of job {JOB_ID}."
    assert (tmp_path / "frames" / "frame_0001.png").read_bytes() == FRAME
    assert (tmp_path / "frames" / "frame_0002.png").read_bytes() == THREE_BLOCKS
    assert (tmp_path / "render.mp4").read_bytes() == b"the video"
    assert on_modal.asked_for_twice() == []


def test_fetch_that_ends_early_stops_its_reads_at_once_and_asks_for_no_block_again(
    on_modal: ModalOnThisMachine, tmp_path: Path
) -> None:
    store_job(on_modal)
    on_modal.slow = {frame_key(JOB_ID, 1), frame_key(JOB_ID, 2)}
    on_modal.fails = video_key(JOB_ID)
    said: list[str] = []

    began = time.monotonic()
    with pytest.raises(InternalError, match="an error of its own"):
        job_fetch.fetch(ModalVolumeStorage(VOLUME), JOB_ID, tmp_path, said.append)

    assert time.monotonic() - began < SOON_SECONDS
    assert said[-1].startswith("Ended after 0 of 3 files.")
    assert on_modal.asked_for_twice() == []
    assert sorted(path.name for path in tmp_path.rglob("*")) == ["frames"]
