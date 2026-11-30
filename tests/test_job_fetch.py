import signal
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from berd import job_fetch
from berd.cli import main
from berd.core.job import (
    JobSpec,
    cancel_key,
    error_key,
    frame_key,
    spec_key,
    video_key,
)
from berd.core.local_storage import LocalFolderStorage
from berd.core.storage import Storage
from berd.core.storage_setting import STORAGE_VARIABLE
from berd.operations import OperationError

JOB_ID = "5c07d2e9a1b4"
SPEC = JobSpec(
    snapshot_id="3f9a1c0b77e2",
    blender_version="5.2.5",
    frame_start=3,
    frame_end=8,
    frame_rate=24,
)
VIDEO = b"the video of the job"
PATIENCE = 0.3
HANG_SECONDS = 20
PIECE = 4

Berd = Callable[..., tuple[int, str, str]]


def frame(number: int) -> bytes:
    return f"frame {number} ".encode() * number


def store_job(
    storage: Storage, frames: range = SPEC.frames, video: bool = True
) -> None:
    storage.put(spec_key(JOB_ID), SPEC.to_json().encode())
    for number in frames:
        storage.put(frame_key(JOB_ID, number), frame(number))
    if video:
        storage.put(video_key(JOB_ID), VIDEO)


def files_in(folder: Path) -> dict[str, bytes]:
    return {
        path.relative_to(folder).as_posix(): path.read_bytes()
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


def names_in(folder: Path) -> list[str]:
    return sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*"))


def whole_job() -> dict[str, bytes]:
    frames = {f"frames/frame_{number:04d}.png": frame(number) for number in SPEC.frames}
    return {**frames, "render.mp4": VIDEO}


class Watched(LocalFolderStorage):
    """A storage folder that tells which files were fetched, and can be slow or fail."""

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.fetched: list[str] = []
        self.at_once = self.most_at_once = 0
        self.seconds_between_pieces = 0.0
        self.never_comes: str | None = None
        self.fails: str | None = None
        self.fails_when: Callable[[], bool] = lambda: True
        self.ctrl_c_comes_in: str | None = None
        self.all_came: set[str] = set()
        self.goes_on = threading.Event()
        self.seen_meanwhile: list[list[str]] = []
        self.looks_at: Path | None = None
        self.lock = threading.Lock()

    def get_file(
        self, key: str, destination: Path, arrived: Callable[[int], object] = print
    ) -> None:
        name = key.rpartition("/")[2]
        with self.lock:
            self.fetched.append(name)
            self.at_once += 1
            self.most_at_once = max(self.most_at_once, self.at_once)
        try:
            if name == self.fails:
                while not self.fails_when():
                    time.sleep(0.001)
                raise ConnectionResetError(f"The connection broke at {name}")
            if name == self.ctrl_c_comes_in:
                signal.pthread_kill(threading.main_thread().ident, signal.SIGINT)
            data = self.get(key)
            with destination.open("wb") as file:
                for start in range(0, len(data), PIECE):
                    if name == self.never_comes:
                        self.goes_on.wait(HANG_SECONDS)
                    file.write(data[start : start + PIECE])
                    file.flush()
                    if self.looks_at is not None:
                        self.seen_meanwhile.append(names_in(self.looks_at))
                    arrived(len(data[start : start + PIECE]))
                    if start + PIECE >= len(data):
                        self.all_came.add(name)
                    time.sleep(self.seconds_between_pieces)
        finally:
            with self.lock:
                self.at_once -= 1


@pytest.fixture
def storage(tmp_path: Path) -> Watched:
    watched = Watched(tmp_path / "storage")
    yield watched
    watched.goes_on.set()


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    return tmp_path / "fetched"


@pytest.fixture
def said() -> list[str]:
    return []


@pytest.fixture
def berd(capsys: pytest.CaptureFixture[str]) -> Berd:
    def run(*arguments: object) -> tuple[int, str, str]:
        exit_status = main([str(argument) for argument in arguments])
        captured = capsys.readouterr()
        return exit_status, captured.out, captured.err

    return run


def test_fetch_brings_every_frame_and_the_video_of_a_done_job_into_the_folder(
    storage: Watched, folder: Path, said: list[str]
) -> None:
    store_job(storage)

    last = job_fetch.fetch(storage, JOB_ID, folder, said.append)

    assert files_in(folder) == whole_job()
    assert names_in(folder) == ["frames", *sorted(whole_job())]
    assert last == f"{folder} has all 6 frames and the video of job {JOB_ID}."


def test_fetch_says_what_it_fetches_and_how_much_before_the_first_file(
    storage: Watched, folder: Path
) -> None:
    said: list[tuple[str, list[str]]] = []
    store_job(storage)

    job_fetch.fetch(
        storage, JOB_ID, folder, lambda line: said.append((line, list(storage.fetched)))
    )

    assert said[:2] == [
        (
            f"Job {JOB_ID} is done. "
            "Storage holds all 6 frames and the video of it, 284 bytes.",
            [],
        ),
        (f"Fetching 6 frames and the video, 284 bytes, into {folder}.", []),
    ]


def test_fetch_brings_the_files_of_a_job_from_every_storage(
    each_storage: Storage, folder: Path, said: list[str]
) -> None:
    store_job(each_storage)

    last = job_fetch.fetch(each_storage, JOB_ID, folder, said.append)

    assert files_in(folder) == whole_job()
    assert last == f"{folder} has all 6 frames and the video of job {JOB_ID}."


def test_fetch_leaves_out_the_files_that_are_in_the_folder_already(
    storage: Watched, folder: Path, said: list[str]
) -> None:
    store_job(storage)
    job_fetch.fetch(storage, JOB_ID, folder, said.append)
    del storage.fetched[:], said[:]

    last = job_fetch.fetch(storage, JOB_ID, folder, said.append)

    assert storage.fetched == []
    assert said == [
        f"Job {JOB_ID} is done. "
        "Storage holds all 6 frames and the video of it, 284 bytes.",
        f"All of that is in {folder} already.",
    ]
    assert last == f"{folder} has all 6 frames and the video of job {JOB_ID}."
    assert files_in(folder) == whole_job()


def test_fetch_goes_on_where_an_earlier_one_ended_and_fetches_again_what_is_not_whole(
    storage: Watched, folder: Path, said: list[str]
) -> None:
    store_job(storage)
    job_fetch.fetch(storage, JOB_ID, folder, said.append)
    (folder / "frames" / "frame_0004.png").write_bytes(frame(4)[:-1])
    (folder / "frames" / "frame_0007.png").unlink()
    (folder / "render.mp4").unlink()
    del storage.fetched[:], said[:]

    job_fetch.fetch(storage, JOB_ID, folder, said.append)

    assert sorted(storage.fetched) == ["frame_0004.png", "frame_0007.png", "render.mp4"]
    assert said[1] == (
        f"Fetching 2 frames and the video, 108 bytes, into {folder}. "
        "Left out, because already there: 4 frames."
    )
    assert files_in(folder) == whole_job()


@pytest.mark.parametrize(
    ("mark", "data", "state", "more"),
    [
        (None, b"", "is still rendering", " The same command fetches the rest later."),
        (error_key(JOB_ID), b"Blender crashed.", "failed", ""),
        (cancel_key(JOB_ID), b"", "was cancelled", ""),
    ],
)
def test_fetch_of_a_job_that_is_not_done_brings_what_is_stored_and_says_so(
    storage: Watched,
    folder: Path,
    said: list[str],
    mark: str | None,
    data: bytes,
    state: str,
    more: str,
) -> None:
    store_job(storage, frames=range(3, 6), video=False)
    if mark:
        storage.put(mark, data)

    last = job_fetch.fetch(storage, JOB_ID, folder, said.append)

    assert sorted(files_in(folder)) == [
        "frames/frame_0003.png",
        "frames/frame_0004.png",
        "frames/frame_0005.png",
    ]
    assert said[:2] == [
        f"Job {JOB_ID} {state}. Storage holds 3 of 6 frames of it, 96 bytes.",
        f"Fetching 3 frames, 96 bytes, into {folder}.",
    ]
    assert last == f"{folder} has 3 of 6 frames of job {JOB_ID}, which {state}.{more}"


def test_fetch_of_a_job_whose_frames_are_all_stored_says_that_its_video_is_not(
    storage: Watched, folder: Path, said: list[str]
) -> None:
    store_job(storage, video=False)

    last = job_fetch.fetch(storage, JOB_ID, folder, said.append)

    assert "render.mp4" not in files_in(folder)
    assert last == (
        f"{folder} has all 6 frames of job {JOB_ID}, which is still making its "
        "video. The same command fetches the rest later."
    )


def test_fetch_of_a_job_that_has_rendered_more_since_brings_the_rest(
    storage: Watched, folder: Path, said: list[str]
) -> None:
    store_job(storage, frames=range(3, 6), video=False)
    job_fetch.fetch(storage, JOB_ID, folder, said.append)
    store_job(storage)
    del storage.fetched[:]

    last = job_fetch.fetch(storage, JOB_ID, folder, said.append)

    assert sorted(storage.fetched) == [
        "frame_0006.png",
        "frame_0007.png",
        "frame_0008.png",
        "render.mp4",
    ]
    assert files_in(folder) == whole_job()
    assert last == f"{folder} has all 6 frames and the video of job {JOB_ID}."


def test_fetch_of_a_job_with_nothing_stored_fails_and_makes_no_folder(
    storage: Watched, folder: Path, said: list[str]
) -> None:
    store_job(storage, frames=range(0), video=False)

    with pytest.raises(OperationError) as failed:
        job_fetch.fetch(storage, JOB_ID, folder, said.append)

    assert str(failed.value) == (
        f"Storage holds no frame and no video of job {JOB_ID}, "
        "which is still rendering."
    )
    assert said == []
    assert not folder.exists()


def test_fetch_of_a_job_that_is_not_in_storage_fails_and_makes_no_folder(
    storage: Watched, folder: Path, said: list[str]
) -> None:
    with pytest.raises(OperationError, match=f"There is no job {JOB_ID}."):
        job_fetch.fetch(storage, JOB_ID, folder, said.append)

    assert not folder.exists()


def test_fetch_without_a_folder_takes_one_named_after_the_job_where_it_runs(
    storage: Watched, tmp_path: Path, said: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    store_job(storage)
    monkeypatch.chdir(tmp_path)

    last = job_fetch.fetch(storage, JOB_ID, None, said.append)

    folder = tmp_path / f"berd-{JOB_ID}"
    assert files_in(folder) == whole_job()
    assert last == f"{folder} has all 6 frames and the video of job {JOB_ID}."


def test_fetch_keeps_what_else_is_in_the_folder(
    storage: Watched, folder: Path, said: list[str]
) -> None:
    store_job(storage)
    (folder / "frames").mkdir(parents=True)
    (folder / "notes.txt").write_bytes(b"mine")
    (folder / "frames" / "frame_0001.png").write_bytes(b"of another job")

    job_fetch.fetch(storage, JOB_ID, folder, said.append)

    assert files_in(folder) == {
        **whole_job(),
        "notes.txt": b"mine",
        "frames/frame_0001.png": b"of another job",
    }


def test_file_is_in_the_folder_whole_or_not_at_all_while_it_comes(
    storage: Watched, folder: Path, said: list[str]
) -> None:
    store_job(storage, frames=range(3, 4), video=False)
    storage.looks_at = folder

    job_fetch.fetch(storage, JOB_ID, folder, said.append)

    assert len(storage.seen_meanwhile) == len(frame(3)) // PIECE
    for seen in storage.seen_meanwhile:
        [staging, staged] = [name for name in seen if name != "frames"]
        assert staging.startswith(".fetching-")
        assert staged == f"{staging}/frame_0003.png"
    assert names_in(folder) == ["frames", "frames/frame_0003.png"]


def test_fetch_takes_a_few_files_at_once_and_no_more(
    storage: Watched, folder: Path, said: list[str]
) -> None:
    store_job(storage)
    storage.seconds_between_pieces = 0.01

    job_fetch.fetch(storage, JOB_ID, folder, said.append)

    assert storage.most_at_once == job_fetch.FETCHED_AT_ONCE
    assert files_in(folder) == whole_job()


def test_fetch_tells_how_far_it_is_in_bytes_and_in_files(
    storage: Watched, folder: Path, said: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(job_fetch, "PROGRESS_SECONDS", 0)
    monkeypatch.setattr(job_fetch, "FETCHED_AT_ONCE", 1)
    store_job(storage, frames=range(3, 5), video=False)

    job_fetch.fetch(storage, JOB_ID, folder, said.append)

    first = [f"{done} of 56 bytes, 0 of 2 files" for done in range(4, 25, 4)]
    second = [f"{done} of 56 bytes, 1 of 2 files" for done in range(24, 57, 4)]
    assert said[2:] == [*first, *second, "56 of 56 bytes, 2 of 2 files"]


def test_fetch_tells_its_progress_only_every_few_seconds(
    storage: Watched, folder: Path, said: list[str]
) -> None:
    store_job(storage)

    job_fetch.fetch(storage, JOB_ID, folder, said.append)

    assert len(said) == 2


@pytest.mark.parametrize(
    ("done", "size", "told"),
    [
        (None, 7_076_543_210, "7.08 GB"),
        (610_000_000, 7_076_543_210, "0.61 of 7.08 GB"),
        (None, 57_950_000, "58.0 MB"),
        (None, 6_400_000, "6.4 MB"),
        (2_100, 12_345, "2.1 of 12.3 kB"),
        (None, 999, "999 bytes"),
        (0, 0, "0 of 0 bytes"),
    ],
)
def test_size_is_told_in_the_unit_of_the_whole(
    done: int | None, size: int, told: str
) -> None:
    assert job_fetch.of_size(done, size) == told


def test_file_of_which_no_byte_comes_ends_the_fetch_in_time(
    storage: Watched, folder: Path, said: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(job_fetch, "SILENT_SECONDS", PATIENCE)
    store_job(storage)
    storage.never_comes = "frame_0005.png"
    began = time.monotonic()

    with pytest.raises(OperationError) as failed:
        job_fetch.fetch(storage, JOB_ID, folder, said.append)

    assert time.monotonic() - began < HANG_SECONDS / 2
    assert str(failed.value) == (
        "No byte of frame_0005.png came for 0.3 seconds, so the fetch was ended."
    )
    whole = whole_job()
    del whole["frames/frame_0005.png"]
    assert files_in(folder) == whole
    assert names_in(folder) == ["frames", *sorted(whole)]
    assert said[-1] == (
        f"Ended after 6 of 7 files. What came is in {folder}, "
        "and the same command fetches the rest."
    )


def test_file_whose_bytes_keep_coming_may_take_longer_than_one_may_stand_still(
    storage: Watched, folder: Path, said: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(job_fetch, "SILENT_SECONDS", PATIENCE)
    store_job(storage, frames=range(8, 9), video=False)
    storage.seconds_between_pieces = PATIENCE / 3
    began = time.monotonic()

    job_fetch.fetch(storage, JOB_ID, folder, said.append)

    assert time.monotonic() - began > 2 * PATIENCE
    assert files_in(folder) == {"frames/frame_0008.png": frame(8)}


def test_file_that_fails_ends_the_fetch_and_the_files_that_were_coming_with_it(
    storage: Watched, folder: Path, said: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(job_fetch, "FETCHED_AT_ONCE", 2)
    store_job(storage)
    storage.fails = "frame_0004.png"
    storage.seconds_between_pieces = 0.05

    with pytest.raises(ConnectionResetError, match=r"broke at frame_0004\.png"):
        job_fetch.fetch(storage, JOB_ID, folder, said.append)

    assert storage.at_once == 0
    assert sorted(storage.fetched) == ["frame_0003.png", "frame_0004.png"]
    assert names_in(folder) == ["frames"]
    assert said[-1] == (
        f"Ended after 0 of 7 files. What came is in {folder}, "
        "and the same command fetches the rest."
    )


def test_fetch_that_ends_early_says_so_at_once_and_then_waits_for_what_was_coming(
    storage: Watched, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    coming_when_said: list[int] = []

    def say(line: str) -> None:
        if line.startswith("Ended after"):
            coming_when_said.append(storage.at_once)

    monkeypatch.setattr(job_fetch, "FETCHED_AT_ONCE", 2)
    store_job(storage)
    storage.fails = "frame_0004.png"
    storage.fails_when = lambda: storage.at_once == 2
    storage.seconds_between_pieces = 0.05

    with pytest.raises(ConnectionResetError):
        job_fetch.fetch(storage, JOB_ID, folder, say)

    assert coming_when_said == [1]
    assert storage.at_once == 0
    assert names_in(folder) == ["frames"]


def test_no_file_is_moved_to_its_name_after_the_fetch_has_said_how_many_came(
    storage: Watched, folder: Path, said: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(job_fetch, "FETCHED_AT_ONCE", 2)
    store_job(storage)
    storage.fails = "frame_0004.png"
    storage.fails_when = lambda: "frame_0003.png" in storage.all_came
    storage.seconds_between_pieces = 0.1

    with pytest.raises(ConnectionResetError):
        job_fetch.fetch(storage, JOB_ID, folder, said.append)

    assert said[-1] == (
        f"Ended after 0 of 7 files. What came is in {folder}, "
        "and the same command fetches the rest."
    )
    assert names_in(folder) == ["frames"]


def test_fetch_that_ctrl_c_ends_says_how_many_files_came_and_leaves_them_whole(
    storage: Watched, folder: Path, said: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(job_fetch, "FETCHED_AT_ONCE", 1)
    store_job(storage)
    storage.ctrl_c_comes_in = "frame_0005.png"
    storage.seconds_between_pieces = 0.05

    with pytest.raises(KeyboardInterrupt):
        job_fetch.fetch(storage, JOB_ID, folder, said.append)

    assert said[-1] == (
        f"Ended after 2 of 7 files. What came is in {folder}, "
        "and the same command fetches the rest."
    )
    assert storage.at_once == 0
    assert files_in(folder) == {
        "frames/frame_0003.png": frame(3),
        "frames/frame_0004.png": frame(4),
    }
    assert names_in(folder) == ["frames", *sorted(files_in(folder))]


def test_fetch_after_one_that_ended_early_brings_the_rest(
    storage: Watched, folder: Path, said: list[str]
) -> None:
    store_job(storage)
    storage.fails = "render.mp4"
    with pytest.raises(ConnectionResetError):
        job_fetch.fetch(storage, JOB_ID, folder, said.append)
    storage.fails = None
    del storage.fetched[:]

    job_fetch.fetch(storage, JOB_ID, folder, said.append)

    assert "render.mp4" in storage.fetched
    assert files_in(folder) == whole_job()
    assert names_in(folder) == ["frames", *sorted(whole_job())]


def test_fetch_command_prints_the_progress_on_stderr_and_one_line_with_the_folder(
    tmp_path: Path, folder: Path, berd: Berd
) -> None:
    store_job(LocalFolderStorage(tmp_path / "storage"))

    status, out, err = berd("fetch", JOB_ID, folder, "--storage", tmp_path / "storage")

    assert status == 0
    assert out == f"{folder} has all 6 frames and the video of job {JOB_ID}.\n"
    assert err == (
        f"Job {JOB_ID} is done. "
        "Storage holds all 6 frames and the video of it, 284 bytes.\n"
        f"Fetching 6 frames and the video, 284 bytes, into {folder}.\n"
    )
    assert files_in(folder) == whole_job()


def test_fetch_command_takes_the_storage_of_the_variable_and_a_folder_of_its_own(
    tmp_path: Path, berd: Berd, monkeypatch: pytest.MonkeyPatch
) -> None:
    store_job(LocalFolderStorage(tmp_path / "storage"))
    monkeypatch.setenv(STORAGE_VARIABLE, str(tmp_path / "storage"))
    monkeypatch.chdir(tmp_path)

    status, out, _ = berd("fetch", JOB_ID)

    folder = tmp_path / f"berd-{JOB_ID}"
    assert status == 0
    assert out == f"{folder} has all 6 frames and the video of job {JOB_ID}.\n"
    assert files_in(folder) == whole_job()


def test_fetch_command_of_a_job_that_is_not_in_storage_exits_1_and_says_so(
    tmp_path: Path, folder: Path, berd: Berd
) -> None:
    assert berd("fetch", JOB_ID, folder, "--storage", tmp_path / "storage") == (
        1,
        "",
        f"berd fetch: There is no job {JOB_ID}.\n",
    )
    assert not folder.exists()


def test_fetch_command_whose_folder_is_a_file_exits_1_and_fetches_nothing(
    tmp_path: Path, folder: Path, berd: Berd
) -> None:
    store_job(LocalFolderStorage(tmp_path / "storage"))
    folder.write_bytes(b"a file")

    status, out, err = berd("fetch", JOB_ID, folder, "--storage", tmp_path / "storage")

    assert (status, out) == (1, "")
    assert err.splitlines()[-1].startswith("berd fetch: ")
    assert str(folder) in err.splitlines()[-1]
    assert folder.read_bytes() == b"a file"
