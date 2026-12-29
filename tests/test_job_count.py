import json
from datetime import UTC, datetime

import pytest

from berd.backends.job_count import (
    KEEP_SECONDS,
    READ_AGAIN_SECONDS,
    CostNotReadError,
    CountNotReadError,
    CountOfAJob,
    Kept,
    KeptCost,
    cost_key,
    made_at,
)
from berd.core.job import JobError

JOB_ID = "5c07d2e9a1b4"
NOW = datetime(2026, 11, 30, 18, 0, tzinfo=UTC).timestamp()
KEPT = Kept(
    at=NOW - 4.0,
    seconds=93.5,
    meter={
        "spent": 0.0412,
        "seconds_outside": 15.0,
        "containers": 3.0,
        "containers_a_second": 0.001,
        "worker_seconds": 120.0,
    },
    calls=("fc-01M8PN8HMSN6VN78HFF1SECT3E", "fc-01M8PVKXGG9RGD1R3S603DR5KW"),
    calls_a_second=0.00064,
)


def seconds_of_the_day(moment: float) -> str:
    return datetime.fromtimestamp(moment, UTC).strftime("%H:%M:%S.%f")[:-3]


@pytest.mark.parametrize(
    ("call_id", "made"),
    [
        ("fc-01M8PN8HMSN6VN78HFF1SECT3E", "16:40:27.545"),
        ("fc-01M8PVKT1YPP704BQ9TXQCPZHB", "18:31:28.062"),
        ("fc-01M8PPQMPQ941SG4JDTN8G0C6G", "17:06:10.775"),
    ],
)
def test_id_of_a_call_tells_when_modal_made_it(call_id: str, made: str) -> None:
    an_hour_later = NOW + 3600

    assert seconds_of_the_day(made_at(call_id, an_hour_later)) == made


@pytest.mark.parametrize(
    "call_id",
    [
        None,
        "",
        "fc-",
        "fc-01M8PN8",
        "in-01M8PN8HMSN6VN78HFF1SECT3E",
        "01M8PN8HMSN6VN78HFF1SECT3E",
        "fc-01m8pn8hmsN6VN78HFF1SECT3E",
        "fc-01M8PN8HMUN6VN78HFF1SECT3E",
        "fc-ZZZZZZZZZZN6VN78HFF1SECT3E",
        "fc-0000000000N6VN78HFF1SECT3E",
    ],
    ids=[
        "none",
        "empty",
        "no-letters",
        "too-short",
        "an-input",
        "no-prefix",
        "small-letters",
        "a-letter-ids-have-not",
        "far-ahead",
        "1970",
    ],
)
def test_id_that_does_not_read_as_a_time_of_the_last_day_tells_none(
    call_id: str | None,
) -> None:
    assert made_at(call_id, NOW + 3600) is None


def test_call_made_more_than_a_day_ago_or_after_now_tells_no_time() -> None:
    call_id = "fc-01M8PN8HMSN6VN78HFF1SECT3E"
    made = made_at(call_id, NOW)

    assert made_at(call_id, made) == made
    assert made_at(call_id, made - 0.001) is None
    assert made_at(call_id, made + 24 * 3600) == made
    assert made_at(call_id, made + 24 * 3600 + 1) is None


def test_count_survives_being_kept_as_text() -> None:
    text = KEPT.to_json()

    assert isinstance(text, str)
    assert Kept.from_json(text) == KEPT
    assert json.loads(text)["calls"] == list(KEPT.calls)


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "[]",
        "{}",
        b"\xff",
        42,
        json.dumps({**json.loads(KEPT.to_json()), "at": "yesterday"}),
        json.dumps({**json.loads(KEPT.to_json()), "meter": [1, 2]}),
        json.dumps({**json.loads(KEPT.to_json()), "meter": {"spent": "much"}}),
        json.dumps({**json.loads(KEPT.to_json()), "calls": [1, 2]}),
        json.dumps({**json.loads(KEPT.to_json()), "meter": {"spent": 0.5}}),
        json.dumps({**json.loads(KEPT.to_json()), "calls": None}),
        json.dumps(
            {
                name: value
                for name, value in json.loads(KEPT.to_json()).items()
                if name != "seconds"
            }
        ),
    ],
)
def test_what_is_no_count_is_not_read_as_one(text: object) -> None:
    with pytest.raises(CountNotReadError):
        Kept.from_json(text)


def test_count_of_a_job_is_kept_under_its_job_and_read_back() -> None:
    counts: dict[str, str] = {}
    count = CountOfAJob(counts, JOB_ID)

    assert count.read() is None
    count.keep(KEPT)

    assert list(counts) == [JOB_ID]
    assert count.read() == KEPT
    assert CountOfAJob(counts, "another-job").read() is None


def test_count_that_is_forgotten_is_gone_and_can_be_forgotten_again() -> None:
    counts = {JOB_ID: KEPT.to_json(), "another-job": KEPT.to_json()}
    count = CountOfAJob(counts, JOB_ID)

    count.forget()
    count.forget()

    assert list(counts) == ["another-job"]


