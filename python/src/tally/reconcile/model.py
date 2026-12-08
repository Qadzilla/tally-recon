"""Reconciliation result types. These serialize to the versioned JSON report."""

from __future__ import annotations

import datetime as dt
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

REPORT_SCHEMA_VERSION = "1.0"


class Tier(StrEnum):
    """How a match was found, strongest first."""

    EXACT = "exact"
    STRONG = "strong"
    FUZZY = "fuzzy"
    GROUP = "group"
    MANUAL = "manual"


TIER_RANK = {Tier.EXACT: 0, Tier.STRONG: 1, Tier.FUZZY: 2, Tier.GROUP: 3, Tier.MANUAL: 4}


class Shape(StrEnum):
    ONE_TO_ONE = "one_to_one"
    SPLIT = "one_bank_many_records"
    BATCH = "many_bank_one_record"


class MatchStatus(StrEnum):
    AUTO = "auto_accepted"
    REVIEW = "needs_review"
    ACCEPTED = "accepted"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Period(_Frozen):
    start: dt.date
    end: dt.date

    def contains(self, day: dt.date) -> bool:
        return self.start <= day <= self.end


class Match(_Frozen):
    id: str = Field(description="Content hash of source, bank ids and record ids")
    source: str
    shape: Shape
    tier: Tier
    confidence_bps: int = Field(ge=0, le=10000, description="0-10000 (10000 = certain)")
    bank_ids: list[str]
    record_ids: list[str]
    currency: str
    bank_amount: int = Field(description="Sum of bank amounts, minor units")
    record_amount: int = Field(description="Sum of record amounts, minor units")
    amount_difference: int = Field(description="bank_amount - record_amount")
    date_difference_days: int = Field(ge=0, description="Largest gap between paired dates")
    vendor_similarity: int = Field(ge=0, le=100, description="Lowest pairwise similarity")
    reference_match: bool
    explanation: list[str]
    status: MatchStatus = MatchStatus.AUTO
    review_reasons: list[str] = Field(default_factory=list)
    resolved: dict[str, str] = Field(
        default_factory=dict, description="Field values after trust rules: field -> value"
    )


class UnmatchedReason(StrEnum):
    NO_CANDIDATE = "no_candidate"
    NEAR_MISS = "near_miss"
    POSSIBLE_DUPLICATE = "possible_duplicate"
    OUTSIDE_PERIOD = "outside_period"


class UnmatchedBank(_Frozen):
    source: str
    bank_id: str
    date: dt.date
    amount: int
    currency: str
    counterparty: str
    transaction_type: str
    reason: UnmatchedReason
    detail: str
    related_ids: list[str] = Field(default_factory=list)


class UnmatchedRecord(_Frozen):
    source: str
    record_id: str
    date: dt.date
    amount: int
    currency: str
    vendor: str
    row: int
    reason: UnmatchedReason
    detail: str
    related_ids: list[str] = Field(default_factory=list)


class CurrencyTotals(_Frozen):
    """Totals for one source and currency. ``balanced`` checks the identity

    bank_covered = records_total - records_unmatched + matched_difference + bank_unmatched

    where matched_difference = bank_matched - records_matched. Each term is summed
    independently from the underlying items, so a bookkeeping bug breaks the identity.
    """

    currency: str
    bank_covered: int
    bank_matched: int
    bank_unmatched: int
    records_total: int
    records_matched: int
    records_unmatched: int
    matched_difference: int
    balanced: bool


class SourceCounts(_Frozen):
    bank_covered: int
    bank_matched: int
    bank_unmatched: int
    bank_out_of_coverage: int
    records: int
    records_matched: int
    records_unmatched: int
    matches: int
    by_tier: dict[str, int]
    by_shape: dict[str, int]
    by_status: dict[str, int]


class SourceResult(_Frozen):
    name: str
    kind: str
    fingerprint: str
    coverage: list[str]
    counts: SourceCounts
    totals: list[CurrencyTotals]
    matches: list[Match]
    unmatched_bank: list[UnmatchedBank]
    unmatched_records: list[UnmatchedRecord]


class BankCoverage(_Frozen):
    bank_id: str
    sources: dict[str, str | None] = Field(description="source -> match id, or null")
    status: str = Field(description="reconciled, partial or unreconciled")


class BankSummary(_Frozen):
    in_period: int
    reconciled_statuses: list[str]
    excluded_by_status: dict[str, int]
    reconciled: int
    partial: int
    unreconciled: int
    not_covered: int


class ReconReport(_Frozen):
    schema_version: str = REPORT_SCHEMA_VERSION
    period: Period
    timezone: str
    config: dict[str, object]
    bank: BankSummary
    sources: list[SourceResult]
    bank_coverage: list[BankCoverage]
    balanced: bool
    digest: str = Field(default="", description="SHA-256 of this report with digest empty")
