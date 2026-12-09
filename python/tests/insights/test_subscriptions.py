"""Recurring monthly charges: detection, amounts, next charge and price changes."""

from __future__ import annotations

import datetime as dt

from tally.ai.tools import QAData
from tally.insights.subscriptions import (
    LAPSE_GRACE_DAYS,
    Subscription,
    compute_subscriptions,
    detect,
    outflows,
)
from tally.models.records import BankTransaction
from tally.rho.models import Transaction
from tests.insights.test_metrics import TZ, raw, snap


def monthly(vendor: str, amounts: list[int], *, day: int = 5, start: tuple[int, int] = (2026, 1),
            prefix: str = "") -> list[Transaction]:  # fmt: skip
    year, month = start
    out = []
    for n, cents in enumerate(amounts):
        out.append(raw(f"{prefix or vendor[:3]}{n:02d}", -cents, dt.date(year, month, day), vendor))
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return out


def bank(txns: list[Transaction]) -> list[BankTransaction]:
    return snap(txns, {}).bank_transactions(TZ)


def one(txns: list[Transaction], as_of: dt.date = dt.date(2026, 6, 30)) -> Subscription | None:
    groups = list(outflows(bank(txns)).values())
    assert len(groups) == 1
    return detect(groups[0], as_of=as_of, category="Software")


def test_a_fixed_monthly_charge_is_a_subscription() -> None:
    sub = one(monthly("Notion", [1000] * 6))
    assert sub is not None
    assert (sub.kind, sub.status, sub.billing_day, sub.months) == ("fixed", "active", 5, 6)
    assert sub.monthly_cents == 1000
    assert sub.annual_cents == 12000
    assert sub.next_expected == dt.date(2026, 7, 5)
    assert sub.price_changes == []
    assert [c.month for c in sub.history] == [f"2026-0{m}" for m in range(1, 7)]


def test_a_price_rise_is_listed_and_the_new_price_is_the_monthly_amount() -> None:
    sub = one(monthly("Notion", [1000, 1000, 1000, 1000, 1200]))
    assert sub is not None
    assert sub.kind == "fixed"
    assert sub.monthly_cents == 1200
    assert [(c.month, c.previous_cents, c.amount_cents, c.change_bps)
            for c in sub.price_changes] == [("2026-05", 1000, 1200, 2000)]  # fmt: skip
    assert sub.change_bps == 2000


def test_seat_growth_every_month_is_variable() -> None:
    sub = one(monthly("Figma", [1000, 1100, 1200, 1300, 1400, 1500]))
    assert sub is not None
    assert sub.kind == "variable"
    assert len(sub.price_changes) == 5


def test_two_charges_on_the_billing_day_add_up_and_off_cycle_charges_are_one_off() -> None:
    txns = monthly("Notion", [500] * 6, prefix="a") + monthly("Notion", [500] * 6, prefix="b")
    txns.append(raw("extra", -9999, dt.date(2026, 3, 20), "Notion"))
    sub = one(txns)
    assert sub is not None
    assert sub.monthly_cents == 1000
    assert [o.id for o in sub.one_off] == ["extra"]
    assert all(len(c.transaction_ids) == 2 for c in sub.history)


def test_a_charge_a_few_days_late_stays_in_its_month() -> None:
    txns = monthly("Notion", [1000] * 4, day=28, start=(2026, 1))
    # The March charge lands on April 1: still March's charge, and April has its own.
    txns[2] = raw("late", -1000, dt.date(2026, 4, 1), "Notion")
    sub = one(txns, as_of=dt.date(2026, 4, 30))
    assert sub is not None
    assert [c.month for c in sub.history] == ["2026-01", "2026-02", "2026-03", "2026-04"]
    assert sub.next_expected == dt.date(2026, 5, 28)


def test_short_months_clamp_the_billing_day() -> None:
    txns = [raw(f"n{m}", -1000, dt.date(2026, m, 31), "Notion") for m in (1, 3, 5)]
    txns += [raw("feb", -1000, dt.date(2026, 2, 28), "Notion"),
             raw("apr", -1000, dt.date(2026, 4, 30), "Notion")]  # fmt: skip
    sub = one(txns, as_of=dt.date(2026, 5, 31))
    assert sub is not None
    assert sub.billing_day == 31
    assert sub.months == 5
    assert sub.next_expected == dt.date(2026, 6, 30)


def test_weekly_and_daily_spend_is_not_a_subscription() -> None:
    weekly = [raw(f"w{n}", -500, dt.date(2026, 1, 1) + dt.timedelta(days=7 * n), "Uber")
              for n in range(20)]  # fmt: skip
    assert one(weekly) is None
    twice_monthly = [raw(f"p{m}{d}", -500, dt.date(2026, m, d), "Gusto")
                     for m in range(1, 7) for d in (1, 15)]  # fmt: skip
    assert one(twice_monthly) is None


def test_too_few_months_or_gaps_are_not_a_subscription() -> None:
    assert one(monthly("Notion", [1000, 1000])) is None
    gappy = [raw(f"g{m}", -1000, dt.date(2026, m, 5), "Notion") for m in (1, 2, 6, 7)]
    assert one(gappy) is None


def test_an_overdue_subscription_is_stopped() -> None:
    txns = monthly("Notion", [1000] * 4)  # January to April; May 5 is the next charge
    edge = dt.date(2026, 5, 5) + dt.timedelta(days=LAPSE_GRACE_DAYS)
    late = one(txns, as_of=edge)
    assert late is not None
    assert late.status == "active"
    gone = one(txns, as_of=edge + dt.timedelta(days=1))
    assert gone is not None
    assert gone.status == "stopped"


def test_transfers_and_refunds_are_ignored() -> None:
    txns = monthly("Notion", [1000] * 4)
    txns.append(raw("refund", 1000, dt.date(2026, 4, 6), "Notion", ttype="card_refund"))
    txns += [raw(f"x{m}", -1000, dt.date(2026, m, 5), "Savings", ttype="internal_transfer")
             for m in range(1, 5)]  # fmt: skip
    assert len(outflows(bank(txns))) == 1


def test_totals_upcoming_and_changes() -> None:
    txns = (monthly("Notion", [1000] * 6, day=5)
            + monthly("Figma", [2000, 2000, 2000, 2000, 2000, 2500], day=20)
            + monthly("Adobe", [700] * 3, day=10, start=(2026, 1)))  # stopped by June  # fmt: skip
    data = QAData(snap(txns, {"checking": 100_000}), TZ)
    facts = compute_subscriptions(data)
    assert data.as_of == dt.date(2026, 6, 20)
    assert facts.currency == "USD"
    assert [s.vendor for s in facts.subscriptions] == ["Figma", "Notion"]
    assert [s.vendor for s in facts.stopped] == ["Adobe"]
    assert facts.active_count == 2
    assert facts.monthly_cents == 3500
    assert facts.annual_cents == 42000
    assert [(u.vendor, u.date) for u in facts.upcoming] == [
        ("Notion", dt.date(2026, 7, 5)), ("Figma", dt.date(2026, 7, 20))]  # fmt: skip
    assert facts.upcoming_cents == 3500
    assert facts.changed_count == 1
    assert facts.subscriptions[1].category == "Software"
