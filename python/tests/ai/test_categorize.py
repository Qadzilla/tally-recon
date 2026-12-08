"""Categorization: type rules, keyword rules, cache, model answers and their validation."""

from __future__ import annotations

import datetime as dt
import json
from collections import Counter
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from tally.ai.categorize import (
    UNCATEGORIZED,
    Categorizer,
    CategoryCache,
    CategoryRuleError,
    default_rules,
    load_rules,
    parse_answer,
)
from tally.ai.provider import OfflineProvider, ProviderError
from tally.models.money import Money
from tally.models.records import BankTransaction
from tally.snapshot import load_bundled_sandbox
from tests.ai.fakes import ScriptedProvider

TZ = ZoneInfo("America/New_York")


def tx(tid: str, vendor: str, *, ttype: str = "card_debit", description: str | None = None,
       amount: int = -1000) -> BankTransaction:  # fmt: skip
    at = dt.datetime(2026, 6, 1, 12, tzinfo=TZ)
    return BankTransaction(
        id=tid, money_movement_id="mm", account_id="a", account_name="Credit",
        account_type="credit", transaction_type=ttype, status="settled",
        amount=Money.of(amount), initiated_at=at, posted_at=None, date=at.date(),
        posted_date=None, counterparty=vendor, description=description,
    )  # fmt: skip


def test_type_rules_come_first() -> None:
    out = Categorizer().categorize([
        tx("1", "Customer Inc", ttype="ach_credit", amount=5000),
        tx("2", "Credit Account", ttype="credit_repayment"),
        tx("3", "Rho", ttype="wire_fee"),
        tx("4", "Google Ads", ttype="card_refund", amount=500),
    ])  # fmt: skip
    assert [(o.category, o.source) for o in out.values()] == [
        ("Money in", "type"), ("Transfers", "type"), ("Bank fees", "type"),
        ("Refunds and returns", "type"),
    ]  # fmt: skip


def test_keyword_rules_match_whole_words() -> None:
    out = Categorizer().categorize([
        tx("1", "GOOGLE ADS"), tx("2", "Amazon Web Services", ttype="ach_debit"),
        tx("3", "Amazon"), tx("4", "Cooley LLP", ttype="ach_debit"),
        tx("5", "Mystery", description="UNITED AIRLINES 0162"), tx("6", "Lawson Bakery"),
    ])  # fmt: skip
    got = {k: (v.category, v.source, v.detail) for k, v in out.items()}
    assert got["1"] == ("Advertising", "rule", "google ads")
    assert got["2"] == ("Cloud and hosting", "rule", "amazon web services")
    assert got["3"] == ("Office and supplies", "rule", "amazon")
    assert got["4"] == ("Professional services", "rule", "llp")
    assert got["5"][0] == "Travel"
    assert got["6"] == (UNCATEGORIZED, "none", "")  # "law" is not a word in "lawson"


def test_workspace_rules_take_precedence(tmp_path: Path) -> None:
    path = tmp_path / "category_rules.yaml"
    path.write_text("version: 1\nrules:\n  - category: Software\n    keywords: [amazon]\n")
    out = Categorizer(rules=load_rules(path)).categorize([tx("1", "Amazon")])
    assert out["1"].category == "Software"
    assert load_rules(tmp_path / "missing.yaml") == default_rules()


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("version: 1\nrules:\n  - category: Snacks\n    keywords: [x]\n", "unknown category"),
        ("version: 2\nrules: []\n", "version"),
        ("rules: [", "category_rules.yaml"),
        ("version: 1\nrules:\n  - category: Software\n    keywords: []\n", "keywords"),
    ],
)
def test_bad_rule_files_are_reported(tmp_path: Path, body: str, message: str) -> None:
    path = tmp_path / "category_rules.yaml"
    path.write_text(body)
    with pytest.raises(CategoryRuleError, match=message):
        load_rules(path)


def test_offline_leaves_unknown_vendors_uncategorized() -> None:
    out = Categorizer(provider=OfflineProvider()).categorize([tx("1", "Zyx Widgets")])
    assert (out["1"].category, out["1"].source) == (UNCATEGORIZED, "none")


def test_model_answers_are_used_cached_and_labelled(tmp_path: Path) -> None:
    cache_path = tmp_path / "cache" / "categories.json"
    fake = ScriptedProvider('{"Zyx Widgets": "Inventory and shipping", "Qrs Labs": "Software"}')
    txns = [tx("1", "Zyx Widgets"), tx("2", "Zyx Widgets"), tx("3", "Qrs Labs")]
    out = Categorizer(provider=fake, cache=CategoryCache(cache_path)).categorize(txns)
    assert {k: (v.category, v.source, v.detail) for k, v in out.items()} == {
        "1": ("Inventory and shipping", "llm", "scripted-model"),
        "2": ("Inventory and shipping", "llm", "scripted-model"),
        "3": ("Software", "llm", "scripted-model"),
    }
    sent = json.loads(fake.requests[0].messages[0]["content"].split("\n\n", 2)[2])
    assert [v["vendor"] for v in sent] == ["Qrs Labs", "Zyx Widgets"]
    assert sent[1]["transactions"] == 2
    # A second run reads the cache and does not call the model.
    again = Categorizer(provider=ScriptedProvider(), cache=CategoryCache(cache_path))
    second = again.categorize(txns)
    assert {v.source for v in second.values()} == {"cache"}
    assert json.loads(cache_path.read_text())["version"] == 1


def test_invalid_answers_are_corrected_once_then_left_uncategorized() -> None:
    fake = ScriptedProvider(
        'Sure! {"Zyx Widgets": "Snacks", "Qrs Labs": "Software", "Other Co": "Software"}',
        '{"Zyx Widgets": "Snacks"}',
    )
    out = Categorizer(provider=fake).categorize([tx("1", "Zyx Widgets"), tx("2", "Qrs Labs")])
    assert (out["1"].category, out["1"].source) == (UNCATEGORIZED, "none")
    assert (out["2"].category, out["2"].source) == ("Software", "llm")
    feedback = fake.requests[1].messages[2]["content"]
    assert '"Snacks" for "Zyx Widgets" is not one of the allowed categories' in feedback
    assert '"Other Co" was not one of the vendors asked about' in feedback
    assert '["Zyx Widgets"]' in feedback


def test_provider_errors_leave_vendors_uncategorized() -> None:
    fake = ScriptedProvider(ProviderError("down"))
    out = Categorizer(provider=fake).categorize([tx("1", "Zyx Widgets")])
    assert out["1"].source == "none"


def test_parse_answer_edge_cases() -> None:
    assert parse_answer("no json here", ["A"]) == ({}, ["the reply did not contain a JSON object"])
    good, errors = parse_answer("{not json}", ["A"])
    assert good == {}
    assert errors[0].startswith("the JSON object could not be parsed")
    good, errors = parse_answer('{"A": "Software"}', ["A", "B"])
    assert good == {"A": "Software"}
    assert errors == ["no category was given for: B"]


def test_bundled_rules_cover_most_sandbox_spend() -> None:
    """Reported, not tuned: the share of sandbox outflows the rules alone categorize."""
    bank = load_bundled_sandbox().bank_transactions(TZ)
    out = Categorizer().categorize(bank)
    sources = Counter(o.source for o in out.values())
    assert sources["type"] + sources["rule"] + sources["none"] == len(bank)
    assert sources["rule"] > sources["none"]
