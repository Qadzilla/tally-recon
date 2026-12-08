"""Score a reconciliation report against synthetic ground truth.

Definitions (per source, then summed over sources and runs):

- Links: a predicted link is one match (bank ids, record ids). It is correct if the
  ground truth has the same link. Items that are indistinguishable (same date, amount
  and normalized vendor on the same side) are interchangeable: pairing a record with
  either of two identical card charges counts as correct, because no information in the
  data could tell them apart.
- missing_in_books: predicted = unmatched bank transactions; actual = planted ones.
- missing_in_bank: predicted = unmatched records not flagged as duplicates; actual =
  planted ones.
- duplicate_entry: predicted = unmatched records flagged ``possible_duplicate``;
  actual = planted duplicates.
- amount_mismatch, date_shift, vendor_variant, split_payment, batched_entry: recall is
  the share of planted links of that type the engine found exactly. Precision is the
  share of correct links among the engine's matches that show that trait (amount
  difference; date difference; vendor similarity below 100; split shape; batch shape).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from tally.models.records import BankTransaction, SourceRecord
from tally.reconcile.model import Match, ReconReport, Shape, SourceResult, UnmatchedReason
from tally.reconcile.vendors import normalize_vendor

LINK_TRAITS = ("amount_mismatch", "date_shift", "vendor_variant", "split_payment",
               "batched_entry")  # fmt: skip
SET_TYPES = ("missing_in_books", "missing_in_bank", "duplicate_entry")
PROBLEM_TYPES = (*SET_TYPES, *LINK_TRAITS)


@dataclass
class Tally:
    """Counts behind precision and recall.

    ``correct`` of the ``predicted`` items were right (precision), and ``found`` of the
    ``actual`` items were recovered (recall). For set-valued problems the two
    numerators are equal; for link traits they are counted separately.
    """

    correct: int = 0
    predicted: int = 0
    found: int = 0
    actual: int = 0

    def add(self, other: Tally) -> None:
        self.correct += other.correct
        self.predicted += other.predicted
        self.found += other.found
        self.actual += other.actual

    def precision_bps(self) -> int | None:
        return None if self.predicted == 0 else self.correct * 10000 // self.predicted

    def recall_bps(self) -> int | None:
        return None if self.actual == 0 else self.found * 10000 // self.actual

    def f1_bps(self) -> int | None:
        """Harmonic mean of precision and recall, from the integer counts."""
        if self.predicted == 0 or self.actual == 0:
            return None
        denominator = self.correct * self.actual + self.found * self.predicted
        if denominator == 0:
            return 0
        return 2 * self.correct * self.found * 10000 // denominator

    def as_dict(self) -> dict[str, int | None]:
        return {
            "correct": self.correct,
            "predicted": self.predicted,
            "found": self.found,
            "actual": self.actual,
            "precision_bps": self.precision_bps(),
            "recall_bps": self.recall_bps(),
            "f1_bps": self.f1_bps(),
        }


@dataclass
class Score:
    links: dict[str, Tally] = field(default_factory=dict)
    problems: dict[str, Tally] = field(default_factory=dict)

    def add(self, other: Score) -> None:
        for key, t in other.links.items():
            self.links.setdefault(key, Tally()).add(t)
        for key, t in other.problems.items():
            self.problems.setdefault(key, Tally()).add(t)

    def overall_links(self) -> Tally:
        total = Tally()
        for t in self.links.values():
            total.add(t)
        return total


def _canon_bank(bank: Iterable[BankTransaction]) -> dict[str, str]:
    groups: dict[tuple[Any, ...], list[str]] = {}
    for b in bank:
        key = (b.date, b.amount.amount, b.amount.currency, normalize_vendor(b.counterparty),
               b.account_id)  # fmt: skip
        groups.setdefault(key, []).append(b.id)
    return {i: min(ids) for ids in groups.values() for i in ids}


def _canon_records(records: Iterable[SourceRecord]) -> dict[str, str]:
    groups: dict[tuple[Any, ...], list[str]] = {}
    for r in records:
        key = (r.date, r.amount.amount, r.amount.currency, normalize_vendor(r.vendor))
        groups.setdefault(key, []).append(r.record_id)
    return {i: min(ids) for ids in groups.values() for i in ids}


LinkKey = tuple[tuple[str, ...], tuple[str, ...]]


def _key(bank_ids: Iterable[str], record_ids: Iterable[str], cb: dict[str, str],
         cr: dict[str, str]) -> LinkKey:  # fmt: skip
    return (
        tuple(sorted(cb.get(b, b) for b in bank_ids)),
        tuple(sorted(cr.get(r, r) for r in record_ids)),
    )


def _trait(match: Match, kind: str) -> bool:
    if kind == "amount_mismatch":
        return match.shape is Shape.ONE_TO_ONE and match.amount_difference != 0
    if kind == "date_shift":
        return match.shape is Shape.ONE_TO_ONE and match.date_difference_days > 0
    if kind == "vendor_variant":
        return match.shape is Shape.ONE_TO_ONE and match.vendor_similarity < 100
    if kind == "split_payment":
        return match.shape is Shape.SPLIT
    return match.shape is Shape.BATCH


def score_report(
    report: ReconReport,
    truth: dict[str, Any],
    bank: list[BankTransaction],
    records: dict[str, list[SourceRecord]],
) -> Score:
    """Score ``report`` against ``truth`` (a ground_truth.json mapping)."""
    score = Score()
    cb = _canon_bank(bank)
    for src in report.sources:
        exp = truth["sources"][src.name]
        cr = _canon_records(records[src.name])
        expected = Counter(_key(lk["bank_ids"], lk["record_ids"], cb, cr)
                           for lk in exp["expected_links"])  # fmt: skip
        predicted = Counter(_key(m.bank_ids, m.record_ids, cb, cr) for m in src.matches)
        hits = sum((expected & predicted).values())
        score.links[src.name] = Tally(
            correct=hits, predicted=sum(predicted.values()), found=hits,
            actual=sum(expected.values()),
        )  # fmt: skip
        _score_sets(score, src, truth)
        _score_traits(score, src, truth, expected, cb=cb, cr=cr)
    return score


def _set_tally(predicted: set[str], actual: set[str]) -> Tally:
    hits = len(predicted & actual)
    return Tally(correct=hits, predicted=len(predicted), found=hits, actual=len(actual))


def _score_sets(score: Score, src: SourceResult, truth: dict[str, Any]) -> None:
    planted: dict[str, set[str]] = {k: set() for k in SET_TYPES}
    for p in truth["problems"]:
        if p["source"] != src.name or p["type"] not in planted:
            continue
        ids = p["bank_ids"] if p["type"] == "missing_in_books" else p["record_ids"]
        planted[p["type"]].update(ids)
    unmatched_bank = {u.bank_id for u in src.unmatched_bank}
    dup = {u.record_id for u in src.unmatched_records
           if u.reason is UnmatchedReason.POSSIBLE_DUPLICATE}  # fmt: skip
    other = {u.record_id for u in src.unmatched_records} - dup
    for kind, predicted in (("missing_in_books", unmatched_bank), ("missing_in_bank", other),
                            ("duplicate_entry", dup)):  # fmt: skip
        score.problems.setdefault(kind, Tally()).add(_set_tally(predicted, planted[kind]))


def _score_traits(
    score: Score,
    src: SourceResult,
    truth: dict[str, Any],
    expected: Counter[LinkKey],
    *,
    cb: dict[str, str],
    cr: dict[str, str],
) -> None:
    found = Counter(_key(m.bank_ids, m.record_ids, cb, cr) for m in src.matches)
    for kind in LINK_TRAITS:
        planted = [
            _key(p["bank_ids"], p["record_ids"], cb, cr)
            for p in truth["problems"]
            if p["source"] == src.name and p["type"] == kind
        ]
        recall_tp = sum(1 for k in planted if found[k] > 0)
        claimed = [m for m in src.matches if _trait(m, kind)]
        claimed_ok = sum(1 for m in claimed if expected[_key(m.bank_ids, m.record_ids, cb, cr)])
        tally = Tally(correct=claimed_ok, predicted=len(claimed), found=recall_tp,
                      actual=len(planted))  # fmt: skip
        score.problems.setdefault(kind, Tally()).add(tally)
