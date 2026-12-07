"""Response models for the Rho API resources Tally reads.

Written by hand to match ``fixtures/rho/openapi.yaml``; ``tests/rho/test_spec_drift.py``
checks every modelled schema against the spec so drift fails the build.

Design notes:

- ``extra="allow"``: Rho's GA resources change additively, so an unknown field must not
  break ingestion. Unknown fields are kept and ignored.
- Enum-valued fields are typed ``str``, not ``Enum``. A new transaction type added by Rho
  (allowed under its additive policy) must not crash a fetch. The known values live in
  the ``*_VALUES`` tuples below and the drift test compares them with the spec.
- Money fields use :class:`tally.models.money.Money` with ``StrictInt`` amounts, so a
  float amount fails validation.
"""

from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, ConfigDict

from tally.models.money import Money

ACCOUNT_TYPE_VALUES = ("checking", "credit", "investment", "savings", "rewards")
TRANSACTION_STATUS_VALUES = ("pending", "settled", "failed", "awaiting_approval")
TRANSACTION_TYPE_VALUES = (
    "card_credit", "card_debit", "card_refund", "credit_repayment", "credit_repayment_refund",
    "credit_cashback", "ach_credit", "ach_debit", "ach_return", "wire_in", "wire_out",
    "wire_fee", "international_wire_in", "international_wire_out", "check_deposit",
    "check_payment", "internal_transfer", "savings_deposit", "savings_withdrawal",
    "savings_interest", "treasury_deposit", "treasury_withdrawal", "treasury_fee",
    "treasury_interest", "treasury_maturity", "treasury_sale",
    "treasury_market_value_adjustment", "rewards_accrual", "rewards_cashback_redemption",
    "adjustment_credit", "adjustment_debit", "international_wire_fee",
    "international_wire_fee_refund", "ai_credit_purchase", "ai_credit_discount",
    "ai_credit_refund", "expense_repayment",
)  # fmt: skip
STATEMENT_TYPE_VALUES = ("account", "credit", "treasury")
STATEMENT_ACCOUNT_TYPE_VALUES = ("checking", "savings", "credit", "treasury")
BILL_STATUS_VALUES = (
    "draft", "missing_payment_details", "awaiting_approval", "ready_for_payment", "scheduled",
    "pending_payment", "paid", "failed_payment", "archived", "other",
)  # fmt: skip
EXPENSE_APPROVAL_STATUS_VALUES = (
    "not_ready", "automatically_approved", "needs_approval", "approved", "rejected", "archived",
)  # fmt: skip
COUNTERPARTY_STATUS_VALUES = ("incomplete", "invited", "active", "archived")


class RhoModel(BaseModel):
    model_config = ConfigDict(extra="allow", frozen=True)


class ProblemDetails(RhoModel):
    type: str
    title: str
    status: int
    detail: str | None = None


class Page(RhoModel):
    next_page_token: str | None


class Business(RhoModel):
    id: str
    legal_name: str
    dba: str | None = None
    tin: str | None = None


class Account(RhoModel):
    id: str
    account_type: str
    balance: Money
    account_number_last_4: str | None = None
    routing_number_last_4: str | None = None
    account_name: str | None = None


class FieldValue(RhoModel):
    field_id: str
    field_name: str
    value: str
    value_id: str | None


class TransactionAttachment(RhoModel):
    file_id: str
    file_name: str


class TransactionLine(RhoModel):
    id: str
    amount: Money
    fields: list[FieldValue]


class Transaction(RhoModel):
    id: str
    money_movement_id: str
    account_id: str
    account_type: str
    initiated_at: datetime
    posted_at: datetime | None = None
    transaction_type: str
    status: str
    amount: Money
    account_name: str
    counterparty_name: str
    counterparty_logo_url: str | None = None
    reason_for_failure: str | None = None
    note: str | None = None
    memo: str | None = None
    user_id: str | None = None
    user_full_name: str | None = None
    card_id: str | None = None
    card_name: str | None = None
    tracking_number: str | None = None
    attachments: list[TransactionAttachment]
    fields: list[FieldValue] | None = None
    lines: list[TransactionLine] | None
    # Not in the spec; returned by the sandbox. See docs/rho-api-notes.md.
    bank_description: str | None = None


