from __future__ import annotations

from datetime import date
from typing import Any
from zoneinfo import ZoneInfo

from tally.models.records import BankTransaction
from tally.rho.models import Transaction

NY = ZoneInfo("America/New_York")


def rho_txn(**over: Any) -> Transaction:
    base: dict[str, Any] = {
        "id": "t1",
        "money_movement_id": "m1",
        "account_id": "a1",
        "account_type": "credit",
        "initiated_at": "2026-12-01T02:30:00Z",
        "posted_at": "2026-12-01T15:00:00Z",
        "transaction_type": "card_debit",
        "status": "settled",
        "amount": {"amount": -1999, "currency": "USD"},
        "account_name": "Card",
        "counterparty_name": "Lyft",
        "attachments": [],
        "lines": None,
        "bank_description": "LYFT *RIDE",
    }
    base.update(over)
    return Transaction.model_validate(base)


def test_local_date_crosses_utc_midnight() -> None:
    b = BankTransaction.from_rho(rho_txn(), NY)
    assert b.date == date(2026, 11, 30)  # 9:30 pm in New York
    assert b.posted_date == date(2026, 12, 1)
    assert b.dates == (date(2026, 11, 30), date(2026, 12, 1))
    assert b.description == "LYFT *RIDE"
    assert b.amount.amount == -1999


def test_pending_has_no_posted_date_and_naive_times_are_utc() -> None:
    b = BankTransaction.from_rho(rho_txn(initiated_at="2026-11-30T12:00:00", posted_at=None), NY)
    assert b.posted_date is None
    assert b.dates == (date(2026, 11, 30),)
    b2 = BankTransaction.from_rho(
        rho_txn(initiated_at="2026-11-30T12:00:00", posted_at="2026-11-30T13:00:00"), NY
    )
    assert b2.dates == (date(2026, 11, 30),)
    assert b2.posted_at is not None
    assert b2.posted_at.tzinfo is not None
