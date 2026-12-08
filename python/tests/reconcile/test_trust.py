"""Trust rules: validation, specificity, order independence, classification."""

from __future__ import annotations

import random
import re
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from tally.models.records import BankTransaction, SourceRecord
from tally.reconcile.engine import SourceInput
from tally.reconcile.model import Match, MatchStatus
from tally.reconcile.report import reconcile
from tally.reconcile.trust import (
    FieldName,
    Side,
    TrustClassifier,
    TrustRule,
    TrustRuleError,
    TrustRules,
    load_trust_rules,
)

from .factories import PERIOD, bank, rec


def classify(
    rules: TrustRules, banks: list[BankTransaction], recs: list[SourceRecord]
) -> list[Match]:
    report = reconcile(banks, [SourceInput("gl", "gl", recs)], period=PERIOD,
                       timezone="UTC", classify=TrustClassifier(rules))  # fmt: skip
    return report.sources[0].matches


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "trust_rules.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_missing_or_empty_file_gives_defaults(tmp_path: Path) -> None:
    assert load_trust_rules(None) == TrustRules()
    assert load_trust_rules(tmp_path / "none.yaml") == TrustRules()
    assert load_trust_rules(write(tmp_path, "")) == TrustRules()


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("version: 2\nrules: []\n", "unsupported version 2"),
        ("- just a list\n", "expected a mapping"),
        ("rules: [\n", "not valid YAML"),
        ("rules:\n  - field: colour\n", "rules.0.field"),
        ("rules:\n  - field: amount\n    max_days: 3\n", "max_days does not apply"),
        ("rules:\n  - field: date\n    vendor: A\n    category: B\n", "not both"),
        ("rules:\n  - field: amount\n    surprise: 1\n", "Extra inputs"),
        (
            "rules:\n  - field: amount\n    vendor: Acme Inc\n"
            "  - field: amount\n    vendor: ACME\n",
            "rules[1] repeats the amount rule for vendor 'ACME' (also rules[0])",
        ),
        (
            "rules:\n  - field: date\n  - field: date\n    trust: books\n",
            "repeats the default date rule",
        ),
    ],
)
def test_invalid_files_name_the_problem(tmp_path: Path, text: str, message: str) -> None:
    with pytest.raises(TrustRuleError, match=re.escape(message)):
        load_trust_rules(write(tmp_path, text))


def test_specificity_vendor_over_category_over_default() -> None:
    rules = TrustRules(
        rules=(
            TrustRule(field=FieldName.AMOUNT, max_difference_cents=0),
            TrustRule(field=FieldName.AMOUNT, category="Travel", max_difference_cents=100),
            TrustRule(field=FieldName.AMOUNT, vendor="Delta Air Lines", max_difference_cents=500),
        )
    )
    (vendor,) = rules.rules_for(FieldName.AMOUNT, ["DELTA AIR LINES INC"], "travel")
    assert vendor.vendor
    (category,) = rules.rules_for(FieldName.AMOUNT, ["United"], "Travel")
    assert category.category == "Travel"
    (default,) = rules.rules_for(FieldName.AMOUNT, ["United"], None)
    assert default.scope == (0, "")
    # A field with no rule at all falls back to the built-in default.
    (builtin,) = rules.rules_for(FieldName.DATE, [], None)
    assert builtin.max_days == 3


def _two_vendor_rules(*, bank_cents: int, books_cents: int, books_side: Side) -> TrustRules:
    return TrustRules(rules=(
        TrustRule(field=FieldName.AMOUNT, vendor="Acme Supplies", max_difference_cents=books_cents,
                  trust=books_side),
        TrustRule(field=FieldName.AMOUNT, vendor="Northwind Traders",
                  max_difference_cents=bank_cents),
    ))  # fmt: skip


def test_every_matching_vendor_rule_must_allow_the_difference() -> None:
    """The books say Acme, the bank says Northwind, and each has a vendor rule. The
    stricter one decides, in either order (the first-listed rule used to win)."""
    banks = [bank("b1", -10000, 5, "Northwind Traders", description="PAYMENT INV-1")]
    recs = [rec("r1", -9800, 5, "Acme Supplies", reference="INV-1")]
    for books_cents, bank_cents in ((500, 100), (100, 500)):
        rules = _two_vendor_rules(bank_cents=bank_cents, books_cents=books_cents,
                                  books_side=Side.BANK)  # fmt: skip
        flipped = TrustRules(rules=tuple(reversed(rules.rules)))
        for r in (rules, flipped):
            (m,) = classify(r, banks, recs)
            assert m.status is MatchStatus.REVIEW
            assert any("allows $1.00" in reason for reason in m.review_reasons)
    lenient = _two_vendor_rules(bank_cents=500, books_cents=500, books_side=Side.BANK)
    (m,) = classify(lenient, banks, recs)
    assert m.status is MatchStatus.AUTO


def test_vendor_rules_that_trust_different_sides_send_to_review() -> None:
    banks = [bank("b1", -10000, 5, "Northwind Traders", description="PAYMENT INV-1")]
    recs = [rec("r1", -9800, 5, "Acme Supplies", reference="INV-1")]
    rules = _two_vendor_rules(bank_cents=500, books_cents=500, books_side=Side.BOOKS)
    for r in (rules, TrustRules(rules=tuple(reversed(rules.rules)))):
        (m,) = classify(r, banks, recs)
        assert m.status is MatchStatus.REVIEW
        assert m.review_reasons == [
            "the amount rule for vendor 'Acme Supplies' and amount rule for vendor "
            "'Northwind Traders' trust different sides"
        ]
        assert m.resolved["amount_from"] == "books"