class StatementAccount(RhoModel):
    account_id: str | None = None
    account_type: str
    opening_balance: Money
    closing_balance: Money
    total_credits: Money
    total_debits: Money
    total_fees: Money
    repayment_date: date | None = None
    spending: Money | None = None
    repayments: Money | None = None
    cashback: Money | None = None


class Statement(RhoModel):
    id: str
    period_start: date
    period_end: date
    available_at: datetime
    pdf_url: str | None = None
    accounts: list[StatementAccount]
    statement_type: str | None = None


class BillCounterparty(RhoModel):
    id: str


class BillTransaction(RhoModel):
    id: str


class BillLine(RhoModel):
    id: str
    index: int | None = None
    amount: Money | None = None
    description: str | None = None
    created_by_user_id: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class Bill(RhoModel):
    id: str
    status: str
    amount: Money | None = None
    counterparty: BillCounterparty | None = None
    invoice_number: str | None = None
    invoice_date: date | None = None
    due_date: date | None = None
    lines: list[BillLine]
    file_id: str | None = None
    transaction: BillTransaction | None = None
    payment_date: date | None = None
    memo: str | None = None
    created_at: datetime
    updated_at: datetime


class ExpenseCardTransactionDetails(RhoModel):
    card_id: str
    money_movement_id: str
    transaction_type: str | None = None


class ExpenseCardTransactionSourceDetails(RhoModel):
    card_transaction: ExpenseCardTransactionDetails


class Expense(RhoModel):
    id: str
    amount: Money
    transaction_date: datetime
    created_at: datetime
    updated_at: datetime | None = None
    status_updated_at: datetime | None = None
    settlement_date: datetime | None = None
    user_id: str
    approval_status: str
    merchant_name: str | None = None
    merchant_category: str | None = None
    note: str | None = None
    client: str | None = None
    source_details: ExpenseCardTransactionSourceDetails
    # Nested policy/tag/attachment objects are kept as raw dicts: Tally does not read them.
    policy: dict[str, object]
    tags: list[dict[str, object]]
    fields: list[FieldValue]
    attachments: list[dict[str, object]]
    attendee_user_ids: list[str] | None = None


class Counterparty(RhoModel):
    id: str
    legal_name: str
    nickname: str | None = None
    email: str | None = None
    phone_number: str | None = None
    registration_country_code: str | None = None
    memo: str | None = None
    status: str
    is_business: bool
    w9_status: str | None = None
    w9_requested: bool
    address: dict[str, object] | None = None
    payment_methods: list[dict[str, object]]
    requested_payment_method_type: str | None = None
    invitation: dict[str, object] | None = None
    created_at: datetime
    updated_at: datetime


# Maps spec schema names to the model classes above, for the drift test.
SPEC_MODELS: dict[str, type[RhoModel]] = {
    "ProblemDetails": ProblemDetails,
    "Page": Page,
    "Business": Business,
    "Account": Account,
    "FieldValue": FieldValue,
    "TransactionAttachment": TransactionAttachment,
    "TransactionLine": TransactionLine,
    "Transaction": Transaction,
    "StatementAccount": StatementAccount,
    "Statement": Statement,
    "BillCounterparty": BillCounterparty,
    "BillTransaction": BillTransaction,
    "BillLine": BillLine,
    "Bill": Bill,
    "ExpenseCardTransactionDetails": ExpenseCardTransactionDetails,
    "ExpenseCardTransactionSourceDetails": ExpenseCardTransactionSourceDetails,
    "Expense": Expense,
    "Counterparty": Counterparty,
}

# Fields present on a model that the spec does not define, with the reason.
UNDOCUMENTED_FIELDS: dict[str, dict[str, str]] = {
    "Transaction": {"bank_description": "returned by the sandbox; not in the spec"},
}

# Enum schemas whose values Tally keeps as tuples, for the drift test.
SPEC_ENUMS: dict[str, tuple[str, ...]] = {
    "AccountType": ACCOUNT_TYPE_VALUES,
    "TransactionStatus": TRANSACTION_STATUS_VALUES,
    "TransactionType": TRANSACTION_TYPE_VALUES,
    "StatementType": STATEMENT_TYPE_VALUES,
    "StatementAccountType": STATEMENT_ACCOUNT_TYPE_VALUES,
    "BillStatus": BILL_STATUS_VALUES,
    "ExpenseApprovalStatus": EXPENSE_APPROVAL_STATUS_VALUES,
    "CounterpartyStatus": COUNTERPARTY_STATUS_VALUES,
}
