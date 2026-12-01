import os
import re
import time
from collections.abc import Sequence
from pathlib import Path

import pytest

from berd.backends import job_process
from berd.backends.base import job_status
from berd.backends.job_process import (
    CANCEL,
    LINK_FOUND,
    RESULT,
    Cancel,
    JobCancelledError,
    cancel_job,
    claim,
    claim_key,
    closed_key,
    new_staged_video_key,
    open_job,
    run_job,
    stitch_staged,
)
from berd.core.job import (
    JobError,
    JobSpec,
    JobState,
    JobStatus,
    cancel_key,
    frame_key,
    spec_key,
    video_key,
)
from berd.core.local_storage import LocalFolderStorage
from berd.core.mount_without_links import FolderWithoutLinks, MountWithoutLinks
from berd.core.storage import LinkInTheWayError, ObjectNotFoundError, StoredObject
from berd.worker.stitch import StitchError

NO_FFMPEG = "ffmpeg-must-not-start"
SPEC = JobSpec(
    snapshot_id="launch-20261126",
    blender_version="5.2.5",
    frame_start=1,
    frame_end=2,
    frame_rate=24,
)


class RecordsWrites(LocalFolderStorage):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.written: list[str] = []

    def put(self, key: str, data: bytes) -> None:
        self.written.append(key)
        super().put(key, data)


class RecordsReads(LocalFolderStorage):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.read: list[str] = []

    def get(self, key: str) -> bytes:
        self.read.append(key)
        return super().get(key)


class RecordsRequests(LocalFolderStorage):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.asked: list[str] = []

    def list(self, prefix: str = "") -> Sequence[StoredObject]:
        self.asked.append(f"list {prefix}")
        return super().list(prefix)

    def get(self, key: str) -> bytes:
        self.asked.append(f"get {key}")
        return super().get(key)

    def create(self, key: str, data: bytes) -> None:
        self.asked.append(f"create {key}")
        super().create(key, data)

    def put(self, key: str, data: bytes) -> None:
        self.asked.append(f"put {key}")
        super().put(key, data)


def runs_out_of_disk_space() -> str:
    raise OSError("No space left on device")


def sees_the_cancel() -> str:
    raise JobCancelledError


@pytest.fixture
def storage(tmp_path: Path) -> RecordsWrites:
    return RecordsWrites(tmp_path / "storage")


@pytest.fixture
def requests(tmp_path: Path) -> RecordsRequests:
    return RecordsRequests(tmp_path / "storage")


def test_job_whose_work_stops_with_an_unexpected_error_fails_with_the_error_and_its_type(
    storage: RecordsWrites,
) -> None:
    job_id = open_job(storage, SPEC)

    run_job(storage, job_id, runs_out_of_disk_space)

    assert job_status(storage, job_id) == JobStatus(
        JobState.FAILED, 0, 2, "OSError('No space left on device')"
    )
    assert storage.written[-1] == closed_key(job_id)


def test_job_whose_work_is_refused_below_a_link_fails_with_one_sentence_and_is_closed(
    storage: RecordsWrites,
) -> None:
    job_id = open_job(storage, SPEC)

    def refused() -> str:
        raise LinkInTheWayError(f"'jobs/{job_id}/called' is a link")

    run_job(storage, job_id, refused)

    assert job_status(storage, job_id) == JobStatus(JobState.FAILED, 0, 2, LINK_FOUND)
    assert storage.written[-2:] == [f"jobs/{job_id}/error.txt", closed_key(job_id)]
    assert LINK_FOUND == (
        "The job was stopped: its folder in the storage holds a link that berd did "
        "not make. berd writes nothing through a link, and nothing outside the "
        "folder of the job was changed. A scene that only renders makes no link "
        "there, so look at what this scene runs before you submit it again."
    )


