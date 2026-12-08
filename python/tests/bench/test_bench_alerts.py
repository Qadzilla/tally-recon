"""Alert benchmark scoring and its report section."""

from __future__ import annotations

import datetime as dt

from tally.bench.alerts import AlertBench, score_alerts
from tally.bench.runner import SMALL, render_markdown, run_bench
from tally.insights.alerts import Alert, Severity


def _alert(kind: str, ids: list[str], aid: str) -> Alert:
    return Alert(id=aid, type=kind, severity=Severity.LOW, date=dt.date(2026, 1, 1), vendor="v",
                 transaction_ids=ids, title="t", explanation="e", facts={})  # fmt: skip


def test_score_alerts_strict_and_adjusted() -> None:
    anomalies = [{"type": "new_vendor", "transaction_ids": ["t1"]},
                 {"type": "new_vendor", "transaction_ids": ["t9"]}]  # fmt: skip
    alerts = [_alert("new_vendor", ["t1"], "a1"), _alert("new_vendor", ["t2"], "base"),
              _alert("new_vendor", ["t3"], "a3")]  # fmt: skip
    scored = score_alerts(alerts, anomalies, baseline={"base"})["new_vendor"]
    assert scored["strict"] == {"correct": 1, "predicted": 3, "found": 1, "actual": 2}
    assert scored["adjusted"] == {"correct": 1, "predicted": 2, "found": 1, "actual": 2}


def test_duplicate_alert_must_contain_both_planted_ids() -> None:
    anomalies = [{"type": "duplicate_charge", "transaction_ids": ["t1", "t2"]}]
    partial = score_alerts([_alert("duplicate_charge", ["t1", "t5"], "x")], anomalies, set())
    assert partial["duplicate_charge"]["strict"]["found"] == 0
    full = score_alerts([_alert("duplicate_charge", ["t1", "t2"], "y")], anomalies, set())
    assert full["duplicate_charge"]["strict"]["found"] == 1


def test_bench_with_alert_section() -> None:
    bench = AlertBench()
    result = run_bench(splits=SMALL, difficulties=("easy",), hooks=(bench.hook,))
    text = render_markdown(result, sections=[bench.section])
    assert "## Alerts" in text
    assert "| held-out | new_vendor | easy |" in text
    for run in result.runs:
        counts = run.extras["alerts"]["new_vendor"]["strict"]
        assert counts["actual"] == 3
        assert counts["found"] == 3
