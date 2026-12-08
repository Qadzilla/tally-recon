"""Matching engine: tiers, tie-breaks, groups, constraints and unmatched reasons."""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence

import pytest

from tally.models.records import BankTransaction, SourceRecord
from tally.reconcile.config import MatchConfig
from tally.reconcile.engine import (
    AcceptedLink,
    Constraints,
    SourceInput,
    match_id,
    pair_content,
)
from tally.reconcile.model import (
    Match,
    MatchStatus,
    ReconReport,
    Shape,
    SourceResult,
    Tier,
    UnmatchedReason,
)
from tally.reconcile.report import ReconcileError, reconcile

from .factories import PERIOD, bank, rec


def run(
    banks: Sequence[BankTransaction],
    recs: Sequence[SourceRecord],
    *,
    kind: str = "gl",
    config: MatchConfig | None = None,
    constraints: Constraints | None = None,
) -> SourceResult:
    report = reconcile(
        banks,
        [SourceInput("gl", kind, recs)],
        period=PERIOD,
        timezone="America/New_York",
        config=config,
        constraints=constraints,
    )
    return report.sources[0]


def only(result: SourceResult) -> Match:
    assert len(result.matches) == 1, result.matches
    return result.matches[0]


# -- tiers ---------------------------------------------------------------------------


def test_exact_match() -> None:
    m = only(run([bank("b1", -1000, 5)], [rec("r1", -1000, 5)]))
    assert (m.tier, m.confidence_bps, m.status) == (Tier.EXACT, 10000, MatchStatus.AUTO)
    assert m.bank_ids == ["b1"]
    assert m.record_ids == ["gl:r1"]
    assert "same date" in m.explanation


def test_exact_by_reference_even_with_a_different_vendor_name() -> None:
    b = bank("b1", -50000, 5, "ACH Payment", description="ACH INV-77812 PAYMENT")
    m = only(run([b], [rec("r1", -50000, 5, "Northwind", reference="INV-77812")]))
    assert m.tier is Tier.EXACT
    assert m.reference_match


def test_strong_match_a_few_days_apart() -> None:
    m = only(run([bank("b1", -1000, 5)], [rec("r1", -1000, 7)]))
    assert m.tier is Tier.STRONG
    assert m.confidence_bps == 9700 - 2 * 200
    assert m.date_difference_days == 2


def test_posted_date_counts_as_a_bank_date() -> None:
    m = only(run([bank("b1", -1000, 5, posted=9)], [rec("r1", -1000, 9)]))
    assert m.tier is Tier.EXACT
    assert m.date_difference_days == 0


def test_fuzzy_by_vendor_within_seven_days() -> None:
    m = only(run([bank("b1", -1000, 5, "Acme Supplies")], [rec("r1", -1000, 11, "Acme Supply")]))
    assert m.tier is Tier.FUZZY
    assert m.status is MatchStatus.REVIEW


def test_fallback_on_amount_and_date_only() -> None:
    m = only(run([bank("b1", -1234, 5, "Zeta Corp")], [rec("r1", -1234, 6, "Unrelated Name")]))
    assert m.tier is Tier.FUZZY
    assert m.confidence_bps == 6000 - 300
    assert m.vendor_similarity < 60


def test_weak_vendor_and_far_date_is_not_matched() -> None:
    result = run([bank("b1", -1234, 5, "Zeta Corp")], [rec("r1", -1234, 10, "Unrelated Name")])
    assert result.matches == []


def test_amount_within_tolerance_is_fuzzy_and_needs_review() -> None:
    m = only(run([bank("b1", -100000, 5)], [rec("r1", -99000, 5)]))
    assert m.tier is Tier.FUZZY
    assert m.amount_difference == -1000
    assert m.status is MatchStatus.REVIEW
    assert any("differ by" in line for line in m.explanation)


def test_amount_outside_tolerance_is_not_matched() -> None:
    # 20% apart: outside the 5% tolerance, but close enough to be reported as a near miss.
    result = run([bank("b1", -100000, 5)], [rec("r1", -80000, 5)])
    assert result.matches == []
    assert result.unmatched_bank[0].reason is UnmatchedReason.NEAR_MISS
    assert "amount differs by -$200.00" in result.unmatched_bank[0].detail
    # Half the amount is not close at all.
    far = run([bank("b1", -100000, 5)], [rec("r1", -50000, 5)])
    assert far.unmatched_bank[0].reason is UnmatchedReason.NO_CANDIDATE


def test_opposite_sign_never_matches() -> None:
    assert run([bank("b1", -1000, 5)], [rec("r1", 1000, 5)]).matches == []


