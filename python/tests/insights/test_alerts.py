"""Alert detectors: a positive, a negative and an edge case for each."""

from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

from tally.insights.alerts import Alert, AlertConfig, Severity, alert_id, detect_alerts
from tally.models.money import Money
from tally.models.records import BankTransaction

TZ = ZoneInfo("America/New_York")
AS_OF = dt.date(2026, 6, 30)
_seq = iter(range(1, 1_000_000))


def tx(
    amount: int,
    day: dt.date,
    vendor: str = "Acme",
    *,
    hour: int = 12,
    ttype: str = "card_debit",
    status: str = "settled",
    tid: str | None = None,
    currency: str = "USD",
) -> BankTransaction:
    at = dt.datetime(day.year, day.month, day.day, hour, 0, tzinfo=TZ)
    return BankTransaction(
        id=tid or f"t{next(_seq):06d}",
        money_movement_id="mm",
        account_id="a",
        account_name="Credit",
        account_type="credit",
        transaction_type=ttype,
        status=status,
        amount=Money(amount=amount, currency=currency),
        initiated_at=at,
        posted_at=None,
        date=day,
        posted_date=None,
        counterparty=vendor,
    )


def d(month: int, day: int) -> dt.date:
    return dt.date(2026, month, day)


def weekdays(month: int, days: list[int]) -> list[dt.date]:
    return [d(month, x) for x in days]


def run(txns: list[BankTransaction], kind: str, **cfg: int) -> list[Alert]:
    return detect_alerts(txns, as_of=AS_OF, tz=TZ, config=AlertConfig(**cfg), detectors=[kind])


# -- amount_spike --------------------------------------------------------------------


def _history(vendor: str = "Acme", amount: int = -10000) -> list[BankTransaction]:
    return [tx(amount, day, vendor) for day in weekdays(5, [4, 11, 18, 25, 26])]


def test_spike_positive() -> None:
    txns = [*_history(), tx(-50000, d(6, 2))]
    (alert,) = run(txns, "amount_spike")
    assert alert.severity is Severity.HIGH  # 5.0x
    assert alert.facts["ratio_pct"] == 500
    assert "median of its 5 charges in the previous 60 days ($100.00)" in alert.explanation


def test_spike_negative_below_ratio() -> None:
    assert run([*_history(), tx(-29000, d(6, 2))], "amount_spike") == []


def test_spike_needs_minimum_dollar_excess() -> None:
    small = [tx(-1000, day) for day in weekdays(5, [4, 11, 18, 25])]
    assert run([*small, tx(-5000, d(6, 2))], "amount_spike") == []  # 5x but only $40 more


def test_spike_uses_recent_baseline_for_growing_vendors() -> None:
    old = [tx(-1000, day) for day in weekdays(1, [5, 12, 19, 26])]
    recent = [tx(-40000, day) for day in weekdays(5, [4, 11, 18, 25])]
    june = tx(-45000, d(6, 1))
    alerts = run([*old, *recent, june], "amount_spike")
    # The jump in May is flagged; by June the May level is the baseline, so June is not.
    assert all(june.id not in a.transaction_ids for a in alerts)
    assert {a.date for a in alerts} <= set(weekdays(5, [4, 11, 18, 25]))


def test_spike_falls_back_to_last_charges_for_sparse_vendors() -> None:
    sparse = [tx(-10000, day) for day in weekdays(1, [5, 12, 19, 26])]
    (alert,) = run([*sparse, tx(-40000, d(6, 1))], "amount_spike")
    assert "median of its last 4 charges" in alert.explanation
    assert alert.severity is Severity.MEDIUM


def test_spike_outside_window_is_ignored() -> None:
    assert run([*_history(), tx(-50000, d(6, 2))], "amount_spike", window_days=7) == []


# -- new_vendor ----------------------------------------------------------------------


def test_new_vendor_positive_and_severity() -> None:
    (a,) = run([tx(-600000, d(6, 10), "Brand New Co")], "new_vendor")
    assert a.severity is Severity.HIGH
    (b,) = run([tx(-150000, d(6, 10), "Another New Co")], "new_vendor")
    assert b.severity is Severity.MEDIUM


def test_new_vendor_negative() -> None:
    known = [tx(-150000, d(1, 5), "Old Co"), tx(-150000, d(6, 10), "OLD CO, INC.")]
    assert run(known, "new_vendor") == []
    assert run([tx(-5000, d(6, 10), "Tiny New Co")], "new_vendor") == []


def test_incoming_money_and_transfers_are_not_spend() -> None:
    txns = [
        tx(900000, d(6, 10), "Customer"),
        tx(-900000, d(6, 10), "Rho", ttype="credit_repayment"),
    ]
    assert detect_alerts(txns, as_of=AS_OF, tz=TZ) == []


# -- duplicate_charge ----------------------------------------------------------------


def test_duplicate_positive() -> None:
    a, b = tx(-4999, d(6, 10)), tx(-4999, d(6, 12))
    (alert,) = run([a, b], "duplicate_charge")
    assert alert.transaction_ids == sorted([a.id, b.id])
    assert alert.facts["days_apart"] == 2


def test_duplicate_negative_gap_or_amount() -> None:
    assert run([tx(-4999, d(6, 1)), tx(-4999, d(6, 10))], "duplicate_charge") == []
    assert run([tx(-4999, d(6, 10)), tx(-5000, d(6, 10))], "duplicate_charge") == []
    assert run([tx(-500, d(6, 10)), tx(-500, d(6, 10))], "duplicate_charge") == []  # tiny


