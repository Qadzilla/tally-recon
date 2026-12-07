"""Integer money.

Every amount in Tally is an integer number of minor units (cents for USD) plus an ISO 4217
currency code. Floats are rejected at construction and at parse time. Arithmetic between
different currencies raises instead of converting.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator

# ISO 4217 minor units for the currencies Tally accepts. Unknown codes are rejected rather
# than guessed, because guessing the exponent silently scales amounts by 10x or 100x.
MINOR_UNITS: dict[str, int] = {
    "AED": 2, "ARS": 2, "AUD": 2, "BHD": 3, "BRL": 2, "CAD": 2, "CHF": 2, "CLP": 0,
    "CNY": 2, "COP": 2, "CZK": 2, "DKK": 2, "EGP": 2, "EUR": 2, "GBP": 2, "HKD": 2,
    "HUF": 2, "IDR": 2, "ILS": 2, "INR": 2, "ISK": 0, "JOD": 3, "JPY": 0, "KES": 2,
    "KRW": 0, "KWD": 3, "MXN": 2, "MYR": 2, "NGN": 2, "NOK": 2, "NZD": 2, "OMR": 3,
    "PEN": 2, "PHP": 2, "PKR": 2, "PLN": 2, "QAR": 2, "RON": 2, "SAR": 2, "SEK": 2,
    "SGD": 2, "THB": 2, "TND": 3, "TRY": 2, "TWD": 2, "UAH": 2, "USD": 2, "VND": 0,
    "ZAR": 2,
}  # fmt: skip

CURRENCY_SYMBOLS: dict[str, str] = {"USD": "$", "EUR": "€", "GBP": "£", "JPY": "¥"}

_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
# Characters stripped from amount text before decimal parsing.
_SYMBOL_RE = re.compile(r"[$€£¥\s]")  # \s also matches no-break spaces


class CurrencyMismatchError(ValueError):
    """Raised when arithmetic or comparison mixes two currencies."""


class MoneyParseError(ValueError):
    """Raised when text cannot be parsed as an exact amount in a currency."""


def minor_units(currency: str) -> int:
    """Return the ISO 4217 exponent for ``currency`` or raise ``ValueError``."""
    try:
        return MINOR_UNITS[currency]
    except KeyError:
        raise ValueError(
            f"unsupported currency {currency!r}; supported: {', '.join(sorted(MINOR_UNITS))}"
        ) from None


def validate_currency(value: str) -> str:
    """Normalize and validate a currency code (case-insensitive input, upper-case output)."""
    code = value.strip().upper()
    if not _CURRENCY_RE.match(code):
        raise ValueError(f"currency must be a 3-letter ISO 4217 code, got {value!r}")
    minor_units(code)
    return code


class Money(BaseModel):
    """An exact amount: integer minor units plus an ISO 4217 code."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    amount: Annotated[StrictInt, Field(description="Integer minor units, e.g. cents for USD")]
    currency: Annotated[str, Field(description="ISO 4217 code")]

    @field_validator("currency")
    @classmethod
    def _check_currency(cls, value: str) -> str:
        return validate_currency(value)

    # Construction helpers -------------------------------------------------------------

    @classmethod
    def of(cls, amount: int, currency: str = "USD") -> Money:
        """Build from integer minor units. Rejects ``bool`` and ``float``."""
        if isinstance(amount, bool) or not isinstance(amount, int):
            raise TypeError(f"Money amount must be int minor units, got {type(amount).__name__}")
        return cls(amount=amount, currency=currency)

    @classmethod
    def zero(cls, currency: str = "USD") -> Money:
        return cls(amount=0, currency=currency)

    @classmethod
    def parse(cls, text: str, currency: str) -> Money:
        """Parse human or export text such as ``"1,234.56"``, ``"(12.00)"``, ``"-$5"``.

        The text must not carry more decimal places than the currency allows: ``"1.005"``
        is an error for USD, not a rounding.
        """
        if not isinstance(text, str):
            raise TypeError(f"Money.parse expects str, got {type(text).__name__}")
        code = validate_currency(currency)
        return cls(amount=parse_minor_units(text, code), currency=code)

    # Arithmetic -----------------------------------------------------------------------

    def _check_same(self, other: Money) -> None:
        if not isinstance(other, Money):
            raise TypeError(f"expected Money, got {type(other).__name__}")
        if other.currency != self.currency:
            raise CurrencyMismatchError(f"cannot combine {self.currency} with {other.currency}")

    def __add__(self, other: Money) -> Money:
        self._check_same(other)
        return Money(amount=self.amount + other.amount, currency=self.currency)

    def __sub__(self, other: Money) -> Money:
        self._check_same(other)
        return Money(amount=self.amount - other.amount, currency=self.currency)

    def __neg__(self) -> Money:
        return Money(amount=-self.amount, currency=self.currency)

    def __abs__(self) -> Money:
        return Money(amount=abs(self.amount), currency=self.currency)

    def __lt__(self, other: Money) -> bool:
        self._check_same(other)
        return self.amount < other.amount

    def __le__(self, other: Money) -> bool:
        self._check_same(other)
        return self.amount <= other.amount

    @property
    def is_zero(self) -> bool:
        return self.amount == 0

    @property
    def sign(self) -> int:
        return (self.amount > 0) - (self.amount < 0)

    # Rendering ------------------------------------------------------------------------

    def to_decimal_string(self) -> str:
        """Exact decimal string without grouping, e.g. ``"-1234.50"``."""
        return format_minor_units(self.amount, self.currency, grouping=False, symbol=False)

    def format(self) -> str:
        """Human string with grouping and symbol, e.g. ``"-$1,234.50"``."""
        return format_minor_units(self.amount, self.currency)

    def __str__(self) -> str:
        return self.format()