def test_currency_must_agree() -> None:
    assert run([bank("b1", -1000, 5)], [rec("r1", -1000, 5, currency="EUR")]).matches == []


# -- tie-breaks ----------------------------------------------------------------------


def test_closer_date_wins() -> None:
    result = run([bank("b1", -500, 5), bank("b2", -500, 8)], [rec("r1", -500, 7)])
    assert only(result).bank_ids == ["b2"]


def test_equal_candidates_break_ties_by_id() -> None:
    result = run([bank("b2", -500, 5), bank("b1", -500, 5)], [rec("r1", -500, 5)])
    assert only(result).bank_ids == ["b1"]
    assert result.unmatched_bank[0].bank_id == "b2"
    assert result.unmatched_bank[0].reason is UnmatchedReason.POSSIBLE_DUPLICATE


def test_greedy_takes_highest_confidence_first() -> None:
    # r1 fits b1 exactly; r2 fits b1 at 2 days and b2 at 3 days. Greedy gives b1 to r1.
    banks = [bank("b1", -700, 10), bank("b2", -700, 15)]
    recs = [rec("r1", -700, 10), rec("r2", -700, 12)]
    result = run(banks, recs)
    pairs = {(m.bank_ids[0], m.record_ids[0]) for m in result.matches}
    assert pairs == {("b1", "gl:r1"), ("b2", "gl:r2")}


# -- groups --------------------------------------------------------------------------


def test_split_payment_one_bank_many_records() -> None:
    banks = [bank("b1", -30000, 5)]
    recs = [rec("r1", -10000, 5), rec("r2", -15000, 5), rec("r3", -5000, 5)]
    m = only(run(banks, recs))
    assert (m.shape, m.tier) == (Shape.SPLIT, Tier.GROUP)
    assert m.record_ids == ["gl:r1", "gl:r2", "gl:r3"]
    assert m.amount_difference == 0


def test_batched_entry_many_bank_one_record() -> None:
    banks = [bank("b1", -1200, 3), bank("b2", -800, 4)]
    m = only(run(banks, [rec("r1", -2000, 5)]))
    assert m.shape is Shape.BATCH
    assert m.bank_ids == ["b1", "b2"]


def test_group_prefers_fewest_parts() -> None:
    banks = [bank("b1", -1000, 5)]
    recs = [rec("r1", -600, 5), rec("r2", -400, 5), rec("r3", -300, 5), rec("r4", -100, 5)]
    m = only(run(banks, recs))
    assert m.record_ids == ["gl:r1", "gl:r2"]


def test_group_needs_vendor_evidence() -> None:
    banks = [bank("b1", -1000, 5, "Acme Supplies")]
    recs = [rec("r1", -600, 5, "Totally Different"), rec("r2", -400, 5, "Something Else")]
    assert run(banks, recs).matches == []


def test_equal_amount_pairs_beat_groups() -> None:
    banks = [bank("b1", -1000, 5), bank("b2", -600, 5)]
    recs = [rec("r1", -600, 5), rec("r2", -400, 5), rec("r3", -1000, 5)]
    result = run(banks, recs)
    assert {tuple(m.record_ids) for m in result.matches} == {("gl:r1",), ("gl:r3",)}
    assert [u.record_id for u in result.unmatched_records] == ["gl:r2"]


# -- duplicates and unmatched reasons ------------------------------------------------


def test_duplicate_record_is_flagged_not_matched_by_tolerance() -> None:
    banks = [bank("b1", -2500, 5), bank("b2", -2550, 6)]  # b2 could tolerance-match r2
    recs = [rec("r1", -2500, 5), rec("r2", -2500, 5)]
    result = run(banks, recs)
    assert only(result).record_ids == ["gl:r1"]
    (dup,) = result.unmatched_records
    assert dup.reason is UnmatchedReason.POSSIBLE_DUPLICATE
    assert dup.related_ids == ["gl:r1"]


def test_near_miss_explains_the_closest_candidate() -> None:
    result = run([bank("b1", -4321, 5)], [rec("r1", -4321, 20)])
    (ub,) = result.unmatched_bank
    assert ub.reason is UnmatchedReason.NEAR_MISS
    assert ub.related_ids == ["gl:r1"]
    assert "15 day(s) apart" in ub.detail
    (ur,) = result.unmatched_records
    assert ur.reason is UnmatchedReason.NEAR_MISS
    assert ur.related_ids == ["b1"]


