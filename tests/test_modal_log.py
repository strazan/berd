import re
from datetime import UTC, datetime, timedelta

import pytest

from berd.backends.modal_log import of_chunk, region_of_this_container, say
from berd.core.job import Chunk

LINE = re.compile(
    r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}\+00:00) berd job (\S+): (.+)\n"
)


def test_line_for_the_log_starts_with_the_time_in_utc_and_names_the_job(
    capsys: pytest.CaptureFixture[str],
) -> None:
    before = datetime.now(UTC)

    say("5c07d2e9a1b4", "the chunk is received")

    written = LINE.fullmatch(capsys.readouterr().out)
    assert written is not None
    at = datetime.fromisoformat(written[1])
    assert before - timedelta(milliseconds=1) <= at <= datetime.now(UTC)
    assert written.groups()[1:] == ("5c07d2e9a1b4", "the chunk is received")


class KeepsWrites:
    def __init__(self) -> None:
        self.writes: list[str] = []
        self.flushed_after: list[int] = []

    def write(self, text: str) -> int:
        self.writes.append(text)
        return len(text)

    def flush(self) -> None:
        self.flushed_after.append(len(self.writes))


def test_line_for_the_log_is_written_whole_with_its_end_and_then_flushed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log = KeepsWrites()
    monkeypatch.setattr("sys.stdout", log)

    say("5c07d2e9a1b4", "frames 1 to 8: the call of the chunk is started, fc-1")

    (line,) = log.writes
    assert LINE.fullmatch(line)
    assert log.flushed_after == [1]


@pytest.mark.parametrize(
    ("environment", "region"),
    [
        ({"MODAL_REGION": "us-east"}, "us-east"),
        ({"MODAL_REGION": "ap-southeast"}, "ap-southeast"),
        ({"MODAL_REGION": ""}, "a region Modal does not name"),
        ({}, "a region Modal does not name"),
    ],
    ids=["us-east", "ap-southeast", "empty", "not set"],
)
def test_region_of_a_container_is_the_one_modal_names_in_its_environment(
    environment: dict[str, str], region: str
) -> None:
    assert region_of_this_container(environment) == region


def test_region_of_a_container_is_read_from_the_environment_of_the_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MODAL_REGION", "eu-west")

    assert region_of_this_container() == "eu-west"


def test_line_about_a_chunk_names_its_frames() -> None:
    assert of_chunk(Chunk(9, 16), "Blender starts") == "frames 9 to 16: Blender starts"