def parse_minor_units(text: str, currency: str) -> int:
    """Parse amount text into integer minor units of ``currency`` without floats."""
    raw = text
    s = text.strip()
    if not s:
        raise MoneyParseError("empty amount")
    s, negative = _strip_sign_markers(s, currency, raw)
    if "," in s:
        # Only accept commas as thousands separators in groups of three. "1,5" or
        # "1.234,56" (comma decimal separators) are rejected instead of misread.
        if not re.fullmatch(r"\d{1,3}(,\d{3})+(\.\d*)?", s):
            raise MoneyParseError(
                f"ambiguous amount {raw!r}: commas must group thousands (e.g. 1,234.56)"
            )
        s = s.replace(",", "")
    if not re.fullmatch(r"\d+(\.\d*)?|\.\d+", s):
        raise MoneyParseError(f"not an amount: {raw!r}")
    try:
        value = Decimal(s)
    except InvalidOperation:  # pragma: no cover - regex above already guarantees validity
        raise MoneyParseError(f"not an amount: {raw!r}") from None
    exponent = minor_units(currency)
    scaled = value.scaleb(exponent)
    if scaled != scaled.to_integral_value():
        raise MoneyParseError(
            f"{raw!r} has more than {exponent} decimal places, which {currency} does not allow"
        )
    minor = int(scaled)
    return -minor if negative else minor


def _strip_sign_markers(s: str, currency: str, raw: str) -> tuple[str, bool]:
    """Remove currency code, symbols and sign markers; return (digits, negative).

    Exactly zero or one sign marker is accepted: "(5)", "-5", "5-", "$-5" or "+5".
    Anything with two markers ("--5", "(-5)") is ambiguous and rejected.
    """
    signs: list[str] = []
    if s.startswith("(") and s.endswith(")"):
        signs.append("-")
        s = s[1:-1].strip()
    upper = s.upper()
    if upper.endswith(currency):
        s = s[: -len(currency)].strip()
    elif upper.startswith(currency):
        s = s[len(currency) :].strip()
    if s.endswith("-"):
        signs.append("-")
        s = s[:-1].strip()
    for _ in range(2):  # a sign may sit before or after the currency symbol
        if s.startswith(("-", "+")):
            signs.append(s[0])
            s = s[1:].strip()
        s = _SYMBOL_RE.sub("", s)
    if len(signs) > 1:
        raise MoneyParseError(f"ambiguous sign in amount {raw!r}")
    return s, signs == ["-"]


def format_minor_units(
    amount: int, currency: str, *, grouping: bool = True, symbol: bool = True
) -> str:
    """Format integer minor units exactly, using integer division only."""
    if isinstance(amount, bool) or not isinstance(amount, int):
        raise TypeError(f"amount must be int minor units, got {type(amount).__name__}")
    exponent = minor_units(currency)
    sign = "-" if amount < 0 else ""
    whole, frac = divmod(abs(amount), 10**exponent)
    whole_str = f"{whole:,}" if grouping else str(whole)
    body = f"{whole_str}.{frac:0{exponent}d}" if exponent else whole_str
    if not symbol:
        return f"{sign}{body}"
    sym = CURRENCY_SYMBOLS.get(currency)
    if sym:
        return f"{sign}{sym}{body}"
    return f"{sign}{body} {currency}"


def sum_money(items: Iterable[Money], currency: str) -> Money:
    """Sum amounts that must all be in ``currency``."""
    total = 0
    for m in items:
        if m.currency != currency:
            raise CurrencyMismatchError(f"cannot sum {m.currency} into {currency}")
        total += m.amount
    return Money(amount=total, currency=currency)


def totals_by_currency(items: Iterable[Money]) -> dict[str, int]:
    """Sum amounts per currency. Keys are sorted for stable output."""
    acc: dict[str, int] = {}
    for m in items:
        acc[m.currency] = acc.get(m.currency, 0) + m.amount
    return dict(sorted(acc.items()))


def money_from_json(value: Any) -> Money:
    """Parse ``{"amount": int, "currency": str}`` strictly (rejects floats)."""
    return Money.model_validate(value)
