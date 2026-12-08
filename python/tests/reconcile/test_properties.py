"""Property tests: accounting, conservation, order independence, bounds."""

from __future__ import annotations

import random

from hypothesis import given, settings
from hypothesis import strategies as st

from tally.models.records import BankTransaction, SourceRecord
from tally.reconcile.engine import SourceInput
from tally.reconcile.model import ReconReport
from tally.reconcile.report import reconcile

from .factories import PERIOD, bank, rec

VENDORS = ["Acme Supplies", "ACME SUPPLIES INC", "Northwind", "SQ *NORTHWIND #12", "Globex"]
AMOUNTS = [-100, -250, -350, -600, -1000, -1050, -2500, 400, 1000]


@st.composite
def books(draw: st.DrawFn) -> tuple[list[BankTransaction], list[SourceRecord]]:
    n_bank = draw(st.integers(0, 12))
    n_rec = draw(st.integers(0, 12))
    banks = [
        bank(
            f"b{i:02d}",
            draw(st.sampled_from(AMOUNTS)),
            draw(st.integers(1, 31)),
            draw(st.sampled_from(VENDORS)),
            ttype=draw(st.sampled_from(["card_debit", "ach_debit"])),
        )
        for i in range(n_bank)
    ]
    recs = [
        rec(
            f"r{i:02d}",
            draw(st.sampled_from(AMOUNTS)),
            draw(st.integers(1, 31)),
            draw(st.sampled_from(VENDORS)),
        )
        for i in range(n_rec)
    ]
    return banks, recs


def _run(banks: list[BankTransaction], recs: list[SourceRecord]) -> ReconReport:
    return reconcile(banks, [SourceInput("gl", "gl", recs)], period=PERIOD,
                     timezone="America/New_York")  # fmt: skip


@settings(max_examples=150, deadline=None)
@given(books())
def test_every_item_is_accounted_for_exactly_once(
    data: tuple[list[BankTransaction], list[SourceRecord]],
) -> None:
    banks, recs = data
    src = _run(banks, recs).sources[0]
    bank_ids = [b for m in src.matches for b in m.bank_ids] + [u.bank_id for u in
                                                              src.unmatched_bank]  # fmt: skip
    rec_ids = [r for m in src.matches for r in m.record_ids] + [u.record_id for u in
                                                               src.unmatched_records]  # fmt: skip
    assert sorted(bank_ids) == sorted(b.id for b in banks)
    assert sorted(rec_ids) == sorted(r.record_id for r in recs)


@settings(max_examples=150, deadline=None)
@given(books())
def test_amounts_are_conserved(data: tuple[list[BankTransaction], list[SourceRecord]]) -> None:
    banks, recs = data
    report = _run(banks, recs)
    assert report.balanced
    for t in report.sources[0].totals:
        assert t.balanced
        assert t.bank_covered == sum(b.amount.amount for b in banks)
        assert t.records_total == sum(r.amount.amount for r in recs)
    for m in report.sources[0].matches:
        assert 0 <= m.confidence_bps <= 10000
        assert 0 <= m.vendor_similarity <= 100
        assert m.amount_difference == m.bank_amount - m.record_amount


@settings(max_examples=100, deadline=None)
@given(books(), st.integers(0, 2**32))
def test_output_does_not_depend_on_input_order(
    data: tuple[list[BankTransaction], list[SourceRecord]], seed: int
) -> None:
    banks, recs = data
    rng = random.Random(seed)
    shuffled_banks, shuffled_recs = banks[:], recs[:]
    rng.shuffle(shuffled_banks)
    rng.shuffle(shuffled_recs)
    assert _run(banks, recs).digest == _run(shuffled_banks, shuffled_recs).digest


@settings(max_examples=100, deadline=None)
@given(books())
def test_identical_pairs_always_match(
    data: tuple[list[BankTransaction], list[SourceRecord]],
) -> None:
    """A record that is a copy of a bank transaction finds some partner of equal amount."""
    banks, _ = data
    mirrored = [rec(f"m{b.id}", b.amount.amount, b.date, b.counterparty) for b in banks]
    src = _run(banks, mirrored).sources[0]
    assert src.counts.records_unmatched == 0
    assert src.counts.bank_unmatched == 0
