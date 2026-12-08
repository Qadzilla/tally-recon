"""Deterministic matching of bank transactions to source records.

For each source, separately:

1. Re-apply matches a reviewer accepted earlier (if every id is still present and free
   and the items still have the content the reviewer saw; see :func:`pair_content`).
2. One-to-one pairs with equal amounts (tiers exact, strong, fuzzy), greedy by the
   documented sort key in :meth:`Pair.sort_key`.
3. One bank transaction to 2-4 records whose amounts sum exactly (split payment).
4. 2-4 bank transactions to one record whose amounts sum exactly (batched entry).
5. Records identical to an already matched record are set aside as possible duplicates.
6. One-to-one pairs whose amounts differ within tolerance (fuzzy), greedy again.
7. Everything left is unmatched, with a reason.

Equal-amount pairs go before the group search so a split piece can never take a
same-amount transaction from its true partner; group search goes before the tolerance
pass so a large piece of a split cannot be paired to the whole bank amount as a
"near" amount. Rejected matches are never proposed again while their items keep the
content the reviewer saw.

The output does not depend on input order: inputs are sorted by id first and every
choice is made by a total order that ends in ids.
"""

from __future__ import annotations

import bisect
import hashlib
import itertools
import json
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from tally.models.money import format_minor_units
from tally.models.records import BankTransaction, SourceRecord
from tally.reconcile.config import MatchConfig, coverage_for, covers
from tally.reconcile.model import (
    Match,
    MatchStatus,
    Period,
    Shape,
    Tier,
    UnmatchedBank,
    UnmatchedReason,
    UnmatchedRecord,
)
from tally.reconcile.scoring import (
    CERTAIN,
    Pair,
    amount_tolerance,
    compatible,
    date_gap,
    gap_bps,
    score_pair,
    vendor_evidence,
)
from tally.reconcile.vendors import vendor_similarity

NEAR_MISS_DAYS = 31


@dataclass(frozen=True)
class SourceInput:
    name: str
    kind: str
    records: Sequence[SourceRecord]
    coverage: tuple[str, ...] | None = None
    fingerprint: str = ""


@dataclass(frozen=True)
class AcceptedLink:
    source: str
    bank_ids: tuple[str, ...]
    record_ids: tuple[str, ...]
    content: str = field(kw_only=True)


@dataclass(frozen=True)
class Constraints:
    """Reviewer decisions that steer matching.

    ``rejected`` maps a match id to the :func:`pair_content` of the items when the match
    was rejected; ``accepted`` lists links with theirs. A decision applies only while the
    items still have that content.
    """

    rejected: Mapping[str, str] = field(default_factory=dict)
    accepted: tuple[AcceptedLink, ...] = ()


Classifier = Callable[[Match, Sequence[BankTransaction], Sequence[SourceRecord]], Match]


def default_classifier(
    match: Match, _banks: Sequence[BankTransaction], _recs: Sequence[SourceRecord]
) -> Match:
    """Without trust rules: exact and strong matches with equal amounts are auto-accepted."""
    if match.status is MatchStatus.ACCEPTED:
        return match
    if match.tier in (Tier.EXACT, Tier.STRONG) and match.amount_difference == 0:
        return match
    reasons = [f"tier {match.tier.value} needs review without trust rules"]
    return match.model_copy(update={"status": MatchStatus.REVIEW, "review_reasons": reasons})


