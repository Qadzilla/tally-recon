"""Re-derives the sandbox profile numbers quoted in docs/rho-api-notes.md."""

from __future__ import annotations

import json
from collections import Counter
from typing import Any

import yaml

from tests.conftest import CASSETTES, SPEC_PATH


def _transactions() -> list[dict[str, Any]]:
    data = json.loads((CASSETTES / "transactions.json").read_text())
    out: list[dict[str, Any]] = []
    for interaction in data["interactions"]:
        out.extend(interaction["response"]["body"]["transactions"])
    return out


def test_sandbox_profile_matches_notes() -> None:
    txns = _transactions()
    assert len(txns) == 2140
    assert len({t["id"] for t in txns}) == 2140
    status = Counter(t["status"] for t in txns)
    assert status == {"settled": 2120, "failed": 12, "pending": 7, "awaiting_approval": 1}
    acct = Counter(t["account_type"] for t in txns)
    assert acct == {"credit": 1802, "checking": 324, "savings": 7, "rewards": 7}
    types = Counter(t["transaction_type"] for t in txns)
    assert types["card_debit"] == 1780
    assert types["ach_credit"] == 179
    assert types["ach_debit"] == 94
    assert types["credit_repayment"] == 28
    assert {t["amount"]["currency"] for t in txns} == {"USD"}
    assert len({t["counterparty_name"] for t in txns}) == 107
    assert min(t["initiated_at"] for t in txns).startswith("2023-05-31")
    assert max(t["initiated_at"] for t in txns).startswith("2026-11-30")
    assert sum(1 for t in txns if t["initiated_at"] >= "2025-12") == 2117
    assert sum(1 for t in txns if t.get("bank_description")) == 2069
    assert sum(1 for t in txns if t.get("note")) == 326
    assert sum(1 for t in txns if t.get("memo")) == 62
    assert sum(1 for t in txns if t["attachments"]) == 14
    assert sum(1 for t in txns if t.get("lines")) == 5
    assert sum(1 for t in txns if t.get("tracking_number")) == 0
    movements = Counter(t["money_movement_id"] for t in txns)
    assert sum(1 for n in movements.values() if n == 2) == 19
    assert len(data_pages()) == 22


def data_pages() -> list[Any]:
    return list(json.loads((CASSETTES / "transactions.json").read_text())["interactions"])


def test_spec_operation_counts_match_notes() -> None:
    spec = yaml.safe_load(SPEC_PATH.read_text())
    methods = Counter(
        m
        for item in spec["paths"].values()
        for m in item
        if m in ("get", "post", "put", "patch", "delete")
    )
    assert methods == {"get": 42, "post": 9, "patch": 2, "put": 1, "delete": 1}
