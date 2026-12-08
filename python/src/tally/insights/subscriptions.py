"""Recurring monthly charges: what each one costs, when it is due next, how it changed.

A vendor's outflows (settled or pending, not transfers or other money movements, one
currency) count as a monthly subscription when they follow a billing day:

- The billing day is the median day of the month of the vendor's charges. A charge is on
  cycle when its day is within ``CYCLE_TOLERANCE_DAYS`` of the billing day (counted
  around the month, and with the billing day clamped to short months). Several on-cycle
  charges in one month (two seats billed separately, say) add up to that month's amount.
- At least ``MIN_MONTHS`` months have an on-cycle charge, and they cover at least
  ``MIN_COVERAGE_PCT`` percent of the months from the first to the last of them.
- Off-cycle charges from the vendor are at most a third of the on-cycle ones. They are
  listed as one-off charges and left out of the monthly amount. Daily and weekly spend
  (ads, travel) and twice-monthly payroll fail this test.

The monthly amount is the latest month's on-cycle total, so a price rise shows up at
once; ``annual_cents`` is twelve times that. A subscription is ``fixed`` when its amount
changed in at most a quarter of the months shown (a price rise now and then) and
``variable`` otherwise (seats or usage billed monthly). The next
charge is expected one month after the last, on the billing day. A subscription whose
expected charge is more than ``LAPSE_GRACE_DAYS`` overdue is reported as stopped.
"""

from __future__ import annotations

import calendar
import datetime as dt
import itertools
import statistics
from collections import Counter, defaultdict
from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict, Field

from tally.ai.tools import QAData
from tally.insights.alerts import NON_SPEND_TYPES
from tally.models.records import BankTransaction
from tally.reconcile.vendors import normalize_vendor

SUBSCRIPTIONS_SCHEMA_VERSION = "1.0"
CYCLE_TOLERANCE_DAYS = 4
MIN_MONTHS = 3
MIN_COVERAGE_PCT = 75
MAX_OFF_CYCLE_DIVISOR = 3
LAPSE_GRACE_DAYS = 7
HISTORY_MONTHS = 12
UPCOMING_DAYS = 30
FIXED_CHANGE_RATIO = 4


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class MonthlyCharge(_Frozen):
    month: str = Field(description="YYYY-MM")
    date: dt.date = Field(description="Date of the month's last on-cycle charge")
    amount_cents: int = Field(description="On-cycle total for the month, positive")
    transaction_ids: list[str]


class PriceChange(_Frozen):
    month: str
    previous_cents: int
    amount_cents: int
    change_bps: int = Field(description="Signed change in basis points")


class OneOffCharge(_Frozen):
    id: str
    date: dt.date
    amount_cents: int


class Subscription(_Frozen):
    vendor: str
    category: str
    currency: str
    status: str = Field(description="active or stopped")
    kind: str = Field(description="fixed or variable")
    billing_day: int
    first_charged: dt.date
    last_charged: dt.date
    next_expected: dt.date
    months: int = Field(description="Months with an on-cycle charge")
    monthly_cents: int = Field(description="Latest month's on-cycle total")
    annual_cents: int
    year_ago_cents: int | None = Field(description="Monthly amount twelve months earlier")
    change_bps: int | None = Field(description="Change since the oldest month shown")
    history: list[MonthlyCharge] = Field(description="Up to the last 12 months, oldest first")
    price_changes: list[PriceChange] = Field(description="Amount changes, newest first")
    one_off: list[OneOffCharge]


class Upcoming(_Frozen):
    vendor: str
    date: dt.date
    amount_cents: int
    kind: str


class SubscriptionsFacts(_Frozen):
    schema_version: str = SUBSCRIPTIONS_SCHEMA_VERSION
    currency: str = Field(description="Totals cover subscriptions in this currency")
    as_of: dt.date
    active_count: int
    monthly_cents: int
    annual_cents: int
    upcoming_days: int = UPCOMING_DAYS
    upcoming_cents: int
    upcoming: list[Upcoming]
    changed_count: int = Field(description="Active subscriptions whose price changed in 90 days")
    subscriptions: list[Subscription] = Field(description="Active, largest monthly amount first")
    stopped: list[Subscription]


def _month_key(day: dt.date) -> str:
    return f"{day.year:04d}-{day.month:02d}"


def _months_between(a: dt.date, b: dt.date) -> int:
    return (b.year - a.year) * 12 + (b.month - a.month)


def _clamped(year: int, month: int, day: int) -> dt.date:
    return dt.date(year, month, min(day, calendar.monthrange(year, month)[1]))


def _add_month(day: dt.date, billing_day: int) -> dt.date:
    year, month = (day.year + 1, 1) if day.month == 12 else (day.year, day.month + 1)
    return _clamped(year, month, billing_day)


def _on_cycle(day: dt.date, billing_day: int) -> bool:
    """Within the tolerance of the billing day, measured around the month boundary."""
    target = _clamped(day.year, day.month, billing_day)
    nearest = min(
        abs((day - target).days),
        abs((day - _add_month(target, billing_day)).days),
        abs((day - _clamped(*_prev_month(day), billing_day)).days),
    )
    return nearest <= CYCLE_TOLERANCE_DAYS


def _prev_month(day: dt.date) -> tuple[int, int]:
    return (day.year - 1, 12) if day.month == 1 else (day.year, day.month - 1)


def _bps(new: int, old: int) -> int:
    return (new - old) * 10000 // old if old else 0


