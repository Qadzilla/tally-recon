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
    data_source: str = Field(description="sample, bank_export, rho or none")
    profile: str = Field(description="business or personal")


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


# -- settings ---------------------------------------------------------------------------


class AccountOut(_Model):
    id: str
    name: str
    type: str
    balance_cents: int
    balance_known: bool = Field(description="False for a card account imported from a CSV")
    balance_as_of: str | None
    transactions: int
    first_date: str | None
    last_date: str | None


class DataSourceOut(_Model):
    kind: Literal["sample", "bank_export", "rho"]
    label: str
    workspace: str | None = Field(description="The workspace folder; hidden when read-only")
    updated_at: str
    accounts: list[AccountOut]


class VendorOut(_Model):
    bank_name: str = Field(description="The name as the bank gives it")
    nickname: str | None
    category: str
    category_source: str = Field(description="type, rule, cache, llm or none")
    rule: str | None = Field(description="The keyword that matched, for a rule")
    count: int
    spent_cents: int = Field(description="Outflows, positive")
    received_cents: int = Field(description="Inflows, positive")
    last_date: str


class RuleOut(_Model):
    keyword: str
    category: str


class SettingsOut(_Model):
    profile: str
    currency: str
    categories: list[str] = Field(description="Your own spending categories")
    spend_categories: list[str] = Field(description="Every spending category, in order")
    built_in: list[str] = Field(description="The profile's own spending categories")
    rules: list[RuleOut] = Field(description="Your vendor rules, checked first")
    vendors: list[VendorOut] = Field(description="Largest spend first")
    uncategorized: int = Field(description="Vendors with no category")
    nicknames: int
    pinned: list[str] = Field(description="Ask questions answered on Today, in order")
    data: DataSourceOut
    read_only: bool


class ProfileRequest(_Model):
    profile: Literal["business", "personal"]


class CategoryRequest(_Model):
    name: str = Field(min_length=1, max_length=48)
    action: Literal["add", "remove"]


class NicknameRequest(_Model):
    bank_name: str = Field(min_length=1, max_length=200)
    nickname: str | None = Field(default=None, max_length=48, description="Null removes it")


class PinRequest(_Model):
    question: str = Field(min_length=1, max_length=300)
    action: Literal["pin", "unpin"]


class RuleRequest(_Model):
    keyword: str = Field(min_length=1, max_length=80)
    category: str | None = Field(default=None, description="Null removes the keyword")


class ImportRequest(_Model):
    account_name: str = Field(min_length=1, max_length=60)
    account_type: Literal["checking", "savings", "credit_card"] | None = None
    filename: str = Field(default="", max_length=200)
    text: str = Field(max_length=5_000_000)


class ImportOut(_Model):
    layout: str
    account_name: str
    account_type: str
    rows: int
    added: int
    unchanged: int
    first_date: str | None
    last_date: str | None
    skipped: list[str]
