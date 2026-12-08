"""Pair scoring: tier and confidence for one bank transaction and one record.

Confidence is integer basis points (0-10000). The formulas are deliberately simple and
monotonic: more days apart, lower similarity or a larger amount gap never raises it.

    exact   equal amount, same date, reference found or similarity >= 90     10000
    strong  equal amount, <= 3 days, reference or similarity >= 85
            9700 - 200 per day - 10 per similarity point below 100              8900-9700
    fuzzy   equal amount, <= 7 days, similarity >= 60
            8500 - 150 per day - 20 per similarity point below 100              6650-8500
    fuzzy   equal amount, <= 3 days, weak vendor evidence
            6000 - 300 per day                                                  5100-6000
    fuzzy   amount within tolerance, <= 7 days, reference or similarity >= 85
            8000 - 150 per day - half the gap in bps (max 1500)
            - 10 per similarity point below 100                                 5300-8000
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from tally.models.records import BankTransaction, SourceRecord
from tally.reconcile.config import MatchConfig
from tally.reconcile.model import TIER_RANK, Tier
from tally.reconcile.vendors import best_similarity, reference_matches, vendor_similarity

EXACT_MIN_SIMILARITY = 90
CERTAIN = 10000


@dataclass(frozen=True)
class Evidence:
    days: int
    diff: int  # bank - record, minor units
    sim: int
    ref: bool


@dataclass(frozen=True)
class Pair:
    bank: BankTransaction
    rec: SourceRecord
    tier: Tier
    conf: int
    ev: Evidence

    def sort_key(self) -> tuple[int, int, int, int, str, str]:
        """Documented tie-break: confidence, tier, days, amount gap, bank id, record id."""
        return (
            -self.conf,
            TIER_RANK[self.tier],
            self.ev.days,
            abs(self.ev.diff),
            self.bank.id,
            self.rec.record_id,
        )


def date_gap(bank: BankTransaction, day: dt.date) -> int:
    """Days between ``day`` and the nearer of the bank's initiated and posted dates."""
    return min(abs((day - d).days) for d in bank.dates)


def vendor_evidence(bank: BankTransaction, rec: SourceRecord) -> tuple[int, bool]:
    """Vendor similarity (0-100) and whether the record's reference is in bank text."""
    sim = best_similarity(rec.vendor, (bank.counterparty, bank.description))
    if rec.memo and bank.description:
        # Ledgers fed by a bank feed keep the bank's descriptor in the memo.
        sim = max(sim, vendor_similarity(rec.memo, bank.description))
    ref = reference_matches(rec.reference, (bank.description, bank.memo, bank.note,
                                            bank.tracking_number))  # fmt: skip
    return sim, ref


def amount_tolerance(amount: int, cfg: MatchConfig) -> int:
    return max(cfg.amount_tolerance_cents, abs(amount) * cfg.amount_tolerance_bps // 10000)


def gap_bps(diff: int, amount: int) -> int:
    return abs(diff) * 10000 // max(1, abs(amount))


def compatible(bank: BankTransaction, rec: SourceRecord) -> bool:
    """Same currency and the same direction of money."""
    return bank.amount.currency == rec.amount.currency and bank.amount.sign == rec.amount.sign


def _equal_amount(ev: Evidence, cfg: MatchConfig) -> tuple[Tier, int] | None:
    identity = ev.ref or ev.sim >= EXACT_MIN_SIMILARITY
    if ev.days == 0 and identity:
        return Tier.EXACT, CERTAIN
    if ev.days <= cfg.strong_max_days and (ev.ref or ev.sim >= cfg.strong_min_similarity):
        penalty = 0 if ev.ref else 10 * (100 - ev.sim)
        return Tier.STRONG, 9700 - 200 * ev.days - penalty
    if ev.days <= cfg.fuzzy_max_days and ev.sim >= cfg.fuzzy_min_similarity:
        return Tier.FUZZY, 8500 - 150 * ev.days - 20 * (100 - ev.sim)
    if ev.days <= cfg.fallback_max_days:
        return Tier.FUZZY, 6000 - 300 * ev.days
    return None


def _within_tolerance(ev: Evidence, bank_amount: int, cfg: MatchConfig) -> tuple[Tier, int] | None:
    if abs(ev.diff) > amount_tolerance(bank_amount, cfg) or ev.days > cfg.fuzzy_max_days:
        return None
    if not (ev.ref or ev.sim >= cfg.tolerance_min_similarity):
        return None
    penalty = 150 * ev.days + min(1500, gap_bps(ev.diff, bank_amount) // 2)
    penalty += 0 if ev.ref else 10 * (100 - ev.sim)
    return Tier.FUZZY, 8000 - penalty


def evidence(bank: BankTransaction, rec: SourceRecord) -> Evidence:
    sim, ref = vendor_evidence(bank, rec)
    return Evidence(
        days=date_gap(bank, rec.date),
        diff=bank.amount.amount - rec.amount.amount,
        sim=sim,
        ref=ref,
    )


def score_pair(
    bank: BankTransaction, rec: SourceRecord, cfg: MatchConfig, *, allow_tolerance: bool
) -> Pair | None:
    """Score one pair, or ``None`` if it is not a candidate under ``cfg``."""
    if not compatible(bank, rec):
        return None
    if date_gap(bank, rec.date) > cfg.fuzzy_max_days:
        return None
    ev = evidence(bank, rec)
    if ev.diff == 0:
        result = _equal_amount(ev, cfg)
    elif allow_tolerance:
        result = _within_tolerance(ev, bank.amount.amount, cfg)
    else:
        result = None
    if result is None:
        return None
    tier, conf = result
    return Pair(bank, rec, tier, max(0, min(CERTAIN, conf)), ev)
