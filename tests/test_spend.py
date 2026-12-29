import json
import os
import threading
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import modal
import pytest
from modal.exception import AuthError, PermissionDeniedError
from modal.types import BillingReportItem, WorkspaceBillingSummary

from berd import spend, workstation
from berd.backends.job_count import KeptCost, cost_key
from berd.backends.modal_registers import APP_TAG
from berd.cli import main
from berd.core.local_storage import LocalFolderStorage
from berd.core.modal_sign_in import not_signed_in
from berd.core.storage import StoredObject
from berd.core.storage_setting import STORAGE_VARIABLE
from berd.spend import Period, PeriodError, period_named

NOW = datetime(2026, 12, 29, 15, 30, tzinfo=UTC)
DECEMBER = datetime(2026, 12, 1, tzinfo=UTC)
PATIENCE = 0.3
HANG_SECONDS = 20

Berd = Callable[..., tuple[int, str, str]]


def at(day: int, month: int = 12, year: int = 2026) -> datetime:
    return datetime(year, month, day, tzinfo=UTC)


def row(
    description: str,
    day: int,
    cost: str,
    by_resource: dict[str, str] | None = None,
    tags: dict[str, str] | None = None,
    object_id: str = "ap-1",
) -> BillingReportItem:
    return BillingReportItem(
        object_id=object_id,
        description=description,
        environment_name="main",
        interval_start=at(day),
        cost=Decimal(cost),
        cost_by_resource={
            name: Decimal(of) for name, of in (by_resource or {}).items()
        },
        tags=tags or {},
    )


def summary(metered: str, credits: str, billed: str) -> WorkspaceBillingSummary:
    return WorkspaceBillingSummary(
        start=DECEMBER,
        end=at(1, 1, 2027),
        metered_cost=Decimal(metered),
        metered_cost_breakdown={"CPU": Decimal(metered)},
        adjustments={"Plan credits": Decimal(credits)},
        billed_cost=Decimal(billed),
    )


def keep_cost(
    storage: LocalFolderStorage,
    job_id: str,
    cost: float,
    counted: datetime,
    final: bool = True,
    written: datetime | None = None,
) -> None:
    kept = KeptCost(job_id, cost, counted.isoformat(timespec="seconds"), final)
    storage.put(cost_key(job_id), kept.to_json().encode())
    written = (written or counted).timestamp()
    os.utime(storage.root / cost_key(job_id), (written, written))


class CountsReads(LocalFolderStorage):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.read: list[str] = []

    def get(self, key: str) -> bytes:
        self.read.append(key)
        return super().get(key)


class KeepsNoTimes(CountsReads):
    def list(self, prefix: str = "") -> list[StoredObject]:
        return [
            StoredObject(stored.key, stored.size) for stored in super().list(prefix)
        ]


@pytest.fixture
def storage(tmp_path: Path) -> CountsReads:
    return CountsReads(tmp_path / "storage")


