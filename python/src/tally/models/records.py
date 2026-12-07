"""Normalized records: the bank side (from Rho) and the books side (from user files).

Sign convention everywhere: negative is money leaving the company, positive is money
arriving. Rho already uses this convention per account; adapters convert file formats
(debit/credit columns, positive bill amounts) into it.
"""

from __future__ import annotations

import datetime as dt
from enum import StrEnum
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

from tally.models.money import Money
from tally.rho.models import Transaction

UTC = ZoneInfo("UTC")


class RecordKind(StrEnum):
    GL = "gl"
    BILL = "bill"
    RECEIPT = "receipt"
    GENERIC = "generic"


class BankTransaction(BaseModel):
    """One Rho transaction, flattened for matching.

    ``date`` is the initiated date in the business timezone: a card swipe at 9 pm in New
    York on the 30th is the 30th, even though it is the 1st in UTC. ``posted_date`` is
    kept as a second candidate date because many ledgers book on the posting date.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    money_movement_id: str
    account_id: str
    account_name: str
    account_type: str
    transaction_type: str
    status: str
    amount: Money
    initiated_at: dt.datetime
    posted_at: dt.datetime | None
    date: dt.date
    posted_date: dt.date | None
    counterparty: str
    description: str | None = None
    memo: str | None = None
    note: str | None = None
    tracking_number: str | None = None
    card_id: str | None = None
    card_name: str | None = None
    user_name: str | None = None

    @classmethod
    def from_rho(cls, t: Transaction, tz: ZoneInfo) -> BankTransaction:
        initiated = t.initiated_at if t.initiated_at.tzinfo else t.initiated_at.replace(tzinfo=UTC)
        posted = t.posted_at
        if posted is not None and posted.tzinfo is None:
            posted = posted.replace(tzinfo=UTC)
        return cls(
            id=t.id,
            money_movement_id=t.money_movement_id,
            account_id=t.account_id,
            account_name=t.account_name,
            account_type=t.account_type,
            transaction_type=t.transaction_type,
            status=t.status,
            amount=t.amount,
            initiated_at=initiated,
            posted_at=posted,
            date=initiated.astimezone(tz).date(),
            posted_date=posted.astimezone(tz).date() if posted else None,
            counterparty=t.counterparty_name,
            description=t.bank_description,
            memo=t.memo,
            note=t.note,
            tracking_number=t.tracking_number,
            card_id=t.card_id,
            card_name=t.card_name,
            user_name=t.user_full_name,
        )

    @property
    def dates(self) -> tuple[dt.date, ...]:
        if self.posted_date and self.posted_date != self.date:
            return (self.date, self.posted_date)
        return (self.date,)


class SourceRecord(BaseModel):
    """One row from a user-supplied file, normalized."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source: str = Field(description="Name of the source this record came from, e.g. 'gl'")
    record_id: str = Field(description="Globally unique: '<source>:<id or row>'")
    kind: RecordKind
    date: dt.date
    amount: Money
    vendor: str
    reference: str | None = None
    memo: str | None = None
    category: str | None = None
    account: str | None = None
    row: int = Field(description="1-based line number in the source file")
    extra: dict[str, str] = Field(default_factory=dict)
