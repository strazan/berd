import re
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import modal
from modal.exception import AuthError
from modal.types import BillingReportItem, WorkspaceBillingSummary

from berd import workstation
from berd.backends.job_count import COSTS, CostNotReadError, KeptCost
from berd.backends.modal_jobs import named
from berd.backends.modal_registers import APP_TAG
from berd.core.modal_storage import LINKS_APP
from berd.core.storage import ObjectNotFoundError, Storage, StoredObject
from berd.core.time_limit import TookTooLongError, within
from berd.workstation import one_line

TODAY, YESTERDAY = "today", "yesterday"
THIS_WEEK, LAST_WEEK = "this-week", "last-week"
THIS_MONTH, LAST_MONTH = "this-month", "last-month"
PERIODS = (TODAY, YESTERDAY, THIS_WEEK, LAST_WEEK, THIS_MONTH, LAST_MONTH)
DEFAULT_PERIOD = THIS_MONTH
A_MONTH = re.compile(r"(\d{4})-(0[1-9]|1[0-2])")
A_DAY = timedelta(days=1)
A_WEEK = timedelta(weeks=1)
DAILY = "d"
ANSWER_SECONDS = 60.0
READ_AT_ONCE = 8
JOBS, WORKSTATIONS, REST = "jobs", "workstations", "rest_of_the_workspace"
WHO_MAY_READ_IT = (
    "A token reads the billing of a workspace when its user is an Owner or a "
    "Manager of the workspace, or has the role Billing viewer."
)


class PeriodError(ValueError):
    pass


@dataclass(frozen=True)
class Period:
    start: datetime
    end: datetime
    month: datetime | None = None


def first_of_the_month_after(first: datetime) -> datetime:
    return (first.replace(day=28) + 4 * A_DAY).replace(day=1)


def first_of_the_month_before(first: datetime) -> datetime:
    return (first - A_DAY).replace(day=1)


def a_whole_month(first: datetime) -> Period:
    return Period(first, first_of_the_month_after(first), month=first)


def period_named(name: str, now: datetime) -> Period:
    today = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    monday = today - today.weekday() * A_DAY
    this_month = today.replace(day=1)
    if name == TODAY:
        return Period(today, today + A_DAY)
    if name == YESTERDAY:
        return Period(today - A_DAY, today)
    if name == THIS_WEEK:
        return Period(monday, monday + A_WEEK)
    if name == LAST_WEEK:
        return Period(monday - A_WEEK, monday)
    if name == THIS_MONTH:
        return a_whole_month(this_month)
    if name == LAST_MONTH:
        return a_whole_month(first_of_the_month_before(this_month))
    month = A_MONTH.fullmatch(name)
    if month is None:
        raise PeriodError(
            f"{name!r} is not a period: {', '.join(PERIODS)}, or a month as 2026-12"
        )
    first = datetime(int(month[1]), int(month[2]), 1, tzinfo=UTC)
    if first > now:
        raise PeriodError(f"{name} has not begun, so nothing was spent in it yet")
    return a_whole_month(first)


def billing_rows(period: Period) -> Sequence[BillingReportItem]:
    return modal.Workspace.from_context().billing.report(
        start=period.start, end=period.end, resolution=DAILY, tag_names=[APP_TAG]
    )


def billing_summary(first_of_the_month: datetime) -> WorkspaceBillingSummary:
    return modal.Workspace.from_context().billing.summary(first_of_the_month)


def spend(
    storage: Storage, period_name: str = DEFAULT_PERIOD, now: datetime | None = None
) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    period = period_named(period_name, now)
    billed, why_not = billed_by_modal(period, now)
    return {
        "from": period.start.isoformat(timespec="seconds"),
        "to": period.end.isoformat(timespec="seconds"),
        "billed_by_modal": billed,
        "not_billed_why": why_not,
        "counted_by_berd": counted_by_berd(storage, period),
    }