def test_near_miss_names_the_match_that_took_it() -> None:
    banks = [bank("b1", -900, 5), bank("b2", -900, 25)]
    result = run(banks, [rec("r1", -900, 5)])
    (ub,) = result.unmatched_bank
    assert ub.reason is UnmatchedReason.NEAR_MISS
    assert "it is matched in m_" in ub.detail


def test_record_outside_period() -> None:
    result = run([], [rec("r1", -900, dt.date(2026, 3, 2))])
    assert result.unmatched_records[0].reason is UnmatchedReason.OUTSIDE_PERIOD


def test_no_candidate() -> None:
    result = run([], [rec("r1", -900, 5)])
    assert result.unmatched_records[0].reason is UnmatchedReason.NO_CANDIDATE


# -- scope ---------------------------------------------------------------------------


def test_pending_and_out_of_period_bank_items_are_excluded() -> None:
    banks = [
        bank("b1", -100, 5, status="pending"),
        bank("b2", -100, dt.date(2025, 12, 31)),
        bank("b3", -100, 6),
    ]
    report = reconcile(banks, [SourceInput("gl", "gl", [])], period=PERIOD,
                       timezone="America/New_York")  # fmt: skip
    assert report.bank.in_period == 2
    assert report.bank.excluded_by_status == {"pending": 1}
    assert report.sources[0].counts.bank_covered == 1


def test_coverage_limits_bank_items_per_source() -> None:
    banks = [bank("b1", -100, 5, ttype="card_debit"), bank("b2", -5000, 5, ttype="ach_debit")]
    result = run(banks, [], kind="bill")
    assert result.counts.bank_covered == 1
    assert result.counts.bank_out_of_coverage == 1
    assert result.unmatched_bank[0].bank_id == "b2"


def test_multi_source_rollup() -> None:
    banks = [bank("b1", -100, 5, ttype="card_debit"), bank("b2", -5000, 5, ttype="ach_debit")]
    sources = [
        SourceInput("gl", "gl", [rec("g1", -100, 5), rec("g2", -5000, 5)]),
        SourceInput("receipts", "receipt", [rec("x1", -100, 5, source="receipts")]),
        SourceInput("bills", "bill", []),
    ]
    report = reconcile(banks, sources, period=PERIOD, timezone="America/New_York")
    by_id = {c.bank_id: c for c in report.bank_coverage}
    assert by_id["b1"].status == "reconciled"
    assert set(by_id["b1"].sources) == {"gl", "receipts"}
    assert by_id["b2"].status == "partial"
    assert by_id["b2"].sources["bills"] is None
    assert (report.bank.reconciled, report.bank.partial) == (1, 1)


def test_duplicate_source_names_rejected() -> None:
    with pytest.raises(ValueError, match="unique"):
        reconcile([], [SourceInput("gl", "gl", []), SourceInput("gl", "gl", [])],
                  period=PERIOD, timezone="UTC")  # fmt: skip


# -- constraints ---------------------------------------------------------------------


def _link(banks: Sequence[BankTransaction], recs: Sequence[SourceRecord]) -> AcceptedLink:
    """An accepted link recorded for these items as they are now."""
    return AcceptedLink("gl", tuple(b.id for b in banks), tuple(r.record_id for r in recs),
                        content=pair_content(banks, recs))  # fmt: skip


def test_rejected_match_is_not_proposed_again() -> None:
    banks = [bank("b1", -1000, 5), bank("b2", -1000, 7)]
    recs = [rec("r1", -1000, 5)]
    first = only(run(banks, recs))
    assert first.bank_ids == ["b1"]
    rejected = {first.id: pair_content(banks[:1], recs)}
    again = only(run(banks, recs, constraints=Constraints(rejected=rejected)))
    assert again.bank_ids == ["b2"]


def test_rejection_lapses_when_the_items_change() -> None:
    """A rejection is about the items the reviewer saw, not about ids that now hold others."""
    banks = [bank("b1", -1000, 5), bank("b2", -1000, 7)]
    seen = rec("r1", -1000, 5, "Old Vendor")
    first = only(run(banks, [seen]))
    rejected = {first.id: pair_content(banks[:1], [seen])}
    now = rec("r1", -1000, 5)  # same id, different vendor: e.g. a row inserted above it
    again = only(run(banks, [now], constraints=Constraints(rejected=rejected)))
    assert again.bank_ids == ["b1"]


def test_accepted_link_is_applied_first() -> None:
    banks = [bank("b1", -1000, 5), bank("b2", -1000, 9)]
    recs = [rec("r1", -1000, 5)]
    link = _link(banks[1:], recs)
    m = only(run(banks, recs, constraints=Constraints(accepted=(link,))))
    assert m.bank_ids == ["b2"]
    assert m.status is MatchStatus.ACCEPTED
    assert "accepted by a reviewer" in m.explanation


