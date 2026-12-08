"""Vendor normalization and similarity."""

from __future__ import annotations

import re

import pytest
from hypothesis import given
from hypothesis import strategies as st

from tally.reconcile.vendors import (
    best_similarity,
    normalize_reference,
    normalize_vendor,
    reference_matches,
    vendor_similarity,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Figma, Inc.", "figma"),
        ("SQ *Blue Bottle Coffee #1234", "blue bottle coffee"),
        ("PAYPAL *NOTION LABS", "notion labs"),
        ("TST* Joe's Pizza", "joe s pizza"),
        ("UBER TRIP SAN FRANCISCO CA", "uber trip san francisco"),
        ("Acme Hosting 855-555-0142", "acme hosting"),
        ("Café Olé LLC", "cafe ole"),
        ("Co", "co"),  # a lone suffix word is kept rather than emptied
        ("", ""),
    ],
)
def test_normalize_vendor(raw: str, expected: str) -> None:
    assert normalize_vendor(raw) == expected


@pytest.mark.parametrize(
    ("a", "b", "low"),
    [
        ("Cash (Checking)", "Cash(Checking)", 95),
        ("Amazon Web Services", "PAYPAL *AMAZON WEB SERVICES", 95),
        ("WeWork Hudson Yards", "WeWork Huds", 90),  # truncation
        ("Google Cloud", "Gogle Cloud Inc", 90),  # typo plus suffix
        ("GitHub", "GITHUB SAN FRANCISCO CA", 85),
    ],
)
def test_similar_names_score_high(a: str, b: str, low: int) -> None:
    assert vendor_similarity(a, b) >= low


@pytest.mark.parametrize(("a", "b"), [("Notion", "Slack"), ("Gusto", "Brex"), ("Zoom", "")])
def test_different_names_score_low(a: str, b: str) -> None:
    assert vendor_similarity(a, b) < 60


def test_best_similarity_skips_empty() -> None:
    assert best_similarity("Figma", (None, "", "FIGMA INC")) == 100
    assert best_similarity("Figma", (None,)) == 0


def test_reference_matching() -> None:
    assert normalize_reference(" INV-00123 ") == "inv00123"
    assert reference_matches("INV-00123", ("ACH PAYMENT inv 00123 ACME",))
    assert not reference_matches("123", ("ACH 123",))  # too short to be evidence
    assert not reference_matches(None, ("anything",))
    assert not reference_matches("INV-9", (None,))


names = st.text(alphabet=st.characters(categories=("L", "N", "Zs", "P")), max_size=30)


@given(names, names)
def test_similarity_is_symmetric_and_bounded(a: str, b: str) -> None:
    s = vendor_similarity(a, b)
    assert s == vendor_similarity(b, a)
    assert 0 <= s <= 100


@given(names)
def test_normalized_names_are_plain_words(a: str) -> None:
    out = normalize_vendor(a)
    assert re.fullmatch(r"([a-z0-9]+( [a-z0-9]+)*)?", out)
