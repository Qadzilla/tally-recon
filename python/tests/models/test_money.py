from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from tally.models.money import (
    CurrencyMismatchError,
    Money,
    MoneyParseError,
    format_minor_units,
    parse_minor_units,
    sum_money,
    totals_by_currency,
    validate_currency,
)


@pytest.mark.parametrize(
    ("text", "currency", "expected"),
    [
        ("1,234.56", "USD", 123456),
        ("$1,234.56", "USD", 123456),
        ("-$5", "USD", -500),
        ("$-5.10", "USD", -510),
        ("(12.00)", "USD", -1200),
        ("($12.00)", "USD", -1200),
        ("12.00-", "USD", -1200),
        ("+7.5", "USD", 750),
        ("0", "USD", 0),
        (".99", "USD", 99),
        ("USD 10.00", "USD", 1000),
        ("10.00 usd", "USD", 1000),
        ("1,000,000", "USD", 100000000),
        ("1500", "JPY", 1500),
        ("¥1,500", "JPY", 1500),
        ("1.234", "KWD", 1234),
        ("€3.40", "EUR", 340),
        ("\u00a012.00 ", "USD", 1200),
    ],
)
def test_parse_valid(text: str, currency: str, expected: int) -> None:
    assert parse_minor_units(text, currency) == expected
    assert Money.parse(text, currency).amount == expected


@pytest.mark.parametrize(
    "text",
    [
        "",
        "  ",
        "abc",
        "1.005",
        "1,5",
        "1.234,56",
        "12,34",
        "1..2",
        "--5",
        "(-5)",
        "-5-",
        "1e3",
        "NaN",
        "Infinity",
        "12.3.4",
    ],
)
def test_parse_rejects_ambiguous_or_inexact(text: str) -> None:
    with pytest.raises(MoneyParseError):
        parse_minor_units(text, "USD")


def test_parse_rejects_fraction_for_zero_decimal_currency() -> None:
    with pytest.raises(MoneyParseError, match="JPY"):
        parse_minor_units("12.5", "JPY")


def test_money_rejects_float_and_bool() -> None:
    with pytest.raises(ValidationError):
        Money(amount=12.5, currency="USD")  # type: ignore[arg-type]  # deliberate wrong type
    with pytest.raises(ValidationError):
        Money.model_validate({"amount": 1.0, "currency": "USD"})
    with pytest.raises(TypeError):
        Money.of(12.5)  # type: ignore[arg-type]  # deliberate wrong type
    with pytest.raises(TypeError):
        Money.of(True)
    with pytest.raises(TypeError):
        Money.parse(12.5, "USD")  # type: ignore[arg-type]  # deliberate wrong type


def test_currency_validation() -> None:
    assert validate_currency(" usd ") == "USD"
    for bad in ["US", "USDX", "XXX", "1AB"]:
        with pytest.raises(ValueError, match="currency"):
            validate_currency(bad)
    with pytest.raises(ValidationError):
        Money(amount=1, currency="ZZZ")


def test_arithmetic_and_currency_mismatch() -> None:
    a, b = Money.of(150), Money.of(-50)
    assert (a + b).amount == 100
    assert (a - b).amount == 200
    assert (-a).amount == -150
    assert abs(b).amount == 50
    assert b < a
    assert b <= a
    assert a.sign == 1
    assert b.sign == -1
    assert Money.zero().sign == 0
    assert Money.zero().is_zero
    eur = Money.of(1, "EUR")
    with pytest.raises(CurrencyMismatchError):
        _ = a + eur
    with pytest.raises(CurrencyMismatchError):
        _ = a < eur
    with pytest.raises(TypeError):
        _ = a + 5  # type: ignore[operator]  # deliberate wrong type


def test_format() -> None:
    assert Money.of(123456).format() == "$1,234.56"
    assert Money.of(-5).format() == "-$0.05"
    assert str(Money.of(0)) == "$0.00"
    assert Money.of(1500, "JPY").format() == "¥1,500"
    assert Money.of(1234, "KWD").format() == "1.234 KWD"
    assert Money.of(-123456).to_decimal_string() == "-1234.56"
    with pytest.raises(TypeError):
        format_minor_units(1.5, "USD")  # type: ignore[arg-type]  # deliberate wrong type


def test_sums() -> None:
    items = [Money.of(100), Money.of(-30), Money.of(5)]
    assert sum_money(items, "USD").amount == 75
    with pytest.raises(CurrencyMismatchError):
        sum_money([Money.of(1, "EUR")], "USD")
    assert totals_by_currency([Money.of(1, "EUR"), Money.of(2), Money.of(3, "EUR")]) == {
        "EUR": 4,
        "USD": 2,
    }


@given(
    st.integers(min_value=-(10**15), max_value=10**15),
    st.sampled_from(["USD", "JPY", "KWD", "EUR"]),
)
def test_format_parse_round_trip(amount: int, currency: str) -> None:
    m = Money.of(amount, currency)
    assert Money.parse(m.format(), currency) == m
    assert Money.parse(m.to_decimal_string(), currency) == m


@given(st.lists(st.integers(min_value=-(10**12), max_value=10**12), max_size=50))
def test_sum_is_exact(values: list[int]) -> None:
    assert sum_money((Money.of(v) for v in values), "USD").amount == sum(values)
