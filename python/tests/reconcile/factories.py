"""Small builders for bank transactions and records used across reconcile tests."""

from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

from tally.models.money import Money
from tally.models.records import BankTransaction, RecordKind, SourceRecord
from tally.reconcile.model import Period

TZ = ZoneInfo("America/New_York")
PERIOD = Period(start=dt.date(2026, 1, 1), end=dt.date(2026, 1, 31))


def bank(
    bid: str,
    amount: int,
    day: int | dt.date,
    vendor: str = "Acme Supplies",
    *,
    ttype: str = "card_debit",
    status: str = "settled",
    posted: int | dt.date | None = None,
    description: str | None = None,
    memo: str | None = None,
    currency: str = "USD",
) -> BankTransaction:
    d = day if isinstance(day, dt.date) else dt.date(2026, 1, day)
    p = posted if isinstance(posted, dt.date) or posted is None else dt.date(2026, 1, posted)
    at = dt.datetime(d.year, d.month, d.day, 12, 0, tzinfo=TZ)
    pat = dt.datetime(p.year, p.month, p.day, 12, 0, tzinfo=TZ) if p else None
    return BankTransaction(
        id=bid,
        money_movement_id=f"mm-{bid}",
        account_id="acct-1",
        account_name="Operating Checking",
        account_type="checking",
        transaction_type=ttype,
        status=status,
        amount=Money.of(amount, currency),
        initiated_at=at,
        posted_at=pat,
        date=d,
        posted_date=p,
        counterparty=vendor,
        description=description,
        memo=memo,
    )


def rec(
    rid: str,
    amount: int,
    day: int | dt.date,
    vendor: str = "Acme Supplies",
    *,
    source: str = "gl",
    reference: str | None = None,
    memo: str | None = None,
    currency: str = "USD",
    row: int = 2,
) -> SourceRecord:
    d = day if isinstance(day, dt.date) else dt.date(2026, 1, day)
    return SourceRecord(
        source=source,
        record_id=f"{source}:{rid}",
        kind=RecordKind.GL,
        date=d,
        amount=Money.of(amount, currency),
        vendor=vendor,
        reference=reference,
        memo=memo,
        row=row,
    )
