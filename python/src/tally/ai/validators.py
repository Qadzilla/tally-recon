"""Check model output against the facts it was given.

The rule is simple: every amount, percentage, number, date and ID in the text must be
traceable to the facts. The model may round, but only in a way the text makes visible:

- ``$520,206.00`` and ``$520,206`` must equal a fact to the cent or to the dollar shown;
- ``$520.2k`` and ``$11.0M`` must equal a fact when rounded to the precision written
  (0.1k and 0.1M here). A trailing zero without a suffix is exact: ``$520,000`` is not
  an acceptable way to write $520,206;
- percentages and plain numbers follow the same rule against basis-point and number
  facts;
- a date must be a date in the facts (a day and month without a year must match one);
  a month (``September 2026``, ``2026-09``) must be the month of one;
- an ID (a UUID, an alert id ``a_...`` or a match id ``m_...``) must appear in the facts.

Signs are compared by magnitude, because prose says "spent $5,000" for an outflow of
-$5,000. Numbers that appear inside fact strings (an alert title such as "5.0x usual")
are allowed as well, so quoting a title is fine.

Facts are indexed by key name: ``*_cents`` is money, ``*_bps`` a percentage, ``*_tenths``
a number with one decimal, other integers are plain numbers, the length of every list is
a number, and ISO dates or datetimes in strings are dates.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal

from tally.models.money import MINOR_UNITS

ClaimKind = Literal["money", "percent", "number", "date", "month", "id"]

_MONTHS = {
    name: i
    for i, names in enumerate(
        [("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"),
         ("may",), ("jun", "june"), ("jul", "july"), ("aug", "august"),
         ("sep", "sept", "september"), ("oct", "october"), ("nov", "november"),
         ("dec", "december")],
        start=1,
    )
    for name in names
}  # fmt: skip
_MONTH = r"(?P<mon>" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")\.?"
_SCALES = {"k": 1_000, "thousand": 1_000, "m": 1_000_000, "million": 1_000_000,
           "b": 1_000_000_000, "bn": 1_000_000_000, "billion": 1_000_000_000}  # fmt: skip
_NUM = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"

# Transaction IDs are Rho UUIDs or, for imported bank statements, "bx-" and 20 hex digits;
# alerts and matches are "a_" and "m_" and 16.
_ID_RE = re.compile(
    r"\b(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|bx-[0-9a-f]{20}"
    r"|[am]_[0-9a-f]{16})\b",
    re.IGNORECASE,
)
_ISO_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})(?:T[0-9:.]+(?:Z|[+-]\d{2}:?\d{2})?)?\b")
_ISO_MONTH_RE = re.compile(r"\b(\d{4})-(\d{2})\b")
_MDY_RE = re.compile(
    rf"\b{_MONTH}\s+(?P<day>\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+(?P<year>\d{{4}}))?\b",
    re.IGNORECASE,
)
_DMY_RE = re.compile(
    rf"\b(?P<day>\d{{1,2}})(?:st|nd|rd|th)?\s+{_MONTH}(?:,?\s+(?P<year>\d{{4}}))?\b",
    re.IGNORECASE,
)
_MY_RE = re.compile(rf"\b{_MONTH}\s+(?P<year>\d{{4}})\b", re.IGNORECASE)
_SCALE_ALT = r"thousand|million|billion|bn|[kmb]"
# A dollar sign, "US$", or an ISO 4217 code Tally supports ("USD 5,000", "USD5,000").
_CODES = "|".join(sorted(MINOR_UNITS))
_MONEY_RE = re.compile(
    rf"(?P<neg>-)?(?:\$|\bUS\$|\b(?:{_CODES})(?=\s?\d))\s?(?P<num>{_NUM})"
    rf"(?:\s?(?P<scale>(?i:{_SCALE_ALT}))\b)?",  # codes are upper case; scales any case
)
# Letters right before a figure do not hide it ("up400%", "spent5000"): only a digit,
# separator or currency sign before it means the match would start mid-number. IDs and
# dates are extracted first, so their digits are already taken.
_PERCENT_RE = re.compile(rf"(?<![\d.,])-?(?P<num>{_NUM})\s?(?:%|percent\b)", re.IGNORECASE)
_NUMBER_RE = re.compile(
    rf"(?<![\d.,$])-?(?P<num>{_NUM})(?:\s?(?P<scale>thousand|million|billion)\b|x\b)?",
    re.IGNORECASE,
)
# Markdown list numbering ("1. ", "12) ") is not a figure. Longer numbers at the start of
# a line are figures, so a model cannot pass "1000000. That is what we spent." as a list.
_LIST_MARKER = re.compile(r"^(\s*)\d{1,2}[.)]\s", re.MULTILINE)
_HEADING_LEVEL = re.compile(r"^#{1,6}\s", re.MULTILINE)


@dataclass(frozen=True)
class Claim:
    kind: ClaimKind
    text: str
    value: Any


@dataclass
class FactIndex:
    """Everything a text is allowed to mention, extracted from a JSON-like facts object."""

    money_cents: set[int] = field(default_factory=set)
    percents_bps: set[int] = field(default_factory=set)
    numbers: set[Decimal] = field(default_factory=set)
    dates: set[dt.date] = field(default_factory=set)
    months: set[tuple[int, int]] = field(default_factory=set)
    ids: set[str] = field(default_factory=set)

    @classmethod
    def from_facts(cls, facts: Any) -> FactIndex:
        index = cls()
        index._walk(facts, "")
        index.months |= {(d.year, d.month) for d in index.dates}
        index.numbers |= {Decimal(d.year) for d in index.dates}
        return index

    def _walk(self, value: Any, key: str) -> None:
        if isinstance(value, Mapping):
            for k, v in value.items():
                self._walk(v, str(k))
        elif isinstance(value, list | tuple):
            self.numbers.add(Decimal(len(value)))
            for v in value:
                self._walk(v, key)
        elif isinstance(value, bool) or value is None:
            return
        elif isinstance(value, int):
            self._add_int(key, value)
        elif isinstance(value, dt.date):
            self.dates.add(value)
        elif isinstance(value, str):
            self._add_string(value)

    def _add_int(self, key: str, value: int) -> None:
        if key.endswith("_cents"):
            self.money_cents.add(abs(value))
        elif key.endswith("_bps"):
            self.percents_bps.add(abs(value))
        elif key.endswith("_tenths"):
            self.numbers.add(abs(Decimal(value) / 10))
        elif key.endswith("_pct"):
            self.numbers.add(abs(Decimal(value) / 100))
            self.percents_bps.add(abs(value) * 100)
        else:
            self.numbers.add(abs(Decimal(value)))

    def _add_string(self, text: str) -> None:
        for claim in extract_claims(text):
            if claim.kind == "id":
                self.ids.add(claim.value)
            elif claim.kind == "date" and isinstance(claim.value, dt.date):
                self.dates.add(claim.value)
            elif claim.kind == "month":
                self.months.add(claim.value)
            elif claim.kind == "money":
                value, _quantum = claim.value
                self.money_cents.add(int(abs(value) * 100))
            elif claim.kind == "percent":
                value, _quantum = claim.value
                self.percents_bps.add(int(abs(value) * 100))
            elif claim.kind == "number":
                value, _quantum = claim.value
                self.numbers.add(abs(value))


def _decimal(num: str) -> tuple[Decimal, Decimal]:
    """Parse a written number; return its value and the quantum its last digit stands for."""
    clean = num.replace(",", "")
    value = Decimal(clean)
    decimals = len(clean.split(".")[1]) if "." in clean else 0
    return value, Decimal(1).scaleb(-decimals)


def _scaled(num: str, scale: str | None) -> tuple[Decimal, Decimal]:
    """Value and quantum of a figure with an optional k/M/B suffix.

    A suffixed figure must still carry two significant digits: "$1M" is read as
    "$1.0M", so it cannot stand for $520,000.
    """
    value, quantum = _decimal(num)
    if not scale:
        return value, quantum
    factor = Decimal(_SCALES[scale.lower()])
    value, quantum = value * factor, quantum * factor
    if value:
        two_digits = Decimal(1).scaleb(value.adjusted() - 1)
        quantum = min(quantum, two_digits)
    return value, quantum


def _day(year: int | None, month: int, day: int) -> dt.date | tuple[int, int] | None:
    if year is None:
        return (month, day) if 1 <= day <= 31 else None
    try:
        return dt.date(year, month, day)
    except ValueError:
        return None


def _id_claim(m: re.Match[str]) -> Claim | None:
    return Claim("id", m.group(0), m.group(0).lower())


def _iso_claim(m: re.Match[str]) -> Claim | None:
    return Claim("date", m.group(0), _day(int(m.group(1)), int(m.group(2)), int(m.group(3))))


def _named_date_claim(m: re.Match[str]) -> Claim | None:
    year = int(m.group("year")) if m.group("year") else None
    return Claim(
        "date", m.group(0), _day(year, _MONTHS[m.group("mon").lower()], int(m.group("day")))
    )


def _named_month_claim(m: re.Match[str]) -> Claim | None:
    return Claim("month", m.group(0), (int(m.group("year")), _MONTHS[m.group("mon").lower()]))


def _iso_month_claim(m: re.Match[str]) -> Claim | None:
    month = int(m.group(2))
    return Claim("month", m.group(0), (int(m.group(1)), month)) if 1 <= month <= 12 else None


def _money_claim(m: re.Match[str]) -> Claim | None:
    return Claim("money", m.group(0).strip(), _scaled(m.group("num"), m.group("scale")))


def _percent_claim(m: re.Match[str]) -> Claim | None:
    return Claim("percent", m.group(0).strip(), _decimal(m.group("num")))


def _number_claim(m: re.Match[str]) -> Claim | None:
    return Claim("number", m.group(0).strip(), _scaled(m.group("num"), m.group("scale")))


# Longest, most specific patterns first: an ID is never read as a number, a date never
# as an amount.
_EXTRACTORS: tuple[tuple[re.Pattern[str], Callable[[re.Match[str]], Claim | None]], ...] = (
    (_ID_RE, _id_claim),
    (_ISO_RE, _iso_claim),
    (_MDY_RE, _named_date_claim),
    (_DMY_RE, _named_date_claim),
    (_MY_RE, _named_month_claim),
    (_ISO_MONTH_RE, _iso_month_claim),
    (_MONEY_RE, _money_claim),
    (_PERCENT_RE, _percent_claim),
    (_NUMBER_RE, _number_claim),
)


def extract_claims(text: str) -> list[Claim]:
    """Find every checkable figure in ``text``, most specific patterns first, no overlaps."""
    text = _HEADING_LEVEL.sub("", _LIST_MARKER.sub(r"\1", text))
    taken = [False] * len(text)
    claims: list[tuple[int, Claim]] = []
    for pattern, build in _EXTRACTORS:
        for m in pattern.finditer(text):
            if any(taken[m.start() : m.end()]):
                continue
            claim = build(m)
            if claim is None:
                continue
            taken[m.start() : m.end()] = [True] * (m.end() - m.start())
            claims.append((m.start(), claim))
    return [c for _, c in sorted(claims, key=lambda item: item[0])]


def _near(value: Decimal, quantum: Decimal, candidates: Iterable[Decimal]) -> bool:
    half = quantum / 2
    target = abs(value)
    return any(abs(c - target) <= half for c in candidates)


def check_claim(claim: Claim, index: FactIndex) -> str | None:
    """Return an error message, or None when the claim is supported by the facts."""
    kind, text, value = claim.kind, claim.text, claim.value
    ok: bool
    if kind == "id":
        ok = value in index.ids
    elif kind == "date":
        if value is None:
            return f'"{text}" is not a valid date'
        if isinstance(value, dt.date):
            ok = value in index.dates
        else:
            ok = any((d.month, d.day) == value for d in index.dates)
    elif kind == "month":
        ok = value in index.months
    elif kind == "money":
        amount, quantum = value
        ok = _near(amount, quantum, (Decimal(c) / 100 for c in index.money_cents))
    elif kind == "percent":
        amount, quantum = value
        ok = _near(amount, quantum, (Decimal(b) / 100 for b in index.percents_bps))
    else:
        amount, quantum = value
        ok = _near(amount, quantum, index.numbers)
    if ok:
        return None
    noun = {"id": "ID", "money": "amount", "percent": "percentage", "number": "number",
            "date": "date", "month": "month"}[kind]  # fmt: skip
    return f'{noun} "{text}" does not match any figure in the facts'


def validate_text(text: str, index: FactIndex) -> list[str]:
    """All problems with ``text``, in reading order; an empty list means it passed."""
    if not text.strip():
        return ["the answer is empty"]
    errors: list[str] = []
    for claim in extract_claims(text):
        error = check_claim(claim, index)
        if error and error not in errors:
            errors.append(error)
    return errors


def cited_ids(text: str) -> list[str]:
    """IDs mentioned in ``text``, in order of first appearance."""
    seen: dict[str, None] = {}
    for m in _ID_RE.finditer(text):
        seen.setdefault(m.group(0).lower(), None)
    return list(seen)
