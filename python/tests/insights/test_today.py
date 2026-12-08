"""The Today view: watermark-based "since your last visit" and the headline figures."""

from __future__ import annotations

import datetime as dt

from tally.ai.tools import QAData
from tally.insights.alerts import Alert, Severity
from tally.insights.metrics import compute_brief
from tally.insights.today import FIRST_VISIT_DAYS, NEW_TRANSACTIONS_SHOWN, compute_today
from tally.reconcile.engine import SourceInput
from tally.reconcile.model import Period
from tally.reconcile.report import reconcile
from tests.insights.test_metrics import TZ, raw, snap

END = dt.date(2026, 6, 30)


def at(day: dt.date, hour: int = 12) -> dt.datetime:
    return dt.datetime(day.year, day.month, day.day, hour, tzinfo=TZ)


def data(days_back: range = range(14), **kwargs: object) -> QAData:
    txns = [raw(f"t{n:02d}", -100 * (n + 1), END - dt.timedelta(days=n)) for n in days_back]
    txns.append(raw("in", 5_000, END - dt.timedelta(days=1), "Customer", ttype="incoming_ach"))
    return QAData(snap(txns, {"checking": 1_000_000, "savings": 500_000}), TZ, **kwargs)  # type: ignore[arg-type]


def alert(aid: str, ids: list[str]) -> Alert:
    return Alert(id=aid, type="amount_spike", severity=Severity.HIGH, date=END, vendor="Acme",
                 transaction_ids=ids, title=aid, explanation="", facts={})  # fmt: skip


def test_first_visit_shows_the_last_seven_days_newest_first() -> None:
    today = compute_today(data())
    s = today.since
    assert s.first_visit
    assert s.window_start == at(END - dt.timedelta(days=FIRST_VISIT_DAYS - 1), 0)
    # t00..t06 fall in the window, plus the incoming payment on END - 1.
    assert s.count == FIRST_VISIT_DAYS + 1
    assert s.inflow_cents == 5_000
    assert s.outflow_cents == -sum(100 * (n + 1) for n in range(FIRST_VISIT_DAYS))
    shown = [t.initiated_at for t in s.transactions]
    assert shown == sorted(shown, reverse=True)
    assert len(s.transactions) == min(s.count, NEW_TRANSACTIONS_SHOWN)


def test_watermark_round_trip_shows_nothing_new() -> None:
    d = data()
    first = compute_today(d)
    again = compute_today(d, first.watermark)
    assert first.watermark == at(END)
    assert not again.since.first_visit
    assert again.since.count == 0
    assert again.since.transactions == []


def test_since_is_strictly_after_the_watermark() -> None:
    d = data()
    s = compute_today(d, at(END - dt.timedelta(days=2))).since
    # Only t00 and t01 and the payment were initiated after noon two days ago.
    assert sorted(t.id for t in s.transactions) == ["in", "t00", "t01"]


def test_naive_since_is_read_in_the_business_time_zone() -> None:
    d = data()
    naive = dt.datetime(END.year, END.month, END.day, 11, 59)  # noqa: DTZ001 - naive on purpose
    s = compute_today(d, naive).since
    assert s.window_start == at(END).replace(hour=11, minute=59)
    assert [t.id for t in s.transactions] == ["t00"]


def test_only_alerts_citing_a_new_transaction_are_new() -> None:
    d = data(alerts=[alert("a_old", ["t05"]), alert("a_new", ["t05", "t00"])])
    s = compute_today(d, at(END - dt.timedelta(days=1))).since
    assert s.alert_count == 1
    assert [a.id for a in s.alerts] == ["a_new"]


def test_headline_figures_match_the_brief() -> None:
    d = data()
    today = compute_today(d)
    brief = compute_brief(d.snapshot, tz=TZ, as_of=d.as_of, alerts=d.alerts)
    assert today.cash_total_cents == brief.cash_total_cents == 1_500_000
    assert today.runway == brief.runway
    assert today.net_burn_cents == brief.burn.net_burn_cents
    assert today.this_week == brief.this_week
    assert today.needs_review is None
    assert today.unreconciled is None
    assert today.review_by_source == {}


def test_review_counts_come_from_the_report() -> None:
    d0 = data()
    period = Period(start=END.replace(day=1), end=END)
    report = reconcile(d0.bank, [SourceInput("gl", "gl", [])], period=period, timezone=TZ.key)
    today = compute_today(data(report=report))
    assert today.needs_review == 0
    assert today.review_by_source == {"gl": 0}
    assert today.unreconciled == report.bank.unreconciled