def test_accepted_link_with_missing_ids_is_ignored() -> None:
    link = AcceptedLink("gl", ("gone",), ("gl:r1",), content="c_unused")
    m = only(run([bank("b1", -1000, 5)], [rec("r1", -1000, 5)],
                 constraints=Constraints(accepted=(link,))))  # fmt: skip
    assert m.status is MatchStatus.AUTO


def test_accepted_link_is_not_applied_when_the_record_changed() -> None:
    """The reviewer accepted b1 with gl:r1 at -$10.00. The file then gained a row above
    it, so gl:r1 now holds a different record; the acceptance must not carry over."""
    b1 = bank("b1", -1000, 5)
    link = _link([b1], [rec("r1", -1000, 5)])
    changed = [rec("r1", -999999, 5, "Totally Different LLC"), rec("r2", -1000, 5)]
    result = run([b1], changed, constraints=Constraints(accepted=(link,)))
    m = only(result)
    assert m.record_ids == ["gl:r2"]
    assert m.status is MatchStatus.AUTO
    assert [u.record_id for u in result.unmatched_records] == ["gl:r1"]


def test_accepted_link_is_not_applied_when_the_bank_side_changed() -> None:
    link = _link([bank("b1", -1000, 5)], [rec("r1", -1000, 5)])
    m = only(run([bank("b1", -1000, 6)], [rec("r1", -1000, 5)],
                 constraints=Constraints(accepted=(link,))))  # fmt: skip
    assert m.status is not MatchStatus.ACCEPTED


def test_pair_content_ignores_order_and_sees_every_compared_field() -> None:
    b, r = bank("b1", -1000, 5), rec("r1", -1000, 5)
    base = pair_content([b], [r])
    assert pair_content([b, bank("b2", -1, 5)], [r]) == pair_content([bank("b2", -1, 5), b], [r])
    variants = [
        rec("r1", -1001, 5),
        rec("r1", -1000, 6),
        rec("r1", -1000, 5, "Other"),
        r.model_copy(update={"reference": "INV-9"}),
    ]
    assert all(pair_content([b], [v]) != base for v in variants)


def test_accepted_group_link() -> None:
    banks = [bank("b1", -1000, 5)]
    recs = [rec("r1", -700, 5), rec("r2", -300, 5)]
    m = only(run(banks, recs, constraints=Constraints(accepted=(_link(banks, recs),))))
    assert (m.tier, m.status) == (Tier.GROUP, MatchStatus.ACCEPTED)


def test_accepted_link_beyond_thresholds_is_manual() -> None:
    banks, recs = [bank("b1", -1000, 5)], [rec("r1", -1000, 30, "Other")]
    m = only(run(banks, recs, constraints=Constraints(accepted=(_link(banks, recs),))))
    assert (m.tier, m.confidence_bps) == (Tier.MANUAL, 10000)


def test_match_id_is_order_independent() -> None:
    assert match_id("gl", ["b2", "b1"], ["r1"]) == match_id("gl", ["b1", "b2"], ["r1"])
    assert match_id("gl", ["b1"], ["r1"]) != match_id("bills", ["b1"], ["r1"])


# -- report --------------------------------------------------------------------------


def test_totals_balance_with_differences() -> None:
    banks = [bank("b1", -100000, 5), bank("b2", -777, 6)]
    recs = [rec("r1", -99000, 5), rec("r2", -5555, 20, "Nobody")]
    result = run(banks, recs)
    (t,) = result.totals
    assert t.balanced
    assert t.bank_covered == -100777
    assert t.matched_difference == -1000
    assert t.records_unmatched == -5555
    assert t.bank_unmatched == -777


def test_digest_is_stable_and_content_sensitive() -> None:
    def make(amount: int) -> ReconReport:
        return reconcile([bank("b1", amount, 5)], [SourceInput("gl", "gl", [rec("r", -5, 5)])],
                         period=PERIOD, timezone="UTC")  # fmt: skip

    assert make(-5).digest == make(-5).digest
    assert make(-5).digest != make(-6).digest
    assert len(make(-5).digest) == 64


def test_config_rejects_inconsistent_windows() -> None:
    with pytest.raises(ValueError, match="strong_max_days"):
        MatchConfig(strong_max_days=9, fuzzy_max_days=7)
    with pytest.raises(ValueError, match="fuzzy_min_similarity"):
        MatchConfig(fuzzy_min_similarity=95, strong_min_similarity=85)


def test_reconcile_error_type() -> None:
    assert issubclass(ReconcileError, RuntimeError)