def test_video_that_cannot_be_moved_to_its_key_below_a_link_fails_the_job_and_closes_it(
    tmp_path: Path,
) -> None:
    storage = FolderWithoutLinks(tmp_path / "storage")
    job_id, other = open_job(storage, SPEC), open_job(storage, SPEC)
    storage.put(video_key(other), b"the video of the other job")
    (storage.root / "jobs" / job_id / "video").symlink_to(f"../{other}/video")

    def stitched() -> str:
        staged = new_staged_video_key(job_id)
        storage.put(staged, b"the video of this job")
        return staged

    run_job(storage, job_id, stitched)

    assert job_status(storage, job_id) == JobStatus(JobState.FAILED, 0, 2, LINK_FOUND)
    assert storage.get(claim_key(job_id)) == RESULT
    assert storage.get(closed_key(job_id)) == b""
    assert storage.get(video_key(other)) == b"the video of the other job"
    assert job_status(storage, other).state is JobState.DONE


def test_error_and_the_close_of_a_job_are_written_where_links_stand_at_their_names(
    mount_without_links: MountWithoutLinks,
) -> None:
    storage = mount_without_links
    job_id, other = open_job(storage, SPEC), open_job(storage, SPEC)
    before = sorted(
        (stored.key, stored.size) for stored in storage.list(f"jobs/{other}/")
    )
    for name in ("claim", "error.txt", "closed", "cancelled"):
        (storage.files.root / "jobs" / job_id / name).symlink_to(f"../{other}/job.json")

    run_job(storage, job_id, runs_out_of_disk_space)

    assert job_status(storage, job_id) == JobStatus(
        JobState.FAILED, 0, 2, "OSError('No space left on device')"
    )
    assert storage.get(claim_key(job_id)) == RESULT
    assert storage.get(closed_key(job_id)) == b""
    assert (storage.files.root / "jobs" / job_id / "cancelled").is_symlink()
    assert before == sorted(
        (stored.key, stored.size) for stored in storage.list(f"jobs/{other}/")
    )
    assert storage.get(spec_key(other)) == SPEC.to_json().encode()


def test_job_process_marks_a_cancel_it_sees_before_it_closes_the_job(
    storage: RecordsWrites,
) -> None:
    job_id = open_job(storage, SPEC)
    assert claim(storage, job_id, CANCEL)
    storage.written.clear()

    run_job(storage, job_id, sees_the_cancel)

    assert storage.written == [cancel_key(job_id), closed_key(job_id)]


def test_cancel_of_a_cancelled_job_writes_nothing_so_the_time_it_ran_stays(
    storage: RecordsWrites, tmp_path: Path
) -> None:
    job_id = open_job(storage, SPEC)
    cancel_job(storage, job_id)
    a_minute_ago = time.time() - 60
    for stored in storage.list():
        os.utime(tmp_path / "storage" / stored.key, (a_minute_ago, a_minute_ago))
    storage.written.clear()

    cancel_job(storage, job_id)

    assert storage.written == []
    assert job_status(storage, job_id).seconds_running == 0


def test_job_process_that_sees_a_cancel_that_is_marked_only_closes_the_job(
    storage: RecordsWrites,
) -> None:
    job_id = open_job(storage, SPEC)
    cancel_job(storage, job_id)
    storage.written.clear()

    run_job(storage, job_id, sees_the_cancel)

    assert storage.written == [closed_key(job_id)]


def test_stitch_a_backend_starts_for_a_cancelled_job_is_refused_and_writes_nothing(
    storage: RecordsWrites,
) -> None:
    job_id = open_job(storage, SPEC)
    cancel_job(storage, job_id)
    before = [stored.key for stored in storage.list()]

    with pytest.raises(JobError, match=f"^Job {job_id} is cancelled"):
        stitch_staged(storage, job_id, NO_FFMPEG, new_staged_video_key(job_id))

    assert [stored.key for stored in storage.list()] == before
    assert job_status(storage, job_id) == JobStatus(JobState.CANCELLED, 0, 2)


