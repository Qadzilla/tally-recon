"""Monthly budgets: the limits file, month-to-date spend, pace and projection."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from tally.ai.tools import QAData
from tally.insights.budgets import (
    BudgetError,
    BudgetsFacts,
    CategoryBudget,
    compute_budgets,
    load_budgets,
    render_budgets,
    set_budget,
)
from tally.workspace import Workspace
from tests.insights.test_metrics import TZ, raw, snap


def data(as_of_day: int = 10) -> QAData:
    """Software: $300 in each of March, April and May; June so far depends on as_of_day."""
    txns = [raw(f"s{m}", -30000, dt.date(2026, m, 3), "Notion") for m in (3, 4, 5)]
    txns += [
        raw("june1", -20000, dt.date(2026, 6, 2), "Notion"),
        raw("june2", -5000, dt.date(2026, 6, 4), "Figma", status="pending"),
        raw("trip", -90000, dt.date(2026, 6, 5), "Delta Air Lines"),
        raw("refund", 20000, dt.date(2026, 6, 6), "Notion", ttype="card_refund"),
        raw("xfer", -500000, dt.date(2026, 6, 6), "Savings", ttype="internal_transfer"),
        raw("mystery", -7777, dt.date(2026, 6, 7), "Acme"),  # uncategorized: no budget
        raw("last", -100, dt.date(2026, 6, as_of_day), "Uber"),
    ]
    return QAData(snap(txns, {"checking": 1_000_000}), TZ)


def by_category(facts: BudgetsFacts) -> dict[str, CategoryBudget]:
    rows = [*facts.budgets, *facts.unbudgeted]
    return {r.category: r for r in rows}


def test_month_to_date_spend_pace_and_projection() -> None:
    facts = compute_budgets(data(10), {"Software": 50000, "Travel": 80000}, "USD")
    assert (facts.month, facts.days_in_month, facts.days_elapsed) == ("2026-06", 30, 10)
    assert not facts.complete
    rows = by_category(facts)
    sw = rows["Software"]
    # Pending counts; the refund and the transfer do not.
    assert sw.spent_cents == 25000
    assert sw.transaction_count == 2
    assert sw.average_cents == 30000
    assert sw.expected_cents == 50000 * 10 // 30
    # Spend so far plus the average daily spend of March to May for the 20 days left.
    assert sw.projected_cents == 25000 + 90000 * 20 // 92
    assert sw.used_bps == 5000
    assert sw.remaining_cents == 25000
    assert sw.status == "on_track"
    travel = rows["Travel"]
    assert travel.spent_cents == 90100
    assert travel.status == "over"
    assert [r.category for r in facts.budgets] == ["Travel", "Software"]  # most used first
    assert facts.limit_cents == 130000
    assert facts.budgeted_spent_cents == 115100
    assert facts.over_count == 1
    assert "Uncategorized" not in rows


def test_projection_past_the_limit_is_at_risk() -> None:
    facts = compute_budgets(data(10), {"Software": 30000}, "USD")
    sw = by_category(facts)["Software"]
    assert sw.spent_cents < 30000 < sw.projected_cents
    assert sw.status == "at_risk"
    assert facts.at_risk_count == 1


def test_a_past_month_is_complete() -> None:
    facts = compute_budgets(data(10), {"Software": 25000}, "USD", "2026-05")
    sw = by_category(facts)["Software"]
    assert facts.complete
    assert facts.days_elapsed == 31
    assert sw.projected_cents == sw.spent_cents == 30000
    assert sw.status == "over"
    assert facts.months[:4] == ["2026-06", "2026-05", "2026-04", "2026-03"]


def test_unknown_month_is_refused() -> None:
    with pytest.raises(BudgetError, match="month must be one of"):
        compute_budgets(data(10), {}, "USD", "2025-01")


def test_unbudgeted_categories_carry_a_suggestion() -> None:
    facts = compute_budgets(data(10), {}, "USD")
    assert facts.budgets == []
    sw = by_category(facts)["Software"]
    assert sw.status == "unbudgeted"
    assert sw.limit_cents is None
    assert sw.suggested_cents == 30000
    assert [r.category for r in facts.unbudgeted][:1] == ["Travel"]


def test_budgets_file_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "budgets.yaml"
    assert load_budgets(path, "USD") == {}
    path.write_text(render_budgets({"Travel": 1250000, "Software": 4500050}, "USD"))
    text = path.read_text()
    assert text.index("Software") < text.index("Travel")  # category order, not insertion order
    assert load_budgets(path, "USD") == {"Travel": 1250000, "Software": 4500050}
    path.write_text("budgets:\n  Travel: '12,500'\n  Software: 300\n")
    assert load_budgets(path, "USD") == {"Travel": 1250000, "Software": 30000}


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("budgets:\n  Groceries: 100\n", "not a spending category"),
        ("budgets:\n  Money in: 100\n", "not a spending category"),
        ("budgets:\n  Travel: 0\n", "more than zero"),
        ("budgets:\n  Travel: -5\n", "more than zero"),
        ("budgets:\n  Travel: 1.234\n", "decimal places"),
        ("budgets:\n  Travel: [1]\n", "must be an amount"),
        ("budgets: [Travel]\n", "expected `budgets:`"),
        ("budgets: {\n", "not valid YAML"),
    ],
)
def test_invalid_budgets_are_refused(tmp_path: Path, body: str, message: str) -> None:
    path = tmp_path / "budgets.yaml"
    path.write_text(body)
    with pytest.raises(BudgetError, match=message):
        load_budgets(path, "USD")


def test_set_budget_writes_the_file_and_the_audit_log(tmp_path: Path) -> None:
    ws = Workspace(tmp_path)
    ws.dir.mkdir()
    assert set_budget(ws, "Travel", 50000, "USD") is None
    assert set_budget(ws, "Travel", 60000, "USD") == 50000
    assert set_budget(ws, "Software", 1000, "USD") is None
    assert load_budgets(ws.dir / "budgets.yaml", "USD") == {"Travel": 60000, "Software": 1000}
    assert set_budget(ws, "Travel", None, "USD") == 60000
    assert load_budgets(ws.dir / "budgets.yaml", "USD") == {"Software": 1000}
    events = [e for e in ws.audit.read() if e.event == "budget_set"]
    assert [(e.data["category"], e.data["monthly_cents"], e.data["previous_cents"])
            for e in events] == [("Travel", 50000, None), ("Travel", 60000, 50000),
                                 ("Software", 1000, None), ("Travel", None, 60000)]  # fmt: skip
    with pytest.raises(BudgetError):
        set_budget(ws, "Money in", 100, "USD")
    with pytest.raises(BudgetError):
        set_budget(ws, "Travel", 0, "USD")
