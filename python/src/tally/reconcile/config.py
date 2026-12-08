"""Matching settings and source coverage.

Every threshold the matcher uses lives here with its default, so a run's behavior is
fully described by this object (it is recorded in the audit log and the report).
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, model_validator

# Which bank transaction types a kind of source is expected to contain. A bills file
# never contains card swipes, and a receipts file never contains payroll ACH, so bank
# transactions outside a source's coverage are not "missing" from it.
ALL_TYPES = "*"
DEFAULT_COVERAGE: dict[str, tuple[str, ...]] = {
    "gl": (ALL_TYPES,),
    "generic": (ALL_TYPES,),
    "bill": ("ach_debit", "wire_out", "international_wire_out", "check_payment"),
    "receipt": ("card_debit", "card_refund"),
}


class MatchConfig(BaseModel):
    """Thresholds for candidate generation, tiers and group search."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    bank_statuses: tuple[str, ...] = Field(
        default=("settled",),
        description="Bank statuses that are reconciled. Pending items are reported apart.",
    )
    strong_max_days: int = Field(default=3, ge=0)
    strong_min_similarity: int = Field(default=85, ge=0, le=100)
    fuzzy_max_days: int = Field(default=7, ge=0)
    fuzzy_min_similarity: int = Field(default=60, ge=0, le=100)
    fallback_max_days: int = Field(
        default=3, ge=0, description="Equal amount, weak vendor evidence: date window."
    )
    amount_tolerance_bps: int = Field(
        default=500, ge=0, description="Relative amount difference allowed for fuzzy matches."
    )
    amount_tolerance_cents: int = Field(
        default=5000, ge=0, description="Absolute amount difference allowed for fuzzy matches."
    )
    tolerance_min_similarity: int = Field(default=85, ge=0, le=100)
    group_max_parts: int = Field(default=4, ge=2, le=6)
    group_max_candidates: int = Field(default=12, ge=2, le=16)
    group_max_days: int = Field(default=7, ge=0)
    group_min_similarity: int = Field(default=60, ge=0, le=100)
    duplicate_min_similarity: int = Field(default=90, ge=0, le=100)
    duplicate_max_days: int = Field(default=3, ge=0)

    @model_validator(mode="after")
    def _ordered(self) -> MatchConfig:
        if self.strong_max_days > self.fuzzy_max_days:
            raise ValueError("strong_max_days must not exceed fuzzy_max_days")
        if self.fuzzy_min_similarity > self.strong_min_similarity:
            raise ValueError("fuzzy_min_similarity must not exceed strong_min_similarity")
        return self


def coverage_for(kind: str, override: tuple[str, ...] | None = None) -> tuple[str, ...]:
    """Transaction types a source of ``kind`` covers; ``override`` wins when given."""
    if override:
        return override
    return DEFAULT_COVERAGE.get(kind, (ALL_TYPES,))


def covers(coverage: tuple[str, ...], transaction_type: str) -> bool:
    return ALL_TYPES in coverage or transaction_type in coverage
