"""Weekly brief facts: every number here is computed in code from the snapshot.

The language model (or the offline template) only phrases these facts; it never
computes them. See ``tally.ai`` for the validator that enforces that.

Definitions:

- Cash: the sum of checking and savings balances in the snapshot, as of the time the
  snapshot was fetched. Credit and rewards accounts are not cash.
- Operating flows: settled transactions on all accounts, excluding transfers between
  the company's own accounts (card repayments, internal, savings and treasury moves)
  and non-cash rewards accruals. Card spend counts when charged, not when repaid.
- Net burn: minus the average monthly operating net flow over the last three complete
  calendar months before the as-of date. Gross burn: the average monthly outflow.
- Runway: cash divided by net burn, in months, when net burn is positive.
"""

from __future__ import annotations

import datetime as dt
from collections import Counter, defaultdict
from collections.abc import Sequence
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

from tally.insights.alerts import NON_SPEND_TYPES, Alert, detect_alerts
from tally.models.records import BankTransaction
from tally.reconcile.model import MatchStatus, ReconReport
from tally.reconcile.vendors import normalize_vendor
from tally.snapshot import Snapshot

BRIEF_SCHEMA_VERSION = "1.0"
CASH_ACCOUNT_TYPES = ("checking", "savings")
BURN_MONTHS = 3
TOP_N = 5
ALERT_DAYS = 14


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class AccountCash(_Frozen):
    account_id: str
    name: str
    account_type: str
    balance_cents: int


class Flow(_Frozen):
    inflow_cents: int
    outflow_cents: int = Field(description="Negative or zero")
    net_cents: int
    count: int


class Burn(_Frozen):
    method: str
    months: list[str]
    monthly_net_cents: list[int]
    net_burn_cents: int = Field(description="Positive when cash is going down")
    gross_burn_cents: int


class Runway(_Frozen):
    months_tenths: int | None = Field(description="Runway in tenths of a month, or null")
    method: str


class TopOutflow(_Frozen):
    transaction_id: str
    date: dt.date
    counterparty: str
    amount_cents: int


class VendorSpend(_Frozen):
    vendor: str
    amount_cents: int
    count: int
    transaction_ids: list[str]


class ReconStatus(_Frozen):
    report_digest: str
    period_start: dt.date
    period_end: dt.date
    bank_reconciled: int
    bank_partial: int
    bank_unreconciled: int
    needs_review: int
    unmatched_bank: int
    unmatched_records: int


class AlertSummary(_Frozen):
    id: str
    type: str
    severity: str
    date: dt.date
    title: str
    transaction_ids: list[str]


class BriefFacts(_Frozen):
    schema_version: str = BRIEF_SCHEMA_VERSION
    business_name: str
    currency: str
    as_of: dt.date
    week_start: dt.date
    week_end: dt.date
    cash_total_cents: int
    cash_as_of: str
    accounts: list[AccountCash]
    this_week: Flow
    previous_week: Flow
    average_week: Flow = Field(description="Average of the 8 weeks before this week")
    burn: Burn
    runway: Runway
    top_outflows: list[TopOutflow]
    top_vendors: list[VendorSpend]
    new_vendors: list[VendorSpend]
    pending_count: int
    pending_cents: int
    reconciliation: ReconStatus | None
    alerts: list[AlertSummary]


def operating(transactions: Sequence[BankTransaction]) -> list[BankTransaction]:
    return [
        t
        for t in transactions
        if t.status == "settled" and t.transaction_type not in NON_SPEND_TYPES
    ]


def average(total: int, count: int) -> int:
    """Integer average rounded toward zero (so a negative average is not overstated)."""
    magnitude = abs(total) // count
    return magnitude if total >= 0 else -magnitude


def flow(txns: Sequence[BankTransaction], start: dt.date, end: dt.date) -> Flow:
    inside = [t for t in txns if start <= t.date <= end]
    inflow = sum(t.amount.amount for t in inside if t.amount.amount > 0)
    outflow = sum(t.amount.amount for t in inside if t.amount.amount < 0)
    return Flow(inflow_cents=inflow, outflow_cents=outflow, net_cents=inflow + outflow,
                count=len(inside))  # fmt: skip