def test_stitch_a_backend_starts_can_read_the_frames_from_another_storage(
    tmp_path: Path,
) -> None:
    storage = RecordsReads(tmp_path / "storage")
    frames_from = RecordsReads(tmp_path / "storage")
    job_id = open_job(storage, SPEC)
    for frame in SPEC.frames:
        storage.put(frame_key(job_id, frame), b"not an image")

    with pytest.raises(StitchError, match="2 of 2 frames cannot be used"):
        stitch_staged(
            storage,
            job_id,
            NO_FFMPEG,
            new_staged_video_key(job_id),
            frames_from=frames_from,
        )

    frames = [frame_key(job_id, frame) for frame in SPEC.frames]
    assert sorted(frames_from.read) == frames
    assert [key for key in storage.read if key in frames] == []
    assert spec_key(job_id) in storage.read


def test_video_that_nobody_claimed_the_job_for_finishes_nothing_to_a_cancel(
    storage: RecordsWrites,
) -> None:
    job_id = open_job(storage, SPEC)
    storage.put(video_key(job_id), b"put there with no claim")
    assert job_status(storage, job_id) == JobStatus(JobState.DONE, 2, 2)

    assert cancel_job(storage, job_id) is Cancel.CANCELLED

    assert storage.get(claim_key(job_id)) == CANCEL
    assert job_status(storage, job_id) == JobStatus(JobState.CANCELLED, 0, 2)


def test_job_process_has_the_claim_of_its_job_by_the_time_its_video_is_there(
    claim_at_each_video: LocalFolderStorage,
) -> None:
    storage = claim_at_each_video
    job_id = open_job(storage, SPEC)

    def stitched() -> str:
        staged = new_staged_video_key(job_id)
        storage.put(staged, b"the video")
        return staged

    run_job(storage, job_id, stitched)

    assert storage.claims == [RESULT]
    assert job_status(storage, job_id) == JobStatus(JobState.DONE, 2, 2)


BESIDE_THE_CLAIM = {
    "open": b"",
    "video/render.mp4": b"a video",
    "closed": b"",
    "error.txt": b"an error",
    "modal-call": b"fc-of-another",
    "frames/frame_0001.png": b"a frame",
    "frames/frame_0002.png": b"a frame",
    "estimate.json": b"{}",
}


@pytest.mark.parametrize("absent", [None, *BESIDE_THE_CLAIM])
@pytest.mark.parametrize("held", [None, CANCEL, RESULT])
def test_cancel_is_decided_by_the_claim_whatever_else_the_job_holds(
    storage: RecordsWrites, held: bytes | None, absent: str | None
) -> None:
    job_id = "3f9a1c0b77e2"
    storage.put(spec_key(job_id), SPEC.to_json().encode())
    for name, data in BESIDE_THE_CLAIM.items():
        if name != absent:
            storage.put(f"jobs/{job_id}/{name}", data)
    if held:
        assert claim(storage, job_id, held)

    told = cancel_job(storage, job_id)

    cancelled = held != RESULT
    assert (told is not Cancel.LEFT_ALONE) == cancelled
    assert storage.get(claim_key(job_id)) == (CANCEL if cancelled else RESULT)
    assert (cancel_key(job_id) in [s.key for s in storage.list()]) == cancelled
    assert (job_status(storage, job_id).state is JobState.CANCELLED) == cancelled


class ClaimedMeanwhile(LocalFolderStorage):
    """A storage folder where another claims the job between a cancel's look and its own claim."""

    def __init__(self, root: Path, another: bytes) -> None:
        super().__init__(root)
        self.another = another

    def create(self, key: str, data: bytes) -> None:
        super().create(key, self.another)
        super().create(key, data)


