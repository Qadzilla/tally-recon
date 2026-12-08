"""Brief metrics: flows, burn, runway, cash, new vendors and the reconciliation summary."""

from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

import pytest

from tally.insights.metrics import average, burn, compute_brief, flow, operating, runway
from tally.models.money import Money
from tally.reconcile.engine import SourceInput
from tally.reconcile.model import Period
from tally.reconcile.report import reconcile
from tally.rho.models import Account, Business, Transaction
from tally.snapshot import Snapshot, load_bundled_sandbox

TZ = ZoneInfo("America/New_York")


def raw(tid: str, amount: int, day: dt.date, vendor: str = "Acme", *,
        ttype: str = "card_debit", status: str = "settled") -> Transaction:  # fmt: skip
    at = dt.datetime(day.year, day.month, day.day, 12, tzinfo=TZ)
    return Transaction.model_validate({
        "id": tid, "money_movement_id": f"mm-{tid}", "account_id": "acc-1",
        "account_name": "Operating", "account_type": "checking", "transaction_type": ttype,
        "status": status, "amount": {"amount": amount, "currency": "USD"},
        "initiated_at": at.isoformat(), "posted_at": at.isoformat(),
        "counterparty_name": vendor, "attachments": [], "lines": None,
    })  # fmt: skip


def snap(txns: list[Transaction], balances: dict[str, int]) -> Snapshot:
    accounts = [
        Account(id=f"acc-{i}", account_type=kind, balance=Money.of(cents), account_name=kind)
        for i, (kind, cents) in enumerate(balances.items())
    ]
    return Snapshot(source="test", fetched_at="2026-07-01T00:00:00Z",
                    business=Business(id="b", legal_name="Acme Inc", dba="Acme"),
                    accounts=accounts, transactions=txns)  # fmt: skip


def test_average_rounds_toward_zero() -> None:
    assert average(10, 3) == 3
    assert average(-10, 3) == -3


def test_operating_excludes_transfers_and_unsettled() -> None:
    s = snap([raw("a", -100, dt.date(2026, 6, 1)),
              raw("b", -500, dt.date(2026, 6, 1), ttype="credit_repayment"),
              raw("c", -700, dt.date(2026, 6, 1), status="pending")], {})  # fmt: skip
    assert [t.id for t in operating(s.bank_transactions(TZ))] == ["a"]


def test_flow_window_is_inclusive() -> None:
    s = snap([raw("a", -100, dt.date(2026, 6, 1)), raw("b", 300, dt.date(2026, 6, 7)),
              raw("c", -50, dt.date(2026, 6, 8))], {})  # fmt: skip
    f = flow(s.bank_transactions(TZ), dt.date(2026, 6, 1), dt.date(2026, 6, 7))
    assert (f.inflow_cents, f.outflow_cents, f.net_cents, f.count) == (300, -100, 200, 2)


def test_burn_and_runway() -> None:
    txns = [raw(f"m{m}", -300000, dt.date(2026, m, 15)) for m in (3, 4, 5)]
    txns.append(raw("rev", 150000, dt.date(2026, 5, 20), ttype="ach_credit"))
    txns.append(raw("june", -999999, dt.date(2026, 6, 2)))  # current month: not in burn
    bank = snap(txns, {}).bank_transactions(TZ)
    b = burn(bank, dt.date(2026, 6, 10))
    assert b.months == ["2026-03", "2026-04", "2026-05"]
    assert b.monthly_net_cents == [-300000, -300000, -150000]
    assert b.net_burn_cents == 250000
    assert b.gross_burn_cents == 300000
    assert runway(1000000, b).months_tenths == 40
    assert "2026-03 to 2026-05" in b.method


def test_no_runway_when_cash_flow_is_positive() -> None:
    bank = snap([raw("r", 500000, dt.date(2026, 5, 2), ttype="ach_credit")], {}).bank_transactions(
        TZ
    )
    b = burn(bank, dt.date(2026, 6, 10))
    assert b.net_burn_cents < 0
    assert runway(100, b).months_tenths is None


def test_burn_window_crosses_a_year_boundary() -> None:
    b = burn([], dt.date(2026, 2, 3))
    assert b.months == ["2025-11", "2025-12", "2026-01"]


def test_brief_facts_on_a_small_snapshot() -> None:
    txns = [
        raw("old", -1000, dt.date(2026, 5, 1), "Known"),
        raw("w1", -20000, dt.date(2026, 6, 25), "Known"),
        raw("w2", -60000, dt.date(2026, 6, 28), "Fresh Vendor"),
        raw("in", 90000, dt.date(2026, 6, 29), "Customer", ttype="ach_credit"),
        raw("p", -500, dt.date(2026, 6, 30), "Known", status="pending"),
    ]
    facts = compute_brief(snap(txns, {"checking": 500000, "savings": 100000, "credit": -70000}),
                          tz=TZ, as_of=dt.date(2026, 6, 30), alerts=[])  # fmt: skip
    assert facts.business_name == "Acme"
    assert facts.cash_total_cents == 600000
    assert [a.account_type for a in facts.accounts] == ["checking", "savings"]
    assert (facts.week_start, facts.week_end) == (dt.date(2026, 6, 24), dt.date(2026, 6, 30))
    assert facts.this_week.net_cents == 10000
    assert [t.transaction_id for t in facts.top_outflows] == ["w2", "w1"]
    assert [v.vendor for v in facts.new_vendors] == ["Fresh Vendor"]
    assert (facts.pending_count, facts.pending_cents) == (1, -500)
    assert facts.reconciliation is None


def test_brief_on_bundled_sandbox_with_report() -> None:
    snapshot = load_bundled_sandbox()
    bank = snapshot.bank_transactions(TZ)
    period = Period(start=dt.date(2026, 11, 1), end=dt.date(2026, 11, 30))
    report = reconcile(bank, [SourceInput("gl", "gl", [])], period=period, timezone=TZ.key)
    facts = compute_brief(snapshot, tz=TZ, report=report)
    assert facts.as_of == dt.date(2026, 11, 30)
    assert facts.cash_total_cents == sum(
        a.balance.amount for a in snapshot.accounts if a.account_type in ("checking", "savings")
    )
    assert facts.burn.net_burn_cents > 0
    assert facts.runway.months_tenths == facts.cash_total_cents * 10 // facts.burn.net_burn_cents
    assert facts.reconciliation is not None
    assert facts.reconciliation.report_digest == report.digest
    assert facts.reconciliation.unmatched_bank == report.sources[0].counts.bank_unmatched


@pytest.mark.parametrize("as_of", [dt.date(2026, 11, 30), dt.date(2026, 10, 15)])
def test_brief_is_deterministic(as_of: dt.date) -> None:
    snapshot = load_bundled_sandbox()
    assert compute_brief(snapshot, tz=TZ, as_of=as_of) == compute_brief(
        snapshot, tz=TZ, as_of=as_of
    )
