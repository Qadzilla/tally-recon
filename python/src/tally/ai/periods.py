"""Read a time period out of a question.

Relative periods are anchored on the last date in the data (``as_of``), not on today:
"last month" is the calendar month before ``as_of``'s month, "this month" runs from its
first day to ``as_of``, "last N days" is the N days ending on ``as_of``. A month named
without a year is its most recent occurrence on or before ``as_of``. Periods are clipped
to the data; a period entirely outside it is reported as such so the caller can refuse.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Callable
from dataclasses import dataclass

_MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6, "july": 7,
    "august": 8, "september": 9, "october": 10, "november": 11, "december": 12,
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "jun": 6, "jul": 7, "aug": 8, "sep": 9,
    "sept": 9, "oct": 10, "nov": 11, "dec": 12,
}  # fmt: skip
_MONTH = "(" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")\b"
_MONTH_LIST = re.compile(
    rf"\b{_MONTH}(?:\s*(?:,|and|to|through|-)\s*(?:and\s+)?{_MONTH})+(?:,?\s+(\d{{4}}))?"
)
_MONTH_YEAR = re.compile(rf"\b{_MONTH}\.?,?\s+(\d{{4}})\b")
_MONTH_ONLY = re.compile(rf"\b(?:in|during|for|of)\s+{_MONTH}(?!\s*\d)")
_ISO_RANGE = re.compile(
    r"\b(\d{4}-\d{2}-\d{2})\s*(?:to|through|until|-|and)\s*(\d{4}-\d{2}-\d{2})\b"
)
_ISO_DAY = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_QUARTER = re.compile(r"\bq([1-4])\s*(\d{4})\b")
_YEAR = re.compile(r"\b(?:in|during|for|of|since)?\s*((?:19|20)\d{2})\b")
_LAST_N = re.compile(r"\b(?:last|past|previous)\s+(\d{1,3})\s+(day|week|month)s?\b")


@dataclass(frozen=True)
class Period:
    start: dt.date
    end: dt.date
    label: str
    explicit: bool = True
    outside: str | None = None  # set when the period lies entirely outside the data

    def iso(self) -> tuple[str, str]:
        return self.start.isoformat(), self.end.isoformat()


def _month_end(year: int, month: int) -> dt.date:
    nxt = dt.date(year + month // 12, month % 12 + 1, 1)
    return nxt - dt.timedelta(days=1)


def _shift_months(day: dt.date, months: int) -> dt.date:
    index = day.year * 12 + day.month - 1 + months
    return dt.date(index // 12, index % 12 + 1, 1)


def _recent_month(month: int, as_of: dt.date) -> int:
    return as_of.year if month <= as_of.month else as_of.year - 1


def _relative(q: str, as_of: dt.date) -> tuple[dt.date, dt.date, str] | None:
    first = as_of.replace(day=1)
    simple = {
        "last month": (_shift_months(first, -1), first - dt.timedelta(days=1)),
        "previous month": (_shift_months(first, -1), first - dt.timedelta(days=1)),
        "this month": (first, as_of),
        "this week": (as_of - dt.timedelta(days=6), as_of),
        "last week": (as_of - dt.timedelta(days=13), as_of - dt.timedelta(days=7)),
        "this year": (dt.date(as_of.year, 1, 1), as_of),
        "year to date": (dt.date(as_of.year, 1, 1), as_of),
        "last year": (dt.date(as_of.year - 1, 1, 1), dt.date(as_of.year - 1, 12, 31)),
        "today": (as_of, as_of),
        "yesterday": (as_of - dt.timedelta(days=1), as_of - dt.timedelta(days=1)),
    }
    for phrase, (start, end) in simple.items():
        if re.search(rf"\b{phrase}\b", q):
            return start, end, phrase
    m = _LAST_N.search(q)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        if unit == "month":
            return _shift_months(first, -n), first - dt.timedelta(days=1), m.group(0)
        days = n * (7 if unit == "week" else 1)
        return as_of - dt.timedelta(days=days - 1), as_of, m.group(0)
    return None


_Span = tuple[dt.date, dt.date, str]


def _iso_range(m: re.Match[str], _as_of: dt.date) -> _Span:
    return dt.date.fromisoformat(m.group(1)), dt.date.fromisoformat(m.group(2)), m.group(0)


def _iso_day(m: re.Match[str], _as_of: dt.date) -> _Span:
    day = dt.date.fromisoformat(m.group(1))
    return day, day, m.group(1)


def _month_list(m: re.Match[str], as_of: dt.date) -> _Span:
    months = [_MONTHS[x] for x in re.findall(_MONTH, m.group(0))]
    last = m.group(m.lastindex or 0)
    year = int(last) if last.isdigit() else None
    y_last = year or _recent_month(months[-1], as_of)
    y_first = y_last if months[0] <= months[-1] else y_last - 1
    return dt.date(y_first, months[0], 1), _month_end(y_last, months[-1]), m.group(0)


def _month_year(m: re.Match[str], _as_of: dt.date) -> _Span:
    month, year = _MONTHS[m.group(1)], int(m.group(2))
    return dt.date(year, month, 1), _month_end(year, month), m.group(0)


def _quarter(m: re.Match[str], _as_of: dt.date) -> _Span:
    quarter, year = int(m.group(1)), int(m.group(2))
    return dt.date(year, 3 * quarter - 2, 1), _month_end(year, 3 * quarter), m.group(0)


def _month_only(m: re.Match[str], as_of: dt.date) -> _Span:
    month = _MONTHS[m.group(1)]
    year = _recent_month(month, as_of)
    return dt.date(year, month, 1), _month_end(year, month), m.group(0).split()[-1]


def _year(m: re.Match[str], _as_of: dt.date) -> _Span:
    year = int(m.group(1))
    return dt.date(year, 1, 1), dt.date(year, 12, 31), m.group(1)


# Most specific first: a date range before a single date, a month list before one month.
_ABSOLUTE: tuple[tuple[re.Pattern[str], Callable[[re.Match[str], dt.date], _Span]], ...] = (
    (_ISO_RANGE, _iso_range),
    (_ISO_DAY, _iso_day),
    (_MONTH_LIST, _month_list),
    (_MONTH_YEAR, _month_year),
    (_QUARTER, _quarter),
    (_MONTH_ONLY, _month_only),
    (_YEAR, _year),
)


def _absolute(q: str, as_of: dt.date) -> _Span | None:
    for pattern, build in _ABSOLUTE:
        m = pattern.search(q)
        if m:
            return build(m, as_of)
    return None


def parse_period(question: str, *, as_of: dt.date, first: dt.date) -> Period:
    """The period a question asks about; the whole data range when it names none."""
    q = question.lower()
    found = _relative(q, as_of) or _absolute(q, as_of)
    if found is None:
        return Period(first, as_of, f"all data ({first} to {as_of})", explicit=False)
    start, end, label = found
    if start > as_of:
        return Period(start, end, label, outside=f"the data ends on {as_of}")
    if end < first:
        return Period(start, end, label, outside=f"the data starts on {first}")
    return Period(max(start, first), min(end, as_of), label)
