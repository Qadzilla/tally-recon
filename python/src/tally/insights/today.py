"""The "Today" view: what a person checking in once a day needs first.

Every figure is computed in code from the same snapshot, report and alerts the brief
uses; nothing here is phrased by a model.

"Since your last visit" works from a watermark rather than a calendar date. Each
response carries ``watermark``, the latest ``initiated_at`` among the bank transactions
it saw. The dashboard stores it and sends it back as ``since`` next time, and the new
items are the transactions initiated strictly after it, plus the alerts that cite any of
them. A transaction that only changes status (pending to settled) keeps its
``initiated_at`` and so is not new again. With no ``since`` (a first visit), the window
is the last seven days of data.
"""

from __future__ import annotations

import datetime as dt

from pydantic import BaseModel, ConfigDict, Field

from tally.ai.tools import QAData
from tally.insights.metrics import (
    TOP_N,
    AccountCash,
    AlertSummary,
    Flow,
    Runway,
    VendorSpend,
    compute_brief,
)
from tally.reconcile.model import MatchStatus

TODAY_SCHEMA_VERSION = "1.0"
FIRST_VISIT_DAYS = 7
NEW_TRANSACTIONS_SHOWN = 8


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class NewTransaction(_Frozen):
    id: str
    date: dt.date
    initiated_at: dt.datetime
    counterparty: str
    amount_cents: int
    status: str
    category: str


class SinceLastVisit(_Frozen):
    first_visit: bool = Field(description="True when no watermark was sent")
    window_start: dt.datetime = Field(description="New items were initiated after this")
    count: int
    inflow_cents: int
    outflow_cents: int = Field(description="Negative or zero")
    transactions: list[NewTransaction] = Field(description="The most recent new items")
    alert_count: int
    alerts: list[AlertSummary] = Field(description="Alerts citing a new transaction")


class TodayFacts(_Frozen):
    schema_version: str = TODAY_SCHEMA_VERSION
    business_name: str
    currency: str
    as_of: dt.date = Field(description="Date of the latest bank transaction")
    cash_as_of: str = Field(description="When the snapshot was fetched")
    watermark: dt.datetime = Field(description="Send back as `since` on the next visit")
    cash_total_cents: int
    accounts: list[AccountCash]
    runway: Runway
    net_burn_cents: int
    this_week: Flow
    previous_week: Flow
    average_week: Flow
    top_vendors: list[VendorSpend]
    pending_count: int
    pending_cents: int
    needs_review: int | None = Field(description="Null when no reconciliation has run")
    review_by_source: dict[str, int]
    unreconciled: int | None
    since: SinceLastVisit


def compute_today(data: QAData, since: dt.datetime | None = None) -> TodayFacts:
    """Facts for the Today view. A naive ``since`` is read in the business time zone."""
    brief = compute_brief(data.snapshot, tz=data.tz, as_of=data.as_of, report=data.report,
                          alerts=data.alerts)  # fmt: skip
    if since is None:
        start_day = data.as_of - dt.timedelta(days=FIRST_VISIT_DAYS - 1)
        window_start = dt.datetime.combine(start_day, dt.time(), tzinfo=data.tz)
        fresh = [t for t in data.bank if t.initiated_at >= window_start]
    else:
        window_start = since if since.tzinfo else since.replace(tzinfo=data.tz)
        fresh = [t for t in data.bank if t.initiated_at > window_start]
    fresh.sort(key=lambda t: (t.initiated_at, t.id), reverse=True)
    fresh_ids = {t.id for t in fresh}
    alerts = [a for a in data.alerts or [] if fresh_ids.intersection(a.transaction_ids)]

    shown = [
        NewTransaction(id=t.id, date=t.date, initiated_at=t.initiated_at,
                       counterparty=t.counterparty, amount_cents=t.amount.amount,
                       status=t.status, category=data.categories[t.id].category)
        for t in fresh[:NEW_TRANSACTIONS_SHOWN]
    ]  # fmt: skip
    shown_alerts = [
        AlertSummary(id=a.id, type=a.type, severity=a.severity.value, date=a.date,
                     title=a.title, transaction_ids=a.transaction_ids)
        for a in alerts[:TOP_N]
    ]  # fmt: skip

    report = data.report
    review_by_source: dict[str, int] = {}
    if report is not None:
        for s in report.sources:
            review_by_source[s.name] = sum(1 for m in s.matches if m.status is MatchStatus.REVIEW)

    return TodayFacts(
        business_name=brief.business_name,
        currency=brief.currency,
        as_of=data.as_of,
        cash_as_of=brief.cash_as_of,
        watermark=max(t.initiated_at for t in data.bank),
        cash_total_cents=brief.cash_total_cents,
        accounts=brief.accounts,
        runway=brief.runway,
        net_burn_cents=brief.burn.net_burn_cents,
        this_week=brief.this_week,
        previous_week=brief.previous_week,
        average_week=brief.average_week,
        top_vendors=brief.top_vendors,
        pending_count=brief.pending_count,
        pending_cents=brief.pending_cents,
        needs_review=sum(review_by_source.values()) if report is not None else None,
        review_by_source=review_by_source,
        unreconciled=report.bank.unreconciled if report is not None else None,
        since=SinceLastVisit(
            first_visit=since is None,
            window_start=window_start,
            count=len(fresh),
            inflow_cents=sum(t.amount.amount for t in fresh if t.amount.amount > 0),
            outflow_cents=sum(t.amount.amount for t in fresh if t.amount.amount < 0),
            transactions=shown,
            alert_count=len(alerts),
            alerts=shown_alerts,
        ),
    )