def billed_by_modal(
    period: Period, now: datetime
) -> tuple[dict[str, Any] | None, str | None]:
    try:
        rows, summary = within(ANSWER_SECONDS, lambda: read_from_modal(period))
    except AuthError:
        raise
    except TookTooLongError:
        return None, (
            f"Modal did not answer within {ANSWER_SECONDS:g} seconds when the "
            "billing of the workspace was read. Try again."
        )
    except modal.exception.Error as error:
        said = one_line(error).rstrip(".")
        return None, (
            f"Modal did not give the billing of the workspace: {said}. "
            f"{WHO_MAY_READ_IT}"
        )
    return told_of(rows, summary, now), None


def read_from_modal(
    period: Period,
) -> tuple[Sequence[BillingReportItem], WorkspaceBillingSummary | None]:
    rows = billing_rows(period)
    summary = billing_summary(period.month) if period.month else None
    return rows, summary


def part_of(row: BillingReportItem) -> str:
    if row.description == LINKS_APP or row.tags.get(APP_TAG) == LINKS_APP:
        return JOBS
    if row.description == workstation.APP_NAME:
        return WORKSTATIONS
    return REST


def dollars(amount: Decimal | float) -> float:
    return round(float(amount), 4)


def told_of(
    rows: Sequence[BillingReportItem],
    summary: WorkspaceBillingSummary | None,
    now: datetime,
) -> dict[str, Any]:
    by_part = dict.fromkeys((JOBS, WORKSTATIONS, REST), Decimal(0))
    by_app: dict[str, Decimal] = {}
    by_resource: dict[str, Decimal] = {}
    by_day: dict[str, dict[str, Decimal]] = {}
    for row in rows:
        part = part_of(row)
        app = row.description or row.object_id
        day = row.interval_start.date().isoformat()
        by_part[part] += row.cost
        by_app[app] = by_app.get(app, Decimal(0)) + row.cost
        of_the_day = by_day.setdefault(day, dict.fromkeys(by_part, Decimal(0)))
        of_the_day[part] += row.cost
        if part != REST:
            for resource, cost in row.cost_by_resource.items():
                by_resource[resource] = by_resource.get(resource, Decimal(0)) + cost
    return {
        "read_at": now.isoformat(timespec="seconds"),
        **{part: dollars(cost) for part, cost in by_part.items()},
        "by_app": in_dollars_dearest_first(by_app),
        "by_resource": in_dollars_dearest_first(by_resource),
        "by_day": [
            {"day": day, **{part: dollars(cost) for part, cost in by_day[day].items()}}
            for day in sorted(by_day)
        ],
        "month": summary and of_the_month(summary),
    }


def in_dollars_dearest_first(costs: dict[str, Decimal]) -> dict[str, float]:
    dearest_first = sorted(costs.items(), key=lambda named: (-named[1], named[0]))
    return {name: dollars(cost) for name, cost in dearest_first}


def of_the_month(summary: WorkspaceBillingSummary) -> dict[str, Any]:
    return {
        "metered": dollars(summary.metered_cost),
        "adjustments": {
            name: dollars(amount) for name, amount in summary.adjustments.items()
        },
        "billed": dollars(summary.billed_cost),
    }


def may_be_of(stored: StoredObject, period: Period) -> bool:
    written = stored.modified
    return written is None or period.start - A_DAY <= written < period.end + A_DAY


def kept_cost(storage: Storage, key: str) -> KeptCost | None:
    try:
        return KeptCost.from_json(storage.get(key))
    except (ObjectNotFoundError, CostNotReadError):
        return None


def counted_at(cost: KeptCost) -> datetime:
    at = datetime.fromisoformat(cost.counted_at)
    return at if at.tzinfo else at.replace(tzinfo=UTC)


def counted_by_berd(storage: Storage, period: Period) -> dict[str, Any]:
    keys = [stored.key for stored in storage.list(COSTS) if may_be_of(stored, period)]
    with ThreadPoolExecutor(READ_AT_ONCE) as readers:
        kept = list(readers.map(lambda key: kept_cost(storage, key), keys))
    in_the_period = [
        cost
        for cost in kept
        if cost is not None and period.start <= counted_at(cost) < period.end
    ]
    return {
        "storage": named(storage),
        "jobs": len(in_the_period),
        "cost": dollars(sum(cost.counted_cost for cost in in_the_period)),
        "not_final": sum(not cost.final for cost in in_the_period),
    }