def _month_start(day: dt.date, back: int) -> dt.date:
    month = day.year * 12 + day.month - 1 - back
    return dt.date(month // 12, month % 12 + 1, 1)


def burn(txns: Sequence[BankTransaction], as_of: dt.date) -> Burn:
    months: list[str] = []
    nets: list[int] = []
    outs: list[int] = []
    for back in range(BURN_MONTHS, 0, -1):
        start = _month_start(as_of, back)
        end = _month_start(as_of, back - 1) - dt.timedelta(days=1)
        f = flow(txns, start, end)
        months.append(f"{start:%Y-%m}")
        nets.append(f.net_cents)
        outs.append(f.outflow_cents)
    method = (
        f"Average monthly operating net flow over {months[0]} to {months[-1]} (the "
        f"{BURN_MONTHS} complete calendar months before {as_of}), settled transactions on "
        "all accounts, excluding transfers between the company's own accounts."
    )
    return Burn(
        method=method,
        months=months,
        monthly_net_cents=nets,
        net_burn_cents=-average(sum(nets), BURN_MONTHS),
        gross_burn_cents=-average(sum(outs), BURN_MONTHS),
    )


def runway(cash: int, b: Burn) -> Runway:
    if b.net_burn_cents <= 0:
        return Runway(
            months_tenths=None,
            method="Net operating flow was positive over the burn window, so runway is not "
            "limited by burn.",
        )
    return Runway(
        months_tenths=cash * 10 // b.net_burn_cents,
        method="Cash divided by average monthly net burn (tenths of a month, rounded down).",
    )


def _vendor_spend(txns: Sequence[BankTransaction]) -> list[VendorSpend]:
    totals: dict[str, list[BankTransaction]] = defaultdict(list)
    for t in txns:
        if t.amount.amount < 0:
            totals[t.counterparty].append(t)
    items = [
        VendorSpend(
            vendor=v,
            amount_cents=sum(t.amount.amount for t in ts),
            count=len(ts),
            transaction_ids=sorted(t.id for t in ts),
        )
        for v, ts in totals.items()
    ]
    return sorted(items, key=lambda s: (s.amount_cents, s.vendor))


def _new_vendors(all_ops: Sequence[BankTransaction], start: dt.date,
                 end: dt.date) -> list[VendorSpend]:  # fmt: skip
    first: dict[str, BankTransaction] = {}
    for t in sorted(all_ops, key=lambda t: (t.initiated_at, t.id)):
        if t.amount.amount < 0:
            first.setdefault(normalize_vendor(t.counterparty) or t.counterparty, t)
    fresh = [t for t in first.values() if start <= t.date <= end]
    return _vendor_spend(fresh)


def _recon_status(report: ReconReport) -> ReconStatus:
    return ReconStatus(
        report_digest=report.digest,
        period_start=report.period.start,
        period_end=report.period.end,
        bank_reconciled=report.bank.reconciled,
        bank_partial=report.bank.partial,
        bank_unreconciled=report.bank.unreconciled,
        needs_review=sum(
            1 for s in report.sources for m in s.matches if m.status is MatchStatus.REVIEW
        ),
        unmatched_bank=sum(len(s.unmatched_bank) for s in report.sources),
        unmatched_records=sum(len(s.unmatched_records) for s in report.sources),
    )


def _alert_summaries(alerts: Sequence[Alert], since: dt.date) -> list[AlertSummary]:
    recent = [a for a in alerts if a.date >= since]
    return [
        AlertSummary(
            id=a.id,
            type=a.type,
            severity=a.severity.value,
            date=a.date,
            title=a.title,
            transaction_ids=a.transaction_ids,
        )
        for a in recent[:TOP_N]
    ]


def compute_brief(
    snapshot: Snapshot,
    *,
    tz: ZoneInfo,
    as_of: dt.date | None = None,
    report: ReconReport | None = None,
    alerts: Sequence[Alert] | None = None,
) -> BriefFacts:
    bank = snapshot.bank_transactions(tz)
    if as_of is None:
        as_of = max(t.date for t in bank)
    ops = [t for t in operating(bank) if t.date <= as_of]
    week_start = as_of - dt.timedelta(days=6)
    prev_start = week_start - dt.timedelta(days=7)
    eight = [flow(ops, week_start - dt.timedelta(days=7 * k),
                  week_start - dt.timedelta(days=7 * k - 6)) for k in range(1, 9)]  # fmt: skip
    typical = Flow(
        inflow_cents=average(sum(f.inflow_cents for f in eight), len(eight)),
        outflow_cents=average(sum(f.outflow_cents for f in eight), len(eight)),
        net_cents=average(sum(f.net_cents for f in eight), len(eight)),
        count=average(sum(f.count for f in eight), len(eight)),
    )
    accounts = [
        AccountCash(
            account_id=a.id,
            name=a.account_name or a.account_type,
            account_type=a.account_type,
            balance_cents=a.balance.amount,
        )
        for a in sorted(snapshot.accounts, key=lambda a: a.id)
        if a.account_type in CASH_ACCOUNT_TYPES
    ]
    currencies = Counter(a.balance.currency for a in snapshot.accounts)
    cash = sum(a.balance_cents for a in accounts)
    b = burn(ops, as_of)
    week_ops = [t for t in ops if week_start <= t.date <= as_of]
    top = sorted((t for t in week_ops if t.amount.amount < 0),
                 key=lambda t: (t.amount.amount, t.id))[:TOP_N]  # fmt: skip
    pending = [t for t in bank if t.status == "pending"]
    if alerts is None:
        alerts = detect_alerts(bank, as_of=as_of, tz=tz)
    return BriefFacts(
        business_name=snapshot.business.dba or snapshot.business.legal_name,
        currency=currencies.most_common(1)[0][0] if currencies else "USD",
        as_of=as_of,
        week_start=week_start,
        week_end=as_of,
        cash_total_cents=cash,
        cash_as_of=snapshot.fetched_at,
        accounts=accounts,
        this_week=flow(ops, week_start, as_of),
        previous_week=flow(ops, prev_start, week_start - dt.timedelta(days=1)),
        average_week=typical,
        burn=b,
        runway=runway(cash, b),
        top_outflows=[
            TopOutflow(
                transaction_id=t.id,
                date=t.date,
                counterparty=t.counterparty,
                amount_cents=t.amount.amount,
            )
            for t in top
        ],
        top_vendors=_vendor_spend(week_ops)[:TOP_N],
        new_vendors=_new_vendors(ops, week_start, as_of),
        pending_count=len(pending),
        pending_cents=sum(t.amount.amount for t in pending),
        reconciliation=_recon_status(report) if report else None,
        alerts=_alert_summaries(alerts, as_of - dt.timedelta(days=ALERT_DAYS - 1)),
    )
