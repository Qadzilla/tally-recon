"""The read-only data tools used by both Q&A paths, on the evaluation's demo workspace."""

from __future__ import annotations

import pytest

from tally.ai.tools import LIST_LIMIT, TOOL_SPECS, QAData, ToolError, run_tool, tool_names


def test_vendor_matching_is_whole_word_prefix_then_fuzzy(qa_data: QAData) -> None:
    assert qa_data.match_vendors("OpenAI") == ["OpenAI", "OpenAI ChatGPT Team"]
    assert qa_data.match_vendors("Zzyzx Holdings") == []
    assert qa_data.match_vendors("Datadogg") == ["Datadog"]  # fuzzy fallback
    assert qa_data.match_vendors("   ") == []


def test_search_orders_and_truncates(qa_data: QAData) -> None:
    newest = run_tool(qa_data, "search_transactions", {"direction": "out"})
    dates = [t["date"] for t in newest["transactions"]]
    assert dates == sorted(dates, reverse=True)
    assert newest["truncated"]
    assert len(newest["transactions"]) == LIST_LIMIT
    assert all(t["amount_cents"] < 0 for t in newest["transactions"])
    largest = run_tool(qa_data, "search_transactions", {"order": "largest", "direction": "out"})
    sizes = [abs(t["amount_cents"]) for t in largest["transactions"]]
    assert sizes == sorted(sizes, reverse=True)
    assert largest["total_cents"] == newest["total_cents"]


def test_search_filters_combine(qa_data: QAData) -> None:
    out = run_tool(
        qa_data,
        "search_transactions",
        {"vendor": "OpenAI", "start": "2026-09-01", "end": "2026-11-30", "direction": "out"},
    )
    assert out["filters"]["vendor_matches"] == ["OpenAI", "OpenAI ChatGPT Team"]
    assert out["count"] >= len(out["transactions"]) > 0
    assert out["truncated"] == (out["count"] > LIST_LIMIT)
    assert all("2026-09-01" <= t["date"] <= "2026-11-30" for t in out["transactions"])
    whole = run_tool(
        qa_data,
        "aggregate",
        {"vendor": "OpenAI", "start": "2026-09-01", "end": "2026-11-30", "direction": "out"},
    )
    assert (whole["count"], whole["total_cents"]) == (out["count"], out["total_cents"])
    pending = run_tool(qa_data, "search_transactions", {"status": "pending"})
    assert all(t["status"] == "pending" for t in pending["transactions"])


def test_aggregate_groups_sum_to_the_total(qa_data: QAData) -> None:
    for by in ("vendor", "category", "type", "none"):
        out = run_tool(
            qa_data,
            "aggregate",
            {"group_by": by, "start": "2026-10-01", "end": "2026-10-31", "direction": "out"},
        )
        if not out["groups_truncated"]:
            assert sum(g["total_cents"] for g in out["groups"]) == out["total_cents"]
        assert sum(g["count"] for g in out["groups"]) <= out["count"]
    months = run_tool(qa_data, "aggregate", {"group_by": "month", "direction": "out"})
    keys = [g["key"] for g in months["groups"]]
    assert keys == sorted(keys)
    assert not months["groups_truncated"]
    assert sum(g["total_cents"] for g in months["groups"]) == months["total_cents"]


def test_aggregate_average_rounds_toward_zero(qa_data: QAData) -> None:
    out = run_tool(qa_data, "aggregate", {"vendor": "Lyft", "direction": "out"})
    (group,) = out["groups"]
    assert group["average_cents"] == -(abs(group["total_cents"]) // group["count"])
    money_in = run_tool(qa_data, "aggregate", {"direction": "in"})
    (inflow,) = money_in["groups"]
    assert inflow["average_cents"] == inflow["total_cents"] // inflow["count"]


def test_category_filter(qa_data: QAData) -> None:
    out = run_tool(qa_data, "search_transactions", {"category": "Travel", "direction": "out"})
    assert out["count"] > 0
    assert all(t["category"] == "Travel" for t in out["transactions"])


def test_balances_and_reconciliation(qa_data: QAData) -> None:
    bal = run_tool(qa_data, "balances", {})
    assert bal["cash_total_cents"] == sum(a["balance_cents"] for a in bal["cash_accounts"])
    assert bal["runway_months_tenths"] is not None
    assert bal["burn_method"]
    assert bal["runway_method"]
    recon = run_tool(qa_data, "reconciliation_status", {})
    assert recon["available"]
    assert qa_data.report is not None
    bank = qa_data.report.bank
    assert recon["bank_in_period"] == (
        recon["bank_reconciled"] + recon["bank_partial"] + recon["bank_unreconciled"]
        + bank.not_covered + sum(bank.excluded_by_status.values())
    )  # fmt: skip
    assert recon["unmatched_bank_count"] == sum(
        len(s.unmatched_bank) for s in qa_data.report.sources
    )
    no_report = QAData(qa_data.snapshot, qa_data.tz, alerts=[])
    assert run_tool(no_report, "reconciliation_status", {})["available"] is False


def test_alerts_filter(qa_data: QAData) -> None:
    every = run_tool(qa_data, "list_alerts", {})
    assert every["count"] > 0
    dupes = run_tool(qa_data, "list_alerts", {"type": "duplicate_charge"})
    assert dupes["count"] > 0
    assert all(a["type"] == "duplicate_charge" for a in dupes["alerts"])
    high = run_tool(qa_data, "list_alerts", {"severity": "high"})
    assert all(a["severity"] == "high" for a in high["alerts"])
    none = run_tool(qa_data, "list_alerts", {"start": "2023-01-01", "end": "2023-01-02"})
    assert none["count"] == 0


@pytest.mark.parametrize(
    ("name", "args", "message"),
    [
        ("nope", {}, "unknown tool"),
        ("aggregate", {"start": "October"}, "start must be a date"),
        ("aggregate", {"start": "2026-02-01", "end": "2026-01-01"}, "is after end"),
        ("aggregate", {"direction": "sideways"}, "direction must be one of"),
        ("aggregate", {"category": "Snacks"}, "category must be one of"),
        ("aggregate", {"group_by": "weekday"}, "group_by must be one of"),
        ("search_transactions", {"order": "oldest"}, "order must be newest or largest"),
    ],
)
def test_bad_tool_input_is_a_tool_error(
    qa_data: QAData, name: str, args: dict[str, str], message: str
) -> None:
    with pytest.raises(ToolError, match=message):
        run_tool(qa_data, name, args)


def test_tool_specs_cover_every_tool() -> None:
    assert [s.name for s in TOOL_SPECS] == list(tool_names())
    for spec in TOOL_SPECS:
        assert spec.input_schema["type"] == "object"
        assert spec.input_schema["additionalProperties"] is False