@pytest.mark.parametrize(
    ("another", "told", "state"),
    [
        (CANCEL, Cancel.CANCELLED, JobState.CANCELLED),
        (RESULT, Cancel.LEFT_ALONE, JobState.RENDERING),
    ],
    ids=["another cancel", "the job process"],
)
def test_cancel_whose_claim_another_got_first_goes_by_what_the_claim_holds(
    tmp_path: Path, another: bytes, told: Cancel, state: JobState
) -> None:
    storage = ClaimedMeanwhile(tmp_path / "storage", another)
    job_id = open_job(storage, SPEC)

    assert cancel_job(storage, job_id) is told

    assert storage.get(claim_key(job_id)) == another
    assert job_status(storage, job_id).state is state


def test_cancel_that_gets_the_claim_when_the_video_is_stitched_and_not_yet_claimed_wins(
    claim_at_each_video: LocalFolderStorage,
) -> None:
    """The last moment a cancel can come: the job process then moves no video and closes the job."""
    storage = claim_at_each_video
    job_id = open_job(storage, SPEC)
    staged = new_staged_video_key(job_id)

    def stitched_then_a_cancel_comes() -> str:
        storage.put(staged, b"the video")
        assert cancel_job(storage, job_id) is Cancel.CANCELLED
        return staged

    run_job(storage, job_id, stitched_then_a_cancel_comes)

    assert storage.claims == []
    assert job_status(storage, job_id) == JobStatus(JobState.CANCELLED, 0, 2)
    assert sorted(stored.key for stored in storage.list(f"jobs/{job_id}/")) == sorted(
        [
            cancel_key(job_id),
            claim_key(job_id),
            closed_key(job_id),
            staged,
            spec_key(job_id),
            f"jobs/{job_id}/open",
        ]
    )


class CancelledAtTheMove(LocalFolderStorage):
    """A storage folder where a cancel of the job comes when its video is about to be moved to its key."""

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.told: list[Cancel] = []

    def rename(self, source: str, destination: str) -> None:
        self.told.append(cancel_job(self, destination.split("/")[1]))
        super().rename(source, destination)


def test_cancel_that_comes_when_the_job_process_has_its_claim_leaves_the_job_to_end_as_done(
    tmp_path: Path,
) -> None:
    storage = CancelledAtTheMove(tmp_path / "storage")
    job_id = open_job(storage, SPEC)

    def stitched() -> str:
        staged = new_staged_video_key(job_id)
        storage.put(staged, b"the video")
        return staged

    run_job(storage, job_id, stitched)

    assert storage.told == [Cancel.LEFT_ALONE]
    assert job_status(storage, job_id) == JobStatus(JobState.DONE, 2, 2)
    assert storage.get(claim_key(job_id)) == RESULT
    assert cancel_key(job_id) not in [stored.key for stored in storage.list()]


PACKAGE = Path(job_process.__file__).parent.parent


def modules_that_name(function: str) -> set[str]:
    named = re.compile(rf"(?<![\w.]){function}\(|\bjob_process\.{function}\(")
    return {
        path.relative_to(PACKAGE).as_posix()
        for path in PACKAGE.rglob("*.py")
        if named.search(path.read_text())
    }


def test_video_comes_to_its_key_from_the_job_process_or_a_stitch_by_hand_and_from_nowhere_else() -> (
    None
):
    """A workstation finishes no job itself: a job from it goes through a backend.

    The job process of a backend moves the video it stitched to its key, and
    `berd-worker stitch` stores one there. Both claim the job first, and the
    tests of each hold that.
    """
    assert modules_that_name("video_key") == {
        "core/job.py",
        "worker/stitch.py",
        "backends/job_process.py",
        "job_fetch.py",
        "operations.py",
    }
    assert modules_that_name("run_job") == {
        "backends/job_process.py",
        "backends/local.py",
        "backends/modal_app.py",
    }
    assert modules_that_name("stitch") == {
        "worker/stitch.py",
        "worker/cli.py",
        "backends/job_process.py",
    }


