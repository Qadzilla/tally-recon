"""Response and request models. These define the OpenAPI schema the dashboard's
TypeScript types are generated from, so changing them is an API change."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from tally.insights.metrics import BriefFacts
from tally.reconcile.decisions import Decision
from tally.reconcile.model import BankSummary, CurrencyTotals, Period

API_SCHEMA_VERSION = "1.0"


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Envelope[T](_Model):
    schema_version: str = API_SCHEMA_VERSION
    data: T
    next_cursor: str | None = None


class Page[T](_Model):
    schema_version: str = API_SCHEMA_VERSION
    data: list[T]
    next_cursor: str | None = Field(
        description="Pass as `cursor` for the next page; null at the end"
    )
    total: int = Field(description="Items across all pages for these filters")


class ErrorBody(_Model):
    code: str
    message: str


class ErrorEnvelope(_Model):
    schema_version: str = API_SCHEMA_VERSION
    error: ErrorBody


class Health(_Model):
    status: Literal["ok"] = "ok"
    version: str
    workspace: bool
    report: bool
    read_only: bool
    ai_provider: str


class SourceSummary(_Model):
    name: str
    kind: str
    matches: int
    needs_review: int
    bank_covered: int
    bank_matched: int
    unmatched_bank: int
    records: int
    records_matched: int
    unmatched_records: int
    by_tier: dict[str, int]
    by_status: dict[str, int]
    totals: list[CurrencyTotals]


class ReconSummary(_Model):
    period: Period
    timezone: str
    balanced: bool
    report_digest: str
    bank: BankSummary
    sources: list[SourceSummary]
    decisions: dict[str, int] = Field(description="Effective decisions by verdict")


class TransactionOut(_Model):
    id: str
    date: str
    counterparty: str
    amount_cents: int
    type: str
    status: str
    category: str


class BriefOut(_Model):
    facts: BriefFacts
    summary: str
    summary_meta: dict[str, Any]
    markdown: str


class AskRequest(_Model):
    question: str = Field(min_length=1, max_length=500)


class ToolCallOut(_Model):
    name: str
    input: dict[str, Any]


class AnswerOut(_Model):
    question: str
    answer: str
    refused: bool
    citations: list[str]
    source: Literal["llm", "llm_retry", "offline"]
    provider: str
    model: str | None
    prompt: str
    tool_calls: list[ToolCallOut]
    fallback_reason: str | None


class DecisionRequest(_Model):
    note: str = Field(default="", max_length=1000)


class BudgetRequest(_Model):
    category: str = Field(description="A spending category")
    monthly_cents: int | None = Field(
        default=None, ge=1, description="The monthly limit; null removes the budget"
    )


class VerifyOut(_Model):
    ok: bool
    checks: list[str]


class DecisionResult(_Model):
    decision: Decision
    summary: ReconSummary