@pytest.fixture
def on_modal(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    told = SimpleNamespace(rows=[], summary=summary("0", "0", "0"), asked=[])

    def rows(period: Period) -> list[BillingReportItem]:
        told.asked.append(("rows", period.start, period.end))
        return told.rows

    def month(first: datetime) -> WorkspaceBillingSummary:
        told.asked.append(("summary", first))
        return told.summary

    monkeypatch.setattr(spend, "billing_rows", rows)
    monkeypatch.setattr(spend, "billing_summary", month)
    return told


@pytest.fixture
def berd(capsys: pytest.CaptureFixture[str]) -> Berd:
    def run(*arguments: object) -> tuple[int, str, str]:
        exit_status = main([str(argument) for argument in arguments])
        captured = capsys.readouterr()
        return exit_status, captured.out, captured.err

    return run


@pytest.fixture
def never_answers() -> Iterator[threading.Event]:
    over = threading.Event()
    yield over
    over.set()


@pytest.mark.parametrize(
    ("name", "start", "end", "month"),
    [
        ("today", at(29), at(30), None),
        ("yesterday", at(28), at(29), None),
        ("this-week", at(28), at(4, 1, 2027), None),
        ("last-week", at(21), at(28), None),
        ("this-month", at(1), at(1, 1, 2027), at(1)),
        ("last-month", at(1, 11), at(1), at(1, 11)),
        ("2026-12", at(1), at(1, 1, 2027), at(1)),
        ("2026-02", at(1, 2), at(1, 3), at(1, 2)),
        ("2024-02", at(1, 2, 2024), at(1, 3, 2024), at(1, 2, 2024)),
    ],
)
def test_period_begins_and_ends_at_midnight_utc_and_a_week_on_monday(
    name: str, start: datetime, end: datetime, month: datetime | None
) -> None:
    assert period_named(name, NOW) == Period(start, end, month)
    assert NOW.weekday() == 1


def test_day_of_a_period_is_the_day_it_is_in_utc_wherever_the_machine_is() -> None:
    late_in_honolulu = datetime(
        2026, 12, 28, 20, 0, tzinfo=timezone(-timedelta(hours=10))
    )

    assert period_named("today", late_in_honolulu) == Period(at(29), at(30))


@pytest.mark.parametrize(
    ("name", "said"),
    [
        ("2027-01", "2027-01 has not begun, so nothing was spent in it yet"),
        ("tomorrow", "'tomorrow' is not a period: today, yesterday, this-week, "),
        ("2026-13", "'2026-13' is not a period: "),
        ("this week", "'this week' is not a period: "),
    ],
)
def test_period_that_has_not_begun_or_is_none_is_refused(name: str, said: str) -> None:
    with pytest.raises(PeriodError) as refused:
        period_named(name, NOW)

    assert str(refused.value).startswith(said)


def test_bill_of_modal_is_told_by_what_ran_by_app_by_resource_and_by_day(
    storage: CountsReads, on_modal: SimpleNamespace
) -> None:
    on_modal.rows = [
        row("berd", 28, "1.20", {"A10": "1.00", "CPU": "0.15", "Memory": "0.05"}),
        row("berd", 29, "0.031", {"CPU": "0.021", "Memory": "0.01"}),
        row("render-farm", 29, "2.00", {"L40S": "2.00"}, {APP_TAG: "berd"}),
        row(workstation.APP_NAME, 29, "0.76", {"CPU": "0.70", "Memory": "0.06"}),
        row("another-app", 28, "0.40", {"H100": "0.40"}),
        row("", 29, "0.00004", {"CPU": "0.00004"}, object_id="ap-nameless"),
    ]

    told = spend.spend(storage, "this-week", NOW)

    assert told["from"] == "2026-12-28T00:00:00+00:00"
    assert told["to"] == "2027-01-04T00:00:00+00:00"
    assert told["not_billed_why"] is None
    assert told["billed_by_modal"] == {
        "read_at": "2026-12-29T15:30:00+00:00",
        "jobs": 3.231,
        "workstations": 0.76,
        "rest_of_the_workspace": 0.4,
        "by_app": {
            "render-farm": 2.0,
            "berd": 1.231,
            "berd-workstations": 0.76,
            "another-app": 0.4,
            "ap-nameless": 0.0,
        },
        "by_resource": {"L40S": 2.0, "A10": 1.0, "CPU": 0.871, "Memory": 0.12},
        "by_day": [
            {
                "day": "2026-12-28",
                "jobs": 1.2,
                "workstations": 0.0,
                "rest_of_the_workspace": 0.4,
            },
            {
                "day": "2026-12-29",
                "jobs": 2.031,
                "workstations": 0.76,
                "rest_of_the_workspace": 0.0,
            },
        ],
        "month": None,
    }
    assert on_modal.asked == [("rows", at(28), at(4, 1, 2027))]
    assert json.loads(json.dumps(told)) == told


def test_whole_month_also_tells_what_modal_metered_adjusted_and_billed(
    storage: CountsReads, on_modal: SimpleNamespace
) -> None:
    on_modal.rows = [row("berd", 3, "14.61")]
    on_modal.summary = summary("14.61", "-14.61", "0")

    told = spend.spend(storage, "this-month", NOW)

    assert told["billed_by_modal"]["month"] == {
        "metered": 14.61,
        "adjustments": {"Plan credits": -14.61},
        "billed": 0.0,
    }
    assert on_modal.asked == [("rows", at(1), at(1, 1, 2027)), ("summary", at(1))]


def test_period_in_which_modal_billed_nothing_is_told_as_nothing(
    storage: CountsReads, on_modal: SimpleNamespace
) -> None:
    told = spend.spend(storage, "today", NOW)

    assert told["billed_by_modal"] == {
        "read_at": "2026-12-29T15:30:00+00:00",
        "jobs": 0.0,
        "workstations": 0.0,
        "rest_of_the_workspace": 0.0,
        "by_app": {},
        "by_resource": {},
        "by_day": [],
        "month": None,
    }


def test_token_that_may_not_read_the_billing_still_gets_what_berd_counted(
    storage: CountsReads, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused(period: Period) -> list[BillingReportItem]:
        raise PermissionDeniedError("The token has no\npermission to view billing.")

    monkeypatch.setattr(spend, "billing_rows", refused)
    keep_cost(storage, "5c07d2e9a1b4", 0.2, at(29))

    told = spend.spend(storage, "today", NOW)

    assert told["billed_by_modal"] is None
    assert told["not_billed_why"] == (
        "Modal did not give the billing of the workspace: The token has no "
        "permission to view billing. A token reads the billing of a workspace "
        "when its user is an Owner or a Manager of the workspace, or has the "
        "role Billing viewer."
    )
    assert told["counted_by_berd"]["cost"] == 0.2


def test_modal_that_does_not_answer_for_the_billing_is_said_and_the_rest_is_told(
    storage: CountsReads,
    never_answers: threading.Event,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(spend, "ANSWER_SECONDS", PATIENCE)
    monkeypatch.setattr(
        spend, "billing_rows", lambda period: never_answers.wait(HANG_SECONDS)
    )

    told = spend.spend(storage, "today", NOW)

    assert told["billed_by_modal"] is None
    assert told["not_billed_why"] == (
        "Modal did not answer within 0.3 seconds when the billing of the "
        "workspace was read. Try again."
    )
    assert told["counted_by_berd"]["jobs"] == 0


def test_jobs_that_ended_in_the_period_are_summed_by_what_they_counted(
    storage: CountsReads, on_modal: SimpleNamespace
) -> None:
    keep_cost(storage, "0a0000000001", 0.2154, at(29) + timedelta(hours=9))
    keep_cost(storage, "0a0000000002", 5.84, at(29), final=False)
    keep_cost(storage, "0a0000000003", 1.0, at(28) + timedelta(hours=23, minutes=59))
    keep_cost(storage, "0a0000000004", 1.0, at(30))

    today = spend.spend(storage, "today", NOW)["counted_by_berd"]
    yesterday = spend.spend(storage, "yesterday", NOW)["counted_by_berd"]
    month = spend.spend(storage, "this-month", NOW)["counted_by_berd"]

    assert today == {
        "storage": str(storage.root),
        "jobs": 2,
        "cost": 6.0554,
        "not_final": 1,
    }
    assert (yesterday["jobs"], yesterday["cost"], yesterday["not_final"]) == (1, 1.0, 0)
    assert (month["jobs"], month["cost"], month["not_final"]) == (4, 8.0554, 1)


def test_only_the_costs_that_were_written_near_the_period_are_read(
    storage: CountsReads, on_modal: SimpleNamespace
) -> None:
    keep_cost(storage, "0a0000000001", 0.2, at(29))
    keep_cost(storage, "0a0000000002", 0.3, at(3))
    keep_cost(storage, "0a0000000003", 0.4, at(29), written=at(30) + timedelta(hours=3))
    keep_cost(storage, "0a0000000004", 0.5, at(29), written=at(31) + timedelta(hours=3))

    told = spend.spend(storage, "today", NOW)["counted_by_berd"]

    assert (told["jobs"], told["cost"]) == (2, 0.6)
    assert sorted(storage.read) == [
        cost_key("0a0000000001"),
        cost_key("0a0000000003"),
    ]


def test_storage_that_keeps_no_times_has_every_cost_read(
    tmp_path: Path, on_modal: SimpleNamespace
) -> None:
    storage = KeepsNoTimes(tmp_path / "storage")
    keep_cost(storage, "0a0000000001", 0.2, at(29))
    keep_cost(storage, "0a0000000002", 0.3, at(3))

    told = spend.spend(storage, "today", NOW)["counted_by_berd"]

    assert (told["jobs"], told["cost"]) == (1, 0.2)
    assert len(storage.read) == 2


def test_cost_that_cannot_be_read_is_left_out_of_the_sum(
    storage: CountsReads, on_modal: SimpleNamespace
) -> None:
    keep_cost(storage, "0a0000000001", 0.2, at(29))
    storage.put(cost_key("0a0000000002"), b"no cost")
    storage.put("costs/notes.txt", b"not of a job")

    told = spend.spend(storage, "this-month", NOW)["counted_by_berd"]

    assert (told["jobs"], told["cost"]) == (1, 0.2)


def test_storage_with_no_kept_cost_counts_nothing(
    tmp_path: Path, on_modal: SimpleNamespace
) -> None:
    storage = LocalFolderStorage(tmp_path / "never made")

    assert spend.spend(storage, "today", NOW)["counted_by_berd"] == {
        "storage": str(tmp_path / "never made"),
        "jobs": 0,
        "cost": 0.0,
        "not_final": 0,
    }


def test_modal_is_asked_for_the_days_of_the_period_with_the_tag_of_the_app(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[Any] = []

    class Billing:
        def report(self, **settings: Any) -> list[BillingReportItem]:
            asked.append(settings)
            return [row("berd", 29, "0.5")]

        def summary(self, cycle: datetime) -> WorkspaceBillingSummary:
            asked.append(cycle)
            return summary("1", "0", "1")

    monkeypatch.setattr(
        modal.Workspace, "from_context", lambda: SimpleNamespace(billing=Billing())
    )

    rows = spend.billing_rows(Period(at(29), at(30)))
    month = spend.billing_summary(DECEMBER)

    assert rows == [row("berd", 29, "0.5")]
    assert month == summary("1", "0", "1")
    assert asked == [
        {"start": at(29), "end": at(30), "resolution": "d", "tag_names": [APP_TAG]},
        DECEMBER,
    ]


def test_berd_cost_prints_the_month_that_runs_unless_a_period_is_named(
    storage: CountsReads,
    on_modal: SimpleNamespace,
    berd: Berd,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(STORAGE_VARIABLE, str(storage.root))
    on_modal.rows = [row("berd", 3, "1.5")]
    now = datetime.now(UTC)
    first = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    exit_status, out, error = berd("cost")
    _, yesterday, _ = berd("cost", "--for", "yesterday")

    assert (exit_status, error) == (0, "")
    printed = json.loads(out)
    assert list(printed) == [
        "from",
        "to",
        "billed_by_modal",
        "not_billed_why",
        "counted_by_berd",
    ]
    assert printed["from"] == first.isoformat(timespec="seconds")
    assert printed["billed_by_modal"]["jobs"] == 1.5
    assert printed["billed_by_modal"]["month"]["billed"] == 0.0
    assert printed["counted_by_berd"]["storage"] == str(storage.root)
    assert json.loads(yesterday)["billed_by_modal"]["month"] is None
    assert json.loads(yesterday)["to"] == (
        now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat(
            timespec="seconds"
        )
    )


def test_berd_cost_counts_the_jobs_of_the_storage_the_option_names(
    storage: CountsReads, on_modal: SimpleNamespace, berd: Berd
) -> None:
    keep_cost(storage, "0a0000000001", 0.2, datetime.now(UTC))

    exit_status, out, error = berd("cost", "--for", "today", "--storage", storage.root)

    assert (exit_status, error) == (0, "")
    assert json.loads(out)["counted_by_berd"] == {
        "storage": str(storage.root),
        "jobs": 1,
        "cost": 0.2,
        "not_final": 0,
    }


def test_berd_cost_of_a_month_that_has_not_begun_says_so(
    storage: CountsReads, on_modal: SimpleNamespace, berd: Berd
) -> None:
    exit_status, out, error = berd(
        "cost", "--for", "2999-01", "--storage", storage.root
    )

    assert (exit_status, out) == (1, "")
    assert error == (
        "berd cost: 2999-01 has not begun, so nothing was spent in it yet.\n"
    )
    assert on_modal.asked == []


@pytest.mark.parametrize("period", ["tomorrow", "2026-13", "this week", "12-2026"])
def test_berd_cost_refuses_what_is_no_period(
    capsys: pytest.CaptureFixture[str], period: str
) -> None:
    with pytest.raises(SystemExit) as exit_:
        main(["cost", "--for", period])

    assert exit_.value.code == 2
    assert f"'{period}' is not a period: today, yesterday," in " ".join(
        capsys.readouterr().err.split()
    )


def test_berd_cost_that_modal_refuses_for_its_token_says_how_to_sign_in(
    storage: CountsReads, berd: Berd, monkeypatch: pytest.MonkeyPatch
) -> None:
    refusal = AuthError("Token missing.")

    def refused(period: Period) -> list[BillingReportItem]:
        raise refusal

    monkeypatch.setattr(spend, "billing_rows", refused)

    exit_status, out, error = berd("cost", "--storage", storage.root)

    assert (exit_status, out) == (1, "")
    assert error == f"berd cost: {not_signed_in(refusal)}\n"