def match_id(source: str, bank_ids: Iterable[str], record_ids: Iterable[str]) -> str:
    key = f"{source}|{','.join(sorted(bank_ids))}|{','.join(sorted(record_ids))}"
    return "m_" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def pair_content(banks: Iterable[BankTransaction], recs: Iterable[SourceRecord]) -> str:
    """Digest of what a reviewer saw: ids, amounts, dates, names and references.

    Ids alone do not identify an item's content: a file without an id column gets row
    numbers as ids, so inserting one row gives every later row a new content under the
    same id. A decision records this digest and is applied only while it still matches.
    """
    items: list[list[str | int]] = []
    for b in sorted(banks, key=lambda b: b.id):
        posted = b.posted_date.isoformat() if b.posted_date else ""
        items.append(["bank", b.id, b.amount.currency, b.amount.amount, b.date.isoformat(),
                      posted, b.counterparty])  # fmt: skip
    for r in sorted(recs, key=lambda r: r.record_id):
        items.append(["record", r.record_id, r.amount.currency, r.amount.amount,
                      r.date.isoformat(), r.vendor, r.reference or ""])  # fmt: skip
    body = json.dumps(items, separators=(",", ":"), ensure_ascii=False)
    return "c_" + hashlib.sha256(body.encode("utf-8")).hexdigest()[:32]


def _money(amount: int, currency: str) -> str:
    return format_minor_units(amount, currency)


def _pct(bps: int) -> str:
    return f"{bps // 100}.{bps % 100:02d}%"


def _explain(
    *,
    currency: str,
    bank_amount: int,
    diff: int,
    days: int,
    sim: int,
    ref: bool,
    parts: str = "",
) -> list[str]:
    lines = []
    if parts:
        lines.append(parts)
    if diff == 0:
        lines.append(f"amounts equal ({_money(bank_amount, currency)})")
    else:
        lines.append(
            f"amounts differ by {_money(diff, currency)} "
            f"({_pct(gap_bps(diff, bank_amount))} of the bank amount)"
        )
    lines.append("same date" if days == 0 else f"dates up to {days} day(s) apart")
    lines.append(f"vendor similarity {sim}/100")
    if ref:
        lines.append("record reference found in the bank text")
    return lines


@dataclass
class _Outcome:
    matches: list[Match]
    unmatched_bank: list[UnmatchedBank]
    unmatched_records: list[UnmatchedRecord]
    covered: list[BankTransaction]
    out_of_coverage: int