def outflows(
    transactions: Sequence[BankTransaction],
) -> dict[tuple[str, str], list[BankTransaction]]:
    """Spend by (normalized vendor, currency), oldest first."""
    groups: dict[tuple[str, str], list[BankTransaction]] = defaultdict(list)
    for t in sorted(transactions, key=lambda t: (t.date, t.initiated_at, t.id)):
        if (
            t.status in ("settled", "pending")
            and t.amount.amount < 0
            and t.transaction_type not in NON_SPEND_TYPES
        ):
            key = normalize_vendor(t.counterparty) or t.counterparty
            groups[(key, t.amount.currency)].append(t)
    return groups


def detect(txns: Sequence[BankTransaction], *, as_of: dt.date,
           category: str) -> Subscription | None:  # fmt: skip
    """A subscription from one vendor's outflows in one currency, or None."""
    if len(txns) < MIN_MONTHS:
        return None
    billing_day = round(statistics.median(t.date.day for t in txns))
    cycle = [t for t in txns if _on_cycle(t.date, billing_day)]
    off = [t for t in txns if not _on_cycle(t.date, billing_day)]
    if not cycle or len(off) * MAX_OFF_CYCLE_DIVISOR > len(cycle):
        return None

    by_month: dict[str, list[BankTransaction]] = defaultdict(list)
    for t in cycle:
        # A charge a few days early or late belongs to the month of its billing day.
        target = _clamped(t.date.year, t.date.month, billing_day)
        if t.date.day < billing_day - CYCLE_TOLERANCE_DAYS:
            target = _clamped(*_prev_month(t.date), billing_day)
        elif t.date.day > billing_day + CYCLE_TOLERANCE_DAYS:
            target = _add_month(target, billing_day)
        by_month[_month_key(target)].append(t)
    months = sorted(by_month)
    first, last = cycle[0].date, cycle[-1].date
    span = _months_between(dt.date.fromisoformat(months[0] + "-01"),
                           dt.date.fromisoformat(months[-1] + "-01")) + 1  # fmt: skip
    if len(months) < MIN_MONTHS or len(months) * 100 < MIN_COVERAGE_PCT * span:
        return None

    charges = [
        MonthlyCharge(month=m, date=by_month[m][-1].date,
                      amount_cents=-sum(t.amount.amount for t in by_month[m]),
                      transaction_ids=[t.id for t in by_month[m]])
        for m in months
    ]  # fmt: skip
    current = charges[-1].amount_cents
    history = charges[-HISTORY_MONTHS:]
    changes = [
        PriceChange(month=b.month, previous_cents=a.amount_cents, amount_cents=b.amount_cents,
                    change_bps=_bps(b.amount_cents, a.amount_cents))
        for a, b in itertools.pairwise(history)
        if a.amount_cents != b.amount_cents
    ]  # fmt: skip
    kind = "fixed" if len(changes) * FIXED_CHANGE_RATIO <= len(history) - 1 else "variable"
    year_ago = next((c.amount_cents for c in charges
                     if _months_between(dt.date.fromisoformat(c.month + "-01"),
                                        dt.date.fromisoformat(charges[-1].month + "-01")) == 12),
                    None)  # fmt: skip
    last_month = dt.date.fromisoformat(charges[-1].month + "-01")
    next_expected = _add_month(_clamped(last_month.year, last_month.month, billing_day),
                               billing_day)  # fmt: skip
    stopped = (as_of - next_expected).days > LAPSE_GRACE_DAYS
    one_off = [OneOffCharge(id=t.id, date=t.date, amount_cents=-t.amount.amount)
               for t in reversed(off)]  # fmt: skip
    return Subscription(
        vendor=txns[-1].counterparty,
        category=category,
        currency=txns[-1].amount.currency,
        status="stopped" if stopped else "active",
        kind=kind,
        billing_day=billing_day,
        first_charged=first,
        last_charged=last,
        next_expected=next_expected,
        months=len(months),
        monthly_cents=current,
        annual_cents=current * 12,
        year_ago_cents=year_ago,
        change_bps=_bps(current, history[0].amount_cents) if len(history) > 1 else None,
        history=history,
        price_changes=list(reversed(changes)),
        one_off=one_off,
    )


def main_currency(data: QAData) -> str:
    """The currency most accounts hold, as the brief uses."""
    counts = Counter(a.balance.currency for a in data.snapshot.accounts)
    return counts.most_common(1)[0][0] if counts else "USD"


def compute_subscriptions(data: QAData) -> SubscriptionsFacts:
    currency = main_currency(data)
    found = []
    for txns in outflows(data.bank).values():
        sub = detect(txns, as_of=data.as_of, category=data.categories[txns[-1].id].category)
        if sub is not None:
            found.append(sub)
    found.sort(key=lambda s: (-s.monthly_cents, s.vendor))
    active = [s for s in found if s.status == "active"]
    stopped = sorted((s for s in found if s.status == "stopped"),
                     key=lambda s: s.last_charged, reverse=True)  # fmt: skip
    totals = [s for s in active if s.currency == currency]
    horizon = data.as_of + dt.timedelta(days=UPCOMING_DAYS)
    upcoming = sorted(
        (Upcoming(vendor=s.vendor, date=s.next_expected, amount_cents=s.monthly_cents, kind=s.kind)
         for s in totals if s.next_expected <= horizon),
        key=lambda u: (u.date, u.vendor),
    )  # fmt: skip
    recent_month = _month_key(data.as_of - dt.timedelta(days=90))
    changed = [s for s in active if any(c.month >= recent_month for c in s.price_changes)]
    return SubscriptionsFacts(
        currency=currency,
        as_of=data.as_of,
        active_count=len(active),
        monthly_cents=sum(s.monthly_cents for s in totals),
        annual_cents=sum(s.annual_cents for s in totals),
        upcoming_cents=sum(u.amount_cents for u in upcoming),
        upcoming=upcoming,
        changed_count=len(changed),
        subscriptions=active,
        stopped=stopped,
    )