def test_amount_difference_needs_review_by_default() -> None:
    (m,) = classify(TrustRules(), [bank("b1", -10000, 5)], [rec("r1", -9900, 5)])
    assert m.status is MatchStatus.REVIEW
    assert m.review_reasons == ["amounts differ by -$1.00; the default amount rule allows $0.00"]


def test_vendor_rule_auto_accepts_a_small_difference() -> None:
    rules = TrustRules(
        rules=(TrustRule(field=FieldName.AMOUNT, vendor="Acme Supplies", max_difference_cents=100),)
    )
    (m,) = classify(rules, [bank("b1", -10000, 5)], [rec("r1", -9900, 5)])
    assert m.status is MatchStatus.AUTO


def test_bps_limit() -> None:
    rules = TrustRules(rules=(TrustRule(field=FieldName.AMOUNT, max_difference_bps=150),))
    (ok,) = classify(rules, [bank("b1", -10000, 5)], [rec("r1", -9900, 5)])
    assert ok.status is MatchStatus.AUTO
    (no,) = classify(rules, [bank("b1", -10000, 5)], [rec("r1", -9700, 5)])
    assert "allows 150 bps" in no.review_reasons[0]


def test_date_and_vendor_rules() -> None:
    (late,) = classify(TrustRules(), [bank("b1", -500, 5)], [rec("r1", -500, 10, "Acme Supply")])
    assert any("5 day(s) apart" in r for r in late.review_reasons)
    (weak,) = classify(TrustRules(), [bank("b1", -500, 5, "Zeta")], [rec("r1", -500, 5, "Q")])
    assert any("vendor similarity" in r for r in weak.review_reasons)


def test_groups_reviewed_unless_disabled() -> None:
    banks = [bank("b1", -1000, 5)]
    recs = [rec("r1", -600, 5), rec("r2", -400, 5)]
    (m,) = classify(TrustRules(), banks, recs)
    assert m.status is MatchStatus.REVIEW
    (m2,) = classify(TrustRules(review_groups=False), banks, recs)
    assert m2.status is MatchStatus.AUTO


def test_resolved_values_follow_the_trusted_side() -> None:
    rules = TrustRules(
        rules=(
            TrustRule(field=FieldName.AMOUNT, trust=Side.BOOKS, max_difference_cents=500),
            TrustRule(field=FieldName.DATE, trust=Side.BOOKS, max_days=3),
        )
    )
    (m,) = classify(rules, [bank("b1", -10000, 5, "ACME SUPPLIES")], [rec("r1", -9900, 7)])
    assert m.resolved["amount"] == "-99.00"
    assert m.resolved["amount_from"] == "books"
    assert m.resolved["date"] == "2026-01-07"
    assert m.resolved["vendor"] == "ACME SUPPLIES"


def test_example_file_loads(tmp_path: Path) -> None:
    from tally.demo import DEMO_TRUST_RULES  # noqa: PLC0415 - keep demo import local to this test

    rules = load_trust_rules(write(tmp_path, DEMO_TRUST_RULES))
    assert len(rules.rules) == 4


RULE_POOL = [
    TrustRule(field=FieldName.AMOUNT, max_difference_cents=0),
    TrustRule(field=FieldName.AMOUNT, vendor="Acme Supplies", max_difference_cents=300),
    TrustRule(field=FieldName.AMOUNT, category="Travel", max_difference_bps=50),
    TrustRule(field=FieldName.DATE, max_days=1),
    TrustRule(field=FieldName.DATE, vendor="Northwind", max_days=5),
    TrustRule(field=FieldName.VENDOR, min_similarity=95),
    # A second vendor rule for a pair whose two sides name different vendors.
    TrustRule(field=FieldName.AMOUNT, vendor="Globex", max_difference_cents=50, trust=Side.BOOKS),
    TrustRule(field=FieldName.AMOUNT, vendor="Initech", max_difference_cents=400),
]


@settings(max_examples=60, deadline=None)
@given(st.lists(st.integers(0, len(RULE_POOL) - 1), unique=True), st.integers(0, 2**32))
def test_rule_order_never_matters(picks: list[int], seed: int) -> None:
    chosen = [RULE_POOL[i] for i in picks]
    shuffled = chosen[:]
    random.Random(seed).shuffle(shuffled)
    banks = [bank("b1", -10000, 5), bank("b2", -800, 6, "Northwind"), bank("b3", -300, 9),
             bank("b4", -5000, 12, "Initech", description="INV-4")]  # fmt: skip
    recs = [rec("r1", -9800, 5), rec("r2", -800, 10, "NORTHWIND"), rec("r3", -300, 7, "Acme"),
            rec("r4", -4900, 12, "Globex", reference="INV-4")]  # fmt: skip
    a = classify(TrustRules(rules=tuple(chosen)), banks, recs)
    b = classify(TrustRules(rules=tuple(shuffled)), banks, recs)
    assert a == b