# -- unusual_timing ------------------------------------------------------------------


def test_night_charge() -> None:
    (a,) = run([tx(-2000, d(6, 10), hour=3)], "unusual_timing")
    assert a.severity is Severity.LOW
    assert "03:00 local time" in a.explanation


def test_weekend_charge_for_weekday_vendor_is_medium_at_night() -> None:
    weekday_history = [tx(-2000, day) for day in weekdays(6, [1, 2, 3, 4, 5])]
    sunday = d(6, 14)
    (a,) = run([*weekday_history, tx(-2000, sunday, hour=3)], "unusual_timing")
    assert a.severity is Severity.MEDIUM
    assert "Sunday" in a.explanation


def test_timing_negative() -> None:
    assert run([tx(-2000, d(6, 14), hour=14)], "unusual_timing") == []  # weekend, no history


# -- round_number --------------------------------------------------------------------


def test_round_number_positive() -> None:
    hist = [tx(-123456, d(3, 2), "Northwind", ttype="ach_debit")]
    (a,) = run([*hist, tx(-3000000, d(6, 2), "Northwind", ttype="ach_debit")], "round_number")
    assert a.severity is Severity.MEDIUM


def test_round_number_negative_for_always_round_payees() -> None:
    rent = [tx(-2200000, day, "Landlord", ttype="ach_debit") for day in (d(4, 1), d(5, 1))]
    assert run([*rent, tx(-2200000, d(6, 1), "Landlord", ttype="ach_debit")], "round_number") == []
    assert run([tx(-450000, d(6, 1), "Small")], "round_number") == []  # below $5,000
    assert run([tx(-510050, d(6, 1), "Odd")], "round_number") == []


# -- subscription_price_change -------------------------------------------------------


def test_price_change_positive() -> None:
    subs = [tx(-2000, d(m, 3), "Notion") for m in (2, 3, 4, 5)]
    (a,) = run([*subs, tx(-2600, d(6, 3), "Notion")], "subscription_price_change")
    assert a.facts["change_bps"] == 3000
    assert a.severity is Severity.HIGH
    assert "up" in a.title


def test_price_change_negative() -> None:
    subs = [tx(-2000, d(m, 3), "Notion") for m in (2, 3, 4, 5)]
    assert run([*subs, tx(-2050, d(6, 3), "Notion")], "subscription_price_change") == []  # 2.5%
    varied = [tx(-2000 - m, d(m, 3), "Usage Co") for m in (2, 3, 4, 5)]
    assert run([*varied, tx(-4000, d(6, 3), "Usage Co")], "subscription_price_change") == []


def test_price_change_same_month_is_not_a_new_cycle() -> None:
    subs = [tx(-2000, d(m, 3), "Notion") for m in (3, 4, 5)]
    extra = tx(-3000, d(5, 20), "Notion")  # a second May charge: not a monthly price change
    assert run([*subs, extra], "subscription_price_change") == []


# -- general -------------------------------------------------------------------------


def test_sorted_by_severity_then_newest_and_ids_stable() -> None:
    txns = [tx(-150123, d(6, 10), "Medium Co"), tx(-600123, d(6, 1), "High Co")]
    alerts = detect_alerts(txns, as_of=AS_OF, tz=TZ)
    assert [a.severity for a in alerts] == [Severity.HIGH, Severity.MEDIUM]
    assert alerts[0].id == alert_id("new_vendor", alerts[0].transaction_ids)


def test_empty_input_and_default_as_of() -> None:
    assert detect_alerts([], tz=TZ) == []
    one = [tx(-600123, d(6, 10), "Solo")]
    assert [a.type for a in detect_alerts(one, tz=TZ)] == ["new_vendor"]


def test_round_first_payment_to_a_new_payee() -> None:
    (a,) = run([tx(-600000, d(6, 10), "Solo")], "round_number")
    assert "first payment to this payee" in a.explanation


def test_charges_are_compared_and_written_in_their_own_currency() -> None:
    """A vendor billed in dollars and yen: a yen charge is not a spike against the dollar
    history (10,000 yen is not 100x $1.00), and amounts are written in yen."""
    usd = [tx(-100, day) for day in weekdays(5, [4, 11, 18, 25, 26])]
    yen = [tx(-10000, day, currency="JPY") for day in weekdays(5, [5, 12, 19, 27])]
    assert run([*usd, *yen, tx(-10000, d(6, 2), currency="JPY")], "amount_spike") == []
    (spike,) = run([*usd, *yen, tx(-60000, d(6, 2), currency="JPY")], "amount_spike")
    assert "¥60,000" in spike.title
    assert "(¥10,000)" in spike.explanation
    (new,) = run([tx(-2000000, d(6, 2), "Globex", currency="KWD")], "new_vendor")
    assert "2,000.000 KWD" in new.explanation


def test_same_number_in_another_currency_is_not_a_duplicate() -> None:
    txns = [tx(-5000, d(6, 2)), tx(-5000, d(6, 3), currency="EUR")]
    assert run(txns, "duplicate_charge") == []


def test_failed_transactions_are_ignored() -> None:
    assert detect_alerts([tx(-600000, d(6, 10), "X", status="failed")], tz=TZ, as_of=AS_OF) == []
