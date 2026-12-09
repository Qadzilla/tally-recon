"""The figure validator: what passes, what fails, and why."""

from __future__ import annotations

import datetime as dt
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from tally.ai.validators import FactIndex, cited_ids, extract_claims, validate_text
from tally.models.money import format_minor_units

TX = "019f2000-0000-7000-8000-000000001254"
FACTS: dict[str, Any] = {
    "cash_total_cents": 1104888480,
    "burn": {"net_burn_cents": 52020600, "months": ["2026-08", "2026-09", "2026-10"]},
    "runway": {"months_tenths": 212},
    "this_week": {"count": 39, "outflow_cents": -34173200},
    "comparisons": {"outflow_vs_average_week_bps": 3567},
    "as_of": "2026-11-30",
    "fetched_at": "2026-12-07T23:46:00Z",
    "top": [{"transaction_id": TX, "date": "2026-11-25"}],
    "alerts": [{"id": "a_0123456789abcdef", "title": "Datadog charge is 5.0x usual ($1,200.00)"}],
    "match": "m_fedcba9876543210",
}
INDEX = FactIndex.from_facts(FACTS)


def errors(text: str) -> list[str]:
    return validate_text(text, INDEX)


@pytest.mark.parametrize(
    "text",
    [
        "Cash is $11,048,884.80.",
        "Cash is $11,048,885.",  # $11,048,884.80 rounded to the dollar
        "Cash is about $11.0M and burn is $520.2k a month.",
        "Cash is $11.05 million.",
        "Burn is $520,206 a month; runway is 21.2 months.",
        "Money out was $341,732.00 across 39 transactions, up 35.7% on average.",
        "Money out rose 36% versus the average.",
        "Spending was -$341,732.00 this week.",
        "As of 2026-11-30 (data fetched 2026-12-07T23:46:00Z).",
        "As of November 30, 2026, and on Nov 25 the largest payment cleared.",
        "On 30 November 2026 the week closed.",
        "Burn is measured over August 2026 to 2026-10.",
        f"See [{TX}] and alert a_0123456789ABCDEF.",
        "The Datadog charge was 5.0x usual ($1,200.00).",
        "Burn uses 3 months of data.",
        "1. Cash is $11.0M\n2. Runway is 21.2 months",
        "## Summary\n- Cash is $11.0M",
        "Cash is USD 11,048,884.80.",  # an ISO code instead of a dollar sign
        "Paid via ACH 39 times.",  # three capitals that are not a currency code
    ],
)
def test_supported_text_passes(text: str) -> None:
    assert errors(text) == []


@pytest.mark.parametrize(
    ("text", "fragment"),
    [
        ("Cash is $11,048,884.81.", '"$11,048,884.81"'),  # off by one cent
        ("Cash is $11,048,886.", '"$11,048,886"'),  # wrong at the dollar shown
        ("Burn is $520,000 a month.", '"$520,000"'),  # trailing zeros are exact
        ("Burn is $1M a month.", '"$1M"'),  # needs two significant digits
        ("Cash is $11.1M.", '"$11.1M"'),  # rounded the wrong way
        ("Money out was up 40% on the average.", '"40%"'),  # invented percentage
        ("Money out was up 35.6% on the average.", '"35.6%"'),  # mis-rounded
        ("Runway is 22 months.", '"22"'),  # rounded beyond what the facts say
        ("There were 41 transactions.", '"41"'),  # extra number
        ("As of 2026-11-29.", '"2026-11-29"'),  # wrong date
        ("As of November 29.", '"November 29"'),  # wrong day without year
        ("Burn rose in July 2026.", '"July 2026"'),  # month not in facts
        ("Burn rose in 2026-07.", '"2026-07"'),
        ("See 019f2000-0000-7000-8000-000000009999.", "ID"),  # invented ID
        ("See alert a_ffffffffffffffff.", "ID"),
        ("Due 2026-02-30.", "not a valid date"),
        ("Burn is $3.5 billion.", '"$3.5 billion"'),
        # Figures glued to letters or dressed as list numbering are still figures
        # (found by an independent review; each of these passed before).
        ("We spent USD5,000,000 last month.", '"USD5,000,000"'),
        ("Spend rose up400% this quarter.", '"400%"'),
        ("We spent5000 dollars.", '"5000"'),
        ("1000000. That is what we spent.", '"1000000"'),
    ],
)
def test_unsupported_text_fails(text: str, fragment: str) -> None:
    found = errors(text)
    assert found, text
    assert fragment in found[0]


def test_empty_answer_fails() -> None:
    assert errors("  ") == ["the answer is empty"]


def test_errors_are_listed_once_in_reading_order() -> None:
    found = errors("Paid $5.00, then $5.00, then $7.00 on 2026-01-01.")
    assert found == [
        'amount "$5.00" does not match any figure in the facts',
        'amount "$7.00" does not match any figure in the facts',
        'date "2026-01-01" does not match any figure in the facts',
    ]


def test_claim_kinds_do_not_overlap() -> None:
    kinds = [(c.kind, c.text) for c in extract_claims(f"On 2026-11-30 paid $5.00 ({TX}), 3x.")]
    assert kinds == [("date", "2026-11-30"), ("money", "$5.00"), ("id", TX), ("number", "3x")]


def test_index_reads_keys_by_suffix() -> None:
    idx = FactIndex.from_facts(
        {"a_cents": -150, "b_bps": 1234, "c_tenths": 15, "ratio_pct": 250, "n": 7,
         "flag": True, "none": None, "items": [1, 2], "day": dt.date(2026, 1, 2)}
    )  # fmt: skip
    assert 150 in idx.money_cents
    assert 1234 in idx.percents_bps
    assert set(idx.numbers) >= {1, 2, 7, 2026}
    assert 25000 in idx.percents_bps  # 250 pct written as a percentage
    assert dt.date(2026, 1, 2) in idx.dates
    assert (2026, 1) in idx.months


def test_cited_ids_in_order() -> None:
    assert cited_ids(f"[{TX}] then [m_fedcba9876543210] then [{TX.upper()}]") == [
        TX,
        "m_fedcba9876543210",
    ]


def test_imported_statement_ids_are_citations_and_are_checked() -> None:
    known, invented = "bx-" + "0123456789abcdef0123", "bx-" + "fedcba9876543210fedc"
    assert cited_ids(f"You spent $5.00 at the deli. [{known}]") == [known]
    idx = FactIndex.from_facts({"rows": [{"id": known}]})
    assert validate_text(f"See [{known}].", idx) == []
    assert validate_text(f"See [{invented}].", idx) != []


@given(cents=st.integers(min_value=-(10**12), max_value=10**12))
def test_any_fact_amount_written_exactly_passes(cents: int) -> None:
    idx = FactIndex.from_facts({"x_cents": cents})
    assert validate_text(f"It was {format_minor_units(cents, 'USD')}.", idx) == []


@given(cents=st.integers(min_value=0, max_value=10**12), delta=st.integers(1, 10**6))
def test_any_other_exact_amount_fails(cents: int, delta: int) -> None:
    idx = FactIndex.from_facts({"x_cents": cents})
    text = f"It was {format_minor_units(cents + delta, 'USD')}."
    assert validate_text(text, idx) != []
