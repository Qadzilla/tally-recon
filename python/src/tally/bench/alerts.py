"""Alert benchmark: planted anomalies versus detector output, with a baseline run.

The bank data already contains real irregularities (the sandbox has its own new vendors,
same-day repeat charges and usage spikes). So precision is reported two ways:

- strict: every alert of a type that is not a planted anomaly counts as a false positive;
- adjusted: alerts that also fire on the unmodified sandbox data (same window, same
  settings) are excluded, because they come from the base data, not the planted set.

Recall is the share of planted anomalies whose transactions appear in an alert of the
same type.
"""

from __future__ import annotations

import datetime as dt
from typing import Any
from zoneinfo import ZoneInfo

from tally.bench.runner import BenchResult, RunResult, pct
from tally.bench.scoring import Tally
from tally.insights.alerts import DETECTORS, Alert, detect_alerts
from tally.snapshot import Snapshot, load_bundled_sandbox


class AlertBench:
    def __init__(self) -> None:
        self._baseline: dict[tuple[str, str], set[str]] = {}

    def _baseline_ids(self, as_of: dt.date, tz: str) -> set[str]:
        key = (as_of.isoformat(), tz)
        if key not in self._baseline:
            bank = load_bundled_sandbox().bank_transactions(ZoneInfo(tz))
            self._baseline[key] = {a.id for a in detect_alerts(bank, as_of=as_of, tz=ZoneInfo(tz))}
        return self._baseline[key]

    def hook(self, snapshot: Snapshot, truth: dict[str, Any], result: RunResult) -> None:
        tz = truth["timezone"]
        as_of = dt.date.fromisoformat(truth["period"]["end"])
        alerts = detect_alerts(snapshot.bank_transactions(ZoneInfo(tz)), as_of=as_of,
                               tz=ZoneInfo(tz))  # fmt: skip
        baseline = self._baseline_ids(as_of, tz)
        result.extras["alerts"] = score_alerts(alerts, truth["anomalies"], baseline)

    @staticmethod
    def section(result: BenchResult) -> list[str]:
        lines = [
            "",
            "## Alerts",
            "",
            "Planted anomalies against detector output over the 90-day window ending on the "
            "last day of the period. Strict precision counts every other alert as a false "
            "positive; adjusted precision first removes alerts that also fire on the "
            "unmodified sandbox data.",
            "",
            "| Split | Type | Difficulty | Strict precision | Adjusted precision | Recall "
            "| Found |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
        for split in result.splits():
            for kind in DETECTORS:
                for diff in result.difficulties():
                    strict, adjusted = Tally(), Tally()
                    for r in result.runs:
                        if r.split != split or r.difficulty != diff or "alerts" not in r.extras:
                            continue
                        counts = r.extras["alerts"][kind]
                        strict.add(Tally(**counts["strict"]))
                        adjusted.add(Tally(**counts["adjusted"]))
                    lines.append(
                        f"| {split} | {kind} | {diff} | {pct(strict.precision_bps())} | "
                        f"{pct(adjusted.precision_bps())} | {pct(strict.recall_bps())} | "
                        f"{strict.found}/{strict.actual} |"
                    )
        return lines


def score_alerts(
    alerts: list[Alert], anomalies: list[dict[str, Any]], baseline: set[str]
) -> dict[str, dict[str, dict[str, int]]]:
    out: dict[str, dict[str, dict[str, int]]] = {}
    for kind in DETECTORS:
        planted = [set(a["transaction_ids"]) for a in anomalies if a["type"] == kind]
        mine = [a for a in alerts if a.type == kind]

        def hits(alert: Alert, planted: list[set[str]] = planted) -> bool:
            return any(p <= set(alert.transaction_ids) for p in planted)

        found = sum(1 for p in planted if any(p <= set(a.transaction_ids) for a in mine))
        correct = sum(1 for a in mine if hits(a))
        fresh = [a for a in mine if a.id not in baseline]
        out[kind] = {
            "strict": {"correct": correct, "predicted": len(mine), "found": found,
                       "actual": len(planted)},
            "adjusted": {"correct": sum(1 for a in fresh if hits(a)), "predicted": len(fresh),
                         "found": found, "actual": len(planted)},
        }  # fmt: skip
    return out
