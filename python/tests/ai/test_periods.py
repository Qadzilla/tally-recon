"""Reading periods out of questions: relative, absolute, clipped and outside the data."""

from __future__ import annotations

import datetime as dt

import pytest

from tally.ai.periods import parse_period

AS_OF = dt.date(2026, 11, 30)
FIRST = dt.date(2023, 5, 31)


def span(question: str, as_of: dt.date = AS_OF) -> tuple[str, str]:
    return parse_period(question, as_of=as_of, first=FIRST).iso()


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("spend last month", ("2026-10-01", "2026-10-31")),
        ("spend in the previous month", ("2026-10-01", "2026-10-31")),
        ("spend this month", ("2026-11-01", "2026-11-30")),
        ("spend this week", ("2026-11-24", "2026-11-30")),
        ("spend last week", ("2026-11-17", "2026-11-23")),
        ("spend this year", ("2026-01-01", "2026-11-30")),
        ("spend year to date", ("2026-01-01", "2026-11-30")),
        ("spend last year", ("2025-01-01", "2025-12-31")),
        ("spend today", ("2026-11-30", "2026-11-30")),
        ("spend yesterday", ("2026-11-29", "2026-11-29")),
        ("spend in the last 30 days", ("2026-11-01", "2026-11-30")),
        ("spend in the past 2 weeks", ("2026-11-17", "2026-11-30")),
        ("spend over the previous 3 months", ("2026-08-01", "2026-10-31")),
    ],
)
def test_relative_periods_are_anchored_on_the_last_data_date(
    question: str, expected: tuple[str, str]
) -> None:
    assert span(question) == expected


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("spend from 2026-02-03 to 2026-03-04", ("2026-02-03", "2026-03-04")),
        ("spend on 2026-02-03", ("2026-02-03", "2026-02-03")),
        ("spend in September, October and November 2026", ("2026-09-01", "2026-11-30")),
        ("spend from November to February", ("2025-11-01", "2026-02-28")),
        ("spend in Sept 2025", ("2025-09-01", "2025-09-30")),
        ("spend in February 2024", ("2024-02-01", "2024-02-29")),
        ("spend in Q3 2026", ("2026-07-01", "2026-09-30")),
        ("spend in October", ("2026-10-01", "2026-10-31")),
        ("spend in December", ("2025-12-01", "2025-12-31")),
        ("spend in 2025", ("2025-01-01", "2025-12-31")),
    ],
)
def test_absolute_periods(question: str, expected: tuple[str, str]) -> None:
    assert span(question) == expected


def test_periods_are_clipped_to_the_data() -> None:
    assert span("spend in 2023") == ("2023-05-31", "2023-12-31")
    assert span("spend in 2026") == ("2026-01-01", "2026-11-30")


def test_period_outside_the_data_is_flagged() -> None:
    before = parse_period("revenue in 2019", as_of=AS_OF, first=FIRST)
    assert before.outside == "the data starts on 2023-05-31"
    after = parse_period("spend in December 2026", as_of=AS_OF, first=FIRST)
    assert after.outside == "the data ends on 2026-11-30"


def test_no_period_means_all_data() -> None:
    period = parse_period("how much cash do we have", as_of=AS_OF, first=FIRST)
    assert period.iso() == ("2023-05-31", "2026-11-30")
    assert not period.explicit
    assert period.outside is None


def test_month_end_handles_december() -> None:
    assert span("spend in December 2024") == ("2024-12-01", "2024-12-31")