class _SourceMatcher:
    def __init__(
        self,
        source: SourceInput,
        bank: Sequence[BankTransaction],
        cfg: MatchConfig,
        constraints: Constraints,
        period: Period,
    ) -> None:
        self.source = source
        self.cfg = cfg
        self.constraints = constraints
        self.period = period
        self.coverage = coverage_for(source.kind, source.coverage)
        in_scope = sorted(bank, key=lambda b: b.id)
        self.covered = [b for b in in_scope if covers(self.coverage, b.transaction_type)]
        self.out_of_coverage = len(in_scope) - len(self.covered)
        self.records = sorted(source.records, key=lambda r: r.record_id)
        self.bank_by_id = {b.id: b for b in self.covered}
        self.rec_by_id = {r.record_id: r for r in self.records}
        self.free_bank = dict(self.bank_by_id)
        self.free_recs = dict(self.rec_by_id)
        self.matches: list[Match] = []
        self.duplicates: dict[str, str] = {}  # record id -> matched record it repeats
        self._bank_index = self._index_bank()

    # -- indexes ---------------------------------------------------------------------

    def _index_bank(self) -> dict[str, tuple[list[int], list[BankTransaction]]]:
        by_currency: dict[str, list[BankTransaction]] = defaultdict(list)
        for b in self.covered:
            by_currency[b.amount.currency].append(b)
        index = {}
        for currency, items in by_currency.items():
            items.sort(key=lambda b: (b.amount.amount, b.id))
            index[currency] = ([b.amount.amount for b in items], items)
        return index

    def _bank_near(self, currency: str, amount: int, spread: int) -> list[BankTransaction]:
        if currency not in self._bank_index:
            return []
        amounts, items = self._bank_index[currency]
        lo = bisect.bisect_left(amounts, amount - spread)
        hi = bisect.bisect_right(amounts, amount + spread)
        return items[lo:hi]

    # -- building matches ------------------------------------------------------------

    def _make(
        self,
        banks: list[BankTransaction],
        recs: list[SourceRecord],
        tier: Tier,
        conf: int,
        status: MatchStatus = MatchStatus.AUTO,
    ) -> Match:
        bank_amount = sum(b.amount.amount for b in banks)
        record_amount = sum(r.amount.amount for r in recs)
        days = max(date_gap(b, r.date) for b in banks for r in recs)
        evidence = [vendor_evidence(b, r) for b in banks for r in recs]
        sim = min(s for s, _ in evidence)
        ref = any(r for _, r in evidence)
        shape = Shape.ONE_TO_ONE
        parts = ""
        if len(recs) > 1:
            shape, parts = Shape.SPLIT, f"{len(recs)} records sum to one bank transaction"
        elif len(banks) > 1:
            shape, parts = Shape.BATCH, f"{len(banks)} bank transactions sum to one record"
        currency = banks[0].amount.currency
        explanation = _explain(
            currency=currency, bank_amount=bank_amount, diff=bank_amount - record_amount,
            days=days, sim=sim, ref=ref, parts=parts,
        )  # fmt: skip
        if status is MatchStatus.ACCEPTED:
            explanation.append("accepted by a reviewer")
        return Match(
            id=match_id(self.source.name, (b.id for b in banks), (r.record_id for r in recs)),
            source=self.source.name,
            shape=shape,
            tier=tier,
            confidence_bps=conf,
            bank_ids=sorted(b.id for b in banks),
            record_ids=sorted(r.record_id for r in recs),
            currency=currency,
            bank_amount=bank_amount,
            record_amount=record_amount,
            amount_difference=bank_amount - record_amount,
            date_difference_days=days,
            vendor_similarity=sim,
            reference_match=ref,
            explanation=explanation,
            status=status,
        )

    def _take(self, match: Match) -> None:
        for bid in match.bank_ids:
            del self.free_bank[bid]
        for rid in match.record_ids:
            del self.free_recs[rid]
        self.matches.append(match)

    def _rejected(self, banks: Iterable[str], recs: Iterable[str]) -> bool:
        bank_ids, rec_ids = list(banks), list(recs)
        content = self.constraints.rejected.get(match_id(self.source.name, bank_ids, rec_ids))
        if content is None:
            return False
        items_b = [self.bank_by_id[b] for b in bank_ids]
        items_r = [self.rec_by_id[r] for r in rec_ids]
        return pair_content(items_b, items_r) == content

    # -- passes ----------------------------------------------------------------------

    def apply_accepted(self) -> None:
        links = [a for a in self.constraints.accepted if a.source == self.source.name]
        for link in sorted(links, key=lambda a: (a.bank_ids, a.record_ids)):
            if not all(b in self.free_bank for b in link.bank_ids):
                continue
            if not all(r in self.free_recs for r in link.record_ids):
                continue
            banks = [self.free_bank[b] for b in sorted(link.bank_ids)]
            recs = [self.free_recs[r] for r in sorted(link.record_ids)]
            if not banks or not recs or not all(compatible(b, r) for b in banks for r in recs):
                continue
            if pair_content(banks, recs) != link.content:
                continue  # the items changed since the decision; match them afresh
            tier, conf = Tier.MANUAL, CERTAIN
            if len(banks) == 1 and len(recs) == 1:
                pair = score_pair(banks[0], recs[0], self.cfg, allow_tolerance=True)
                if pair is not None:
                    tier, conf = pair.tier, pair.conf
            elif sum(b.amount.amount for b in banks) == sum(r.amount.amount for r in recs):
                tier, conf = Tier.GROUP, self._group_conf(banks, recs)
            self._take(self._make(banks, recs, tier, conf, MatchStatus.ACCEPTED))

    def pair_pass(self, *, allow_tolerance: bool) -> None:
        pairs: list[Pair] = []
        for rec in self.free_recs.values():
            if allow_tolerance and rec.record_id in self.duplicates:
                continue
            amount = rec.amount.amount
            spread = 2 * amount_tolerance(amount, self.cfg) if allow_tolerance else 0
            for bank in self._bank_near(rec.amount.currency, amount, spread):
                if bank.id not in self.free_bank:
                    continue
                if allow_tolerance and bank.amount.amount == amount:
                    continue  # equal amounts were settled by the first pass
                pair = score_pair(bank, rec, self.cfg, allow_tolerance=allow_tolerance)
                if pair is not None and not self._rejected([bank.id], [rec.record_id]):
                    pairs.append(pair)
        pairs.sort(key=Pair.sort_key)
        for p in pairs:
            if p.bank.id in self.free_bank and p.rec.record_id in self.free_recs:
                self._take(self._make([p.bank], [p.rec], p.tier, p.conf))

    def _group_conf(self, banks: list[BankTransaction], recs: list[SourceRecord]) -> int:
        days = max(date_gap(b, r.date) for b in banks for r in recs)
        sim = min(vendor_evidence(b, r)[0] for b in banks for r in recs)
        return max(0, 8000 - 100 * days - 10 * (100 - sim))

    def _group_candidates(
        self, anchor_amount: int, pool: list[tuple[int, int, str, int]]
    ) -> list[tuple[int, int, str, int]]:
        """Members whose amount is strictly between zero and the anchor's, nearest first."""
        same_side = [m for m in pool if 0 < abs(m[3]) < abs(anchor_amount)]
        same_side.sort(key=lambda m: (m[0], m[1], m[2]))
        return same_side[: self.cfg.group_max_candidates]

    def _best_subset(
        self, target: int, cands: list[tuple[int, int, str, int]], anchor: str, split: bool
    ) -> list[str] | None:
        """Smallest subset summing to ``target``; ties by weakest similarity, days, ids."""
        for k in range(2, self.cfg.group_max_parts + 1):
            found: list[tuple[int, int, tuple[str, ...]]] = []
            for combo in itertools.combinations(cands, k):
                if sum(m[3] for m in combo) != target:
                    continue
                ids = tuple(sorted(m[2] for m in combo))
                banks, recs = ([anchor], ids) if split else (ids, [anchor])
                if self._rejected(banks, recs):
                    continue
                found.append((max(m[1] for m in combo), max(m[0] for m in combo), ids))
            if found:
                return list(min(found)[2])
        return None

    def split_pass(self) -> None:
        """One bank transaction paid several records."""
        for bank in sorted(self.free_bank.values(), key=lambda b: b.id):
            if bank.id not in self.free_bank:
                continue
            pool = []
            for rec in self.free_recs.values():
                if not compatible(bank, rec):
                    continue
                days = date_gap(bank, rec.date)
                if days > self.cfg.group_max_days:
                    continue
                sim = vendor_evidence(bank, rec)[0]
                if sim >= self.cfg.group_min_similarity:
                    pool.append((days, -sim, rec.record_id, rec.amount.amount))
            cands = self._group_candidates(bank.amount.amount, pool)
            chosen = self._best_subset(bank.amount.amount, cands, bank.id, split=True)
            if chosen:
                recs = [self.free_recs[r] for r in chosen]
                self._take(self._make([bank], recs, Tier.GROUP, self._group_conf([bank], recs)))

    def batch_pass(self) -> None:
        """One record covers several bank transactions."""
        for rec in sorted(self.free_recs.values(), key=lambda r: r.record_id):
            if rec.record_id not in self.free_recs:
                continue
            pool = []
            for bank in self.free_bank.values():
                if not compatible(bank, rec):
                    continue
                days = date_gap(bank, rec.date)
                if days > self.cfg.group_max_days:
                    continue
                sim = vendor_evidence(bank, rec)[0]
                if sim >= self.cfg.group_min_similarity:
                    pool.append((days, -sim, bank.id, bank.amount.amount))
            cands = self._group_candidates(rec.amount.amount, pool)
            chosen = self._best_subset(rec.amount.amount, cands, rec.record_id, split=False)
            if chosen:
                banks = [self.free_bank[b] for b in chosen]
                self._take(self._make(banks, [rec], Tier.GROUP, self._group_conf(banks, [rec])))

    def _matched_records(self) -> dict[tuple[str, int], list[SourceRecord]]:
        index: dict[tuple[str, int], list[SourceRecord]] = defaultdict(list)
        for m in self.matches:
            for rid in m.record_ids:
                r = self.rec_by_id[rid]
                index[(r.amount.currency, r.amount.amount)].append(r)
        return index

    def mark_duplicates(self) -> None:
        """Free records that repeat a matched record (same amount, vendor, nearby date)."""
        matched = self._matched_records()
        for rec in self.free_recs.values():
            twins = matched.get((rec.amount.currency, rec.amount.amount), [])
            best = sorted(
                (abs((rec.date - t.date).days), t.record_id)
                for t in twins
                if abs((rec.date - t.date).days) <= self.cfg.duplicate_max_days
                and vendor_similarity(rec.vendor, t.vendor) >= self.cfg.duplicate_min_similarity
            )
            if best:
                self.duplicates[rec.record_id] = best[0][1]

    # -- unmatched -------------------------------------------------------------------

    def _owner(self) -> dict[str, str]:
        return {i: m.id for m in self.matches for i in (*m.bank_ids, *m.record_ids)}

    def _bank_duplicate(self, bank: BankTransaction, owner: dict[str, str]) -> str | None:
        for other in self._bank_near(bank.amount.currency, bank.amount.amount, 0):
            if other.id == bank.id or other.id not in owner:
                continue
            gap = abs((other.date - bank.date).days)
            close = vendor_similarity(bank.counterparty, other.counterparty)
            if gap <= self.cfg.duplicate_max_days and close >= self.cfg.duplicate_min_similarity:
                return other.id
        return None

    def _near_record(self, bank: BankTransaction) -> tuple[SourceRecord, int, int] | None:
        best: tuple[tuple[int, int, int, int, str], SourceRecord, int, int] | None = None
        for rec in self.records:
            if not compatible(bank, rec):
                continue
            days = date_gap(bank, rec.date)
            diff = bank.amount.amount - rec.amount.amount
            if days > NEAR_MISS_DAYS:
                continue
            sim = vendor_evidence(bank, rec)[0]
            close_amount = diff == 0 or (
                abs(diff) <= 4 * amount_tolerance(bank.amount.amount, self.cfg)
                and sim >= self.cfg.fuzzy_min_similarity
            )
            if not close_amount:
                continue
            key = (0 if diff == 0 else 1, -sim, days, abs(diff), rec.record_id)
            if best is None or key < best[0]:
                best = (key, rec, days, sim)
        return None if best is None else (best[1], best[2], best[3])

    def unmatched_bank(self) -> list[UnmatchedBank]:
        owner = self._owner()
        out = []
        for bank in sorted(self.free_bank.values(), key=lambda b: (b.date, b.id)):
            twin = self._bank_duplicate(bank, owner)
            if twin:
                reason, related = UnmatchedReason.POSSIBLE_DUPLICATE, [twin]
                detail = f"same amount and vendor as matched bank transaction {twin}"
            elif near := self._near_record(bank):
                rec, days, sim = near
                reason, related = UnmatchedReason.NEAR_MISS, [rec.record_id]
                detail = self._near_detail(
                    rec.record_id,
                    bank.amount.amount - rec.amount.amount,
                    currency=bank.amount.currency,
                    days=days,
                    sim=sim,
                    owner=owner,
                )
            else:
                reason, related = UnmatchedReason.NO_CANDIDATE, []
                detail = f"no record with a similar amount within {NEAR_MISS_DAYS} days"
            out.append(
                UnmatchedBank(
                    source=self.source.name,
                    bank_id=bank.id,
                    date=bank.date,
                    amount=bank.amount.amount,
                    currency=bank.amount.currency,
                    counterparty=bank.counterparty,
                    transaction_type=bank.transaction_type,
                    reason=reason,
                    detail=detail,
                    related_ids=related,
                )
            )
        return out

    def _near_detail(
        self, other: str, diff: int, *, currency: str, days: int, sim: int, owner: dict[str, str]
    ) -> str:
        amount = "same amount" if diff == 0 else f"amount differs by {_money(diff, currency)}"
        where = f"; it is matched in {owner[other]}" if other in owner else ""
        return f"closest is {other}: {amount}, {days} day(s) apart, vendor similarity {sim}{where}"

    def _near_bank(self, rec: SourceRecord) -> tuple[BankTransaction, int, int] | None:
        spread = 4 * amount_tolerance(rec.amount.amount, self.cfg)
        best: tuple[tuple[int, int, int, int, str], BankTransaction, int, int] | None = None
        for bank in self._bank_near(rec.amount.currency, rec.amount.amount, spread):
            if not compatible(bank, rec):
                continue
            days = date_gap(bank, rec.date)
            if days > NEAR_MISS_DAYS:
                continue
            diff = bank.amount.amount - rec.amount.amount
            sim = vendor_evidence(bank, rec)[0]
            if diff != 0 and sim < self.cfg.fuzzy_min_similarity:
                continue
            key = (0 if diff == 0 else 1, -sim, days, abs(diff), bank.id)
            if best is None or key < best[0]:
                best = (key, bank, days, sim)
        return None if best is None else (best[1], best[2], best[3])

    def unmatched_records(self) -> list[UnmatchedRecord]:
        owner = self._owner()
        out = []
        for rec in sorted(self.free_recs.values(), key=lambda r: (r.date, r.record_id)):
            if rec.record_id in self.duplicates:
                twin = self.duplicates[rec.record_id]
                reason, related = UnmatchedReason.POSSIBLE_DUPLICATE, [twin]
                detail = f"repeats {twin} (same amount and vendor), which is matched"
            elif not self.period.contains(rec.date):
                reason, related = UnmatchedReason.OUTSIDE_PERIOD, []
                detail = f"dated outside the period {self.period.start} to {self.period.end}"
            elif near := self._near_bank(rec):
                bank, days, sim = near
                reason, related = UnmatchedReason.NEAR_MISS, [bank.id]
                detail = self._near_detail(
                    bank.id,
                    bank.amount.amount - rec.amount.amount,
                    currency=rec.amount.currency,
                    days=days,
                    sim=sim,
                    owner=owner,
                )
            else:
                reason, related = UnmatchedReason.NO_CANDIDATE, []
                detail = f"no bank transaction with a similar amount within {NEAR_MISS_DAYS} days"
            out.append(
                UnmatchedRecord(
                    source=self.source.name,
                    record_id=rec.record_id,
                    date=rec.date,
                    amount=rec.amount.amount,
                    currency=rec.amount.currency,
                    vendor=rec.vendor,
                    row=rec.row,
                    reason=reason,
                    detail=detail,
                    related_ids=related,
                )
            )
        return out

    # -- driver ----------------------------------------------------------------------

    def run(self, classify: Classifier) -> _Outcome:
        self.apply_accepted()
        self.pair_pass(allow_tolerance=False)
        self.split_pass()
        self.batch_pass()
        self.mark_duplicates()
        self.pair_pass(allow_tolerance=True)
        classified = [
            classify(
                m,
                [self.bank_by_id[b] for b in m.bank_ids],
                [self.rec_by_id[r] for r in m.record_ids],
            )
            for m in self.matches
        ]
        first_date = {m.id: min(self.bank_by_id[b].date for b in m.bank_ids) for m in classified}
        classified.sort(key=lambda m: (first_date[m.id], m.id))
        return _Outcome(
            matches=classified,
            unmatched_bank=self.unmatched_bank(),
            unmatched_records=self.unmatched_records(),
            covered=self.covered,
            out_of_coverage=self.out_of_coverage,
        )


def match_source(
    source: SourceInput,
    bank: Sequence[BankTransaction],
    *,
    period: Period,
    config: MatchConfig,
    constraints: Constraints,
    classify: Classifier = default_classifier,
) -> _Outcome:
    """Match one source against the in-scope bank transactions."""
    return _SourceMatcher(source, bank, config, constraints, period).run(classify)