class AnswersLate(dict):
    """Counts that Modal does not give for the first reads."""

    def __init__(self, refusals: int) -> None:
        super().__init__({JOB_ID: KEPT.to_json()})
        self.refusals = refusals
        self.asked = 0

    def get(self, key: str, default: str | None = None) -> str | None:
        self.asked += 1
        if self.asked <= self.refusals:
            raise ConnectionError("Could not connect to the Modal server.")
        return super().get(key, default)


def test_count_modal_does_not_give_at_once_is_asked_for_three_times() -> None:
    pauses: list[float] = []
    twice_refused = AnswersLate(refusals=2)

    kept = CountOfAJob(twice_refused, JOB_ID, pause=pauses.append).read()

    assert kept == KEPT
    assert twice_refused.asked == 3
    assert pauses == [READ_AGAIN_SECONDS] * 2 == [1.0, 1.0]


def test_count_modal_never_gives_is_not_read_and_not_taken_for_none() -> None:
    pauses: list[float] = []
    never = AnswersLate(refusals=3)

    with pytest.raises(CountNotReadError, match="Could not connect to the Modal"):
        CountOfAJob(never, JOB_ID, pause=pauses.append).read()

    assert never.asked == 3
    assert len(pauses) == 2


def test_count_that_is_there_and_is_no_count_is_not_asked_for_again() -> None:
    pauses: list[float] = []
    counts = AnswersLate(refusals=0)
    counts[JOB_ID] = "not a count"

    with pytest.raises(CountNotReadError, match="what is kept is no count"):
        CountOfAJob(counts, JOB_ID, pause=pauses.append).read()

    assert (counts.asked, pauses) == (1, [])


def test_count_is_kept_every_five_seconds() -> None:
    assert KEEP_SECONDS == 5


def test_cost_of_a_job_is_what_its_count_had_spent_and_when() -> None:
    cost = KeptCost.of(JOB_ID, KEPT, final=True)

    assert cost == KeptCost(JOB_ID, 0.0412, "2026-11-30T17:59:56+00:00", True)
    assert KeptCost.from_json(cost.to_json()) == cost
    assert json.loads(cost.to_json()) == {
        "job_id": JOB_ID,
        "counted_cost": 0.0412,
        "counted_at": "2026-11-30T17:59:56+00:00",
        "final": True,
    }
    assert KeptCost.of(JOB_ID, KEPT, final=False).final is False


def test_cost_of_a_job_is_kept_beside_the_jobs_and_not_in_the_folder_of_one() -> None:
    assert cost_key(JOB_ID) == f"costs/{JOB_ID}.json"
    with pytest.raises(JobError):
        cost_key("../jobs/other")


@pytest.mark.parametrize(
    "text",
    [
        "",
        "not JSON",
        "[]",
        "{}",
        json.dumps({"job_id": JOB_ID, "counted_cost": 0.04, "final": True}),
        json.dumps(
            {
                "job_id": JOB_ID,
                "counted_cost": 0.04,
                "counted_at": "then",
                "final": True,
            }
        ),
        json.dumps(
            {
                "job_id": JOB_ID,
                "counted_cost": "0.04",
                "counted_at": "2026-11-30T17:59:56+00:00",
                "final": True,
            }
        ),
        json.dumps(
            {
                "job_id": JOB_ID,
                "counted_cost": -1.0,
                "counted_at": "2026-11-30T17:59:56+00:00",
                "final": True,
            }
        ),
        json.dumps(
            {
                "job_id": JOB_ID,
                "counted_cost": 0.04,
                "counted_at": "2026-11-30T17:59:56+00:00",
                "final": "yes",
            }
        ),
        json.dumps(
            {
                "job_id": JOB_ID,
                "counted_cost": 0.04,
                "counted_at": "2026-11-30T17:59:56+00:00",
                "final": True,
                "more": 1,
            }
        ),
        None,
    ],
)
def test_what_is_no_cost_of_a_job_is_not_read_as_one(text: object) -> None:
    with pytest.raises(CostNotReadError):
        KeptCost.from_json(text)


def test_count_of_a_job_remembers_the_last_it_kept_also_when_the_dict_takes_none() -> (
    None
):
    class TakesNothing(dict):
        def __setitem__(self, key: str, value: str) -> None:
            raise ConnectionError("Could not connect to the Modal server.")

    count = CountOfAJob(TakesNothing(), JOB_ID)

    assert count.last_or_read() is None
    with pytest.raises(ConnectionError):
        count.keep(KEPT)

    assert count.last_or_read() == KEPT


def test_count_that_kept_nothing_in_this_process_reads_what_an_earlier_one_kept() -> (
    None
):
    count = CountOfAJob({JOB_ID: KEPT.to_json()}, JOB_ID)

    assert count.last_or_read() == KEPT