def test_cancel_that_stopped_after_its_claim_is_finished_also_when_a_video_came_since(
    storage: RecordsWrites,
) -> None:
    job_id = open_job(storage, SPEC)
    assert claim(storage, job_id, CANCEL)
    storage.put(video_key(job_id), b"stitched by hand")
    assert job_status(storage, job_id) == JobStatus(JobState.DONE, 2, 2)

    cancel_job(storage, job_id)

    assert job_status(storage, job_id) == JobStatus(JobState.CANCELLED, 0, 2)


def test_cancel_of_a_job_that_renders_asks_the_storage_three_times(
    requests: RecordsRequests,
) -> None:
    job_id = open_job(requests, SPEC)
    requests.asked.clear()

    told = cancel_job(requests, job_id)

    assert told is Cancel.CANCELLED
    assert requests.asked == [
        f"list jobs/{job_id}/",
        f"create {claim_key(job_id)}",
        f"put {cancel_key(job_id)}",
    ]
    assert job_status(requests, job_id) == JobStatus(JobState.CANCELLED, 0, 2)


def test_cancel_of_a_cancelled_job_asks_the_storage_twice_and_tells_whether_it_is_closed(
    requests: RecordsRequests,
) -> None:
    job_id = open_job(requests, SPEC)
    cancel_job(requests, job_id)
    requests.asked.clear()

    assert cancel_job(requests, job_id) is Cancel.CANCELLED
    requests.put(closed_key(job_id), b"")
    requests.asked.clear()
    assert cancel_job(requests, job_id) is Cancel.CLOSED

    assert requests.asked == [f"list jobs/{job_id}/", f"get {claim_key(job_id)}"]


@pytest.mark.parametrize("with_a_video", [False, True], ids=["failed", "done"])
def test_cancel_of_a_job_that_has_its_result_asks_the_storage_twice_and_leaves_it_alone(
    requests: RecordsRequests, with_a_video: bool
) -> None:
    job_id = open_job(requests, SPEC)
    assert claim(requests, job_id, RESULT)
    if with_a_video:
        requests.put(video_key(job_id), b"the video")
    before = [stored.key for stored in requests.list()]
    requests.asked.clear()

    told = cancel_job(requests, job_id)

    assert told is Cancel.LEFT_ALONE
    assert requests.asked == [f"list jobs/{job_id}/", f"get {claim_key(job_id)}"]
    assert [stored.key for stored in requests.list()] == before


def test_cancel_of_a_job_that_no_backend_opened_claims_it_and_marks_it_as_any_job(
    requests: RecordsRequests,
) -> None:
    job_id = open_job(requests, SPEC)
    requests.delete(f"jobs/{job_id}/open")
    requests.asked.clear()

    told = cancel_job(requests, job_id)

    assert told is Cancel.CANCELLED
    assert requests.asked == [
        f"list jobs/{job_id}/",
        f"create {claim_key(job_id)}",
        f"put {cancel_key(job_id)}",
    ]
    assert job_status(requests, job_id) == JobStatus(JobState.CANCELLED, 0, 2)
    assert not claim(requests, job_id, RESULT)


def test_cancel_that_stopped_after_its_claim_marks_the_job_without_claiming_again(
    requests: RecordsRequests,
) -> None:
    job_id = open_job(requests, SPEC)
    assert claim(requests, job_id, CANCEL)
    requests.asked.clear()

    told = cancel_job(requests, job_id)

    assert told is Cancel.CANCELLED
    assert requests.asked == [
        f"list jobs/{job_id}/",
        f"get {claim_key(job_id)}",
        f"put {cancel_key(job_id)}",
    ]


def test_cancel_of_a_job_that_is_not_there_asks_the_storage_once_and_says_so(
    requests: RecordsRequests,
) -> None:
    with pytest.raises(ObjectNotFoundError, match="No object at 'jobs/5c07d2e9a1b4/"):
        cancel_job(requests, "5c07d2e9a1b4")

    assert requests.asked == ["list jobs/5c07d2e9a1b4/"]
