"""The ``.tally/`` workspace: configuration, inputs, decisions, audit log and reports.

Layout (paths in ``tally.yaml`` are relative to the directory that contains ``.tally``)::

    .tally/
      tally.yaml           sources, period, time zone, matching overrides
      snapshot.json.gz     bank data from `tally fetch` or `tally demo`
      trust_rules.yaml     optional; defaults apply when absent
      decisions.json       reviewer decisions
      audit.jsonl          append-only, hash-chained event log
      reports/latest.json  last reconciliation report (also latest.txt)
      cache/               categorization cache and other derived data

A reconciliation run records the fingerprint of every input in the audit log. ``tally
audit verify`` re-runs the most recent reconciliation from those inputs and compares the
report digest.
"""

from __future__ import annotations

import datetime as dt
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from tally.audit import AuditLog, sha256_file, utc_now, verify_chain
from tally.ingest import AdapterOptions, load_source
from tally.models.records import BankTransaction
from tally.reconcile.config import MatchConfig
from tally.reconcile.decisions import Decision, DecisionStore, Verdict, constraints_from, latest
from tally.reconcile.engine import SourceInput, pair_content
from tally.reconcile.model import Match, Period, ReconReport
from tally.reconcile.report import reconcile, render_text, report_digest, to_json
from tally.reconcile.trust import TrustClassifier, load_trust_rules
from tally.snapshot import Snapshot, load_snapshot

WORKSPACE_DIR = ".tally"
CONFIG_FILE = "tally.yaml"
ADAPTER_KIND = {"gl": "gl", "bills": "bill", "receipts": "receipt", "generic": "generic"}


class WorkspaceError(ValueError):
    """The workspace is missing or misconfigured."""


class StaleReportError(WorkspaceError):
    """The inputs changed after the latest report, so it cannot be reviewed."""


class SourceConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,31}$")
    adapter: str = Field(pattern=r"^(gl|bills|receipts|generic)$")
    path: str
    mapping: str | None = None
    coverage: list[str] | None = None
    currency: str = "USD"
    date_format: str | None = None
    encoding: str = "utf-8"
    delimiter: str = ","


class WorkspaceConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int = 1
    timezone: str = "America/New_York"
    period: Period | None = None
    snapshot: str = f"{WORKSPACE_DIR}/snapshot.json.gz"
    trust_rules: str = f"{WORKSPACE_DIR}/trust_rules.yaml"
    sources: list[SourceConfig] = Field(default_factory=list)
    matching: MatchConfig = Field(default_factory=MatchConfig)


def _fingerprint(path: Path) -> str:
    return sha256_file(path) if path.exists() else "absent"


@dataclass
class VerifyResult:
    ok: bool
    lines: list[str] = field(default_factory=list)

    def fail(self, message: str) -> None:
        self.ok = False
        self.lines.append(f"FAIL {message}")

    def note(self, message: str) -> None:
        self.lines.append(f"ok   {message}")


class Workspace:
    def __init__(self, root: Path, clock: Callable[[], datetime] = utc_now) -> None:
        self.root = root.resolve()
        self.dir = self.root / WORKSPACE_DIR
        self.clock = clock

    # -- locations -------------------------------------------------------------------

    @property
    def config_path(self) -> Path:
        return self.dir / CONFIG_FILE

    @property
    def decisions(self) -> DecisionStore:
        return DecisionStore(self.dir / "decisions.json")

    @property
    def audit(self) -> AuditLog:
        return AuditLog(self.dir / "audit.jsonl", clock=self.clock)

    @property
    def reports_dir(self) -> Path:
        return self.dir / "reports"

    @property
    def cache_dir(self) -> Path:
        return self.dir / "cache"

    def resolve(self, relative: str) -> Path:
        path = Path(relative)
        return path if path.is_absolute() else self.root / path

    # -- config ----------------------------------------------------------------------

    def exists(self) -> bool:
        return self.config_path.exists()

    def config(self) -> WorkspaceConfig:
        if not self.exists():
            raise WorkspaceError(
                f"no workspace at {self.dir}; run `tally import <statement.csv> --account NAME` "
                "for your bank's exports, `tally demo` for sample data or `tally init` to start one"
            )
        try:
            data: Any = yaml.safe_load(self.config_path.read_text(encoding="utf-8")) or {}
            return WorkspaceConfig.model_validate(data)
        except yaml.YAMLError as exc:
            raise WorkspaceError(f"{self.config_path}: not valid YAML ({exc})") from None
        except ValidationError as exc:
            problems = "\n".join(
                f"  {'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()
            )
            raise WorkspaceError(f"{self.config_path}: invalid configuration\n{problems}") from None

    def write_config(self, config: WorkspaceConfig) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        data = {
            "version": config.version,
            "timezone": config.timezone,
            **config.model_dump(mode="json", exclude_defaults=True, exclude_none=True),
        }
        self.config_path.write_text(
            "# Tally workspace configuration. Paths are relative to the project directory.\n"
            + yaml.safe_dump(data, sort_keys=False),
            encoding="utf-8",
        )

    # -- inputs ----------------------------------------------------------------------

    def snapshot(self) -> Snapshot:
        return load_snapshot(self.resolve(self.config().snapshot))

    def bank(self) -> list[BankTransaction]:
        cfg = self.config()
        return self.snapshot().bank_transactions(ZoneInfo(cfg.timezone))

    def load_sources(self) -> list[SourceInput]:
        inputs = []
        for sc in self.config().sources:
            path = self.resolve(sc.path)
            options = AdapterOptions(currency=sc.currency, date_format=sc.date_format,
                                     encoding=sc.encoding, delimiter=sc.delimiter)  # fmt: skip
            mapping = self.resolve(sc.mapping) if sc.mapping else None
            result = load_source(sc.name, path, sc.adapter, mapping_path=mapping, options=options)
            fingerprint = result.fingerprint
            if mapping is not None:
                fingerprint = f"{fingerprint}+{_fingerprint(mapping)}"
            inputs.append(
                SourceInput(
                    name=sc.name,
                    kind=ADAPTER_KIND[sc.adapter],
                    records=result.records,
                    coverage=tuple(sc.coverage) if sc.coverage else None,
                    fingerprint=fingerprint,
                )
            )
        return inputs

    def period(self, sources: list[SourceInput]) -> Period:
        """The configured period, or the span of all record dates."""
        configured = self.config().period
        if configured is not None:
            return configured
        dates = [r.date for s in sources for r in s.records]
        if not dates:
            raise WorkspaceError("no period configured and no records to infer one from")
        return Period(start=min(dates), end=max(dates))

    def input_fingerprints(self) -> dict[str, Any]:
        cfg = self.config()
        return {
            "config": _fingerprint(self.config_path),
            "snapshot": _fingerprint(self.resolve(cfg.snapshot)),
            "trust_rules": _fingerprint(self.resolve(cfg.trust_rules)),
            "sources": {
                sc.name: _fingerprint(self.resolve(sc.path))
                + (f"+{_fingerprint(self.resolve(sc.mapping))}" if sc.mapping else "")
                for sc in cfg.sources
            },
        }

    # -- reconciliation --------------------------------------------------------------

    def _reconcile(self, decisions: list[Decision], period: Period | None = None) -> ReconReport:
        cfg = self.config()
        sources = self.load_sources()
        rules = load_trust_rules(self.resolve(cfg.trust_rules))
        return reconcile(
            self.bank(),
            sources,
            period=period or self.period(sources),
            timezone=cfg.timezone,
            config=cfg.matching,
            constraints=constraints_from(decisions),
            classify=TrustClassifier(rules),
        )

    def run(self, *, period: Period | None = None) -> ReconReport:
        """Reconcile, save the report, and record the run in the audit log."""
        if not self.config().sources:
            raise WorkspaceError(
                f"{self.config_path} lists no sources; add your books under `sources:` "
                "(the comments in that file show how)"
            )
        decisions = self.decisions.load()
        effective = [d.model_dump(mode="json") for d in latest(decisions).values()]
        sources = self.load_sources()
        used_period = period or self.period(sources)
        started = self.audit.append(
            "run_started",
            {
                "inputs": self.input_fingerprints(),
                "period": used_period.model_dump(mode="json"),
                "decisions": effective,
            },
        )
        report = self._reconcile(decisions, used_period)
        self.reports_dir.mkdir(parents=True, exist_ok=True)
        (self.reports_dir / "latest.json").write_text(to_json(report), encoding="utf-8")
        (self.reports_dir / "latest.txt").write_text(render_text(report), encoding="utf-8")
        counts = {s.name: s.counts.model_dump(mode="json") for s in report.sources}
        self.audit.append(
            "run_completed",
            {"run": started.seq, "report_digest": report.digest, "counts": counts},
        )
        return report

    def latest_report(self) -> ReconReport:
        self.config()  # a clear error when there is no workspace at all
        path = self.reports_dir / "latest.json"
        if not path.exists():
            raise WorkspaceError("no reconciliation report yet; run `tally reconcile`")
        return ReconReport.model_validate_json(path.read_text(encoding="utf-8"))

    def find_match(self, match_id: str) -> Match:
        report = self.latest_report()
        for src in report.sources:
            for m in src.matches:
                if m.id == match_id:
                    return m
        raise WorkspaceError(f"no match {match_id!r} in the latest report")

    def decide(self, match_id: str, verdict: Verdict, note: str = "") -> Decision:
        match = self.find_match(match_id)
        self._require_current_report()
        bank = {b.id: b for b in self.bank()}
        records = {r.record_id: r for s in self.load_sources() if s.name == match.source
                   for r in s.records}  # fmt: skip
        content = pair_content([bank[b] for b in match.bank_ids],
                               [records[r] for r in match.record_ids])  # fmt: skip
        stamp = self.clock().astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        decision = Decision(
            match_id=match.id,
            source=match.source,
            bank_ids=match.bank_ids,
            record_ids=match.record_ids,
            content=content,
            verdict=verdict,
            note=note,
            decided_at=stamp,
        )
        self.decisions.add(decision)
        self.audit.append("decision_recorded", decision.model_dump(mode="json"))
        return decision

    def _require_current_report(self) -> None:
        """Decisions are made on the latest report; its inputs must not have changed since."""
        events = self.audit.read()
        completed = [e for e in events if e.event == "run_completed"]
        started = [e for e in events if completed and e.seq == completed[-1].data["run"]]
        if not started or started[0].data["inputs"] != self.input_fingerprints():
            raise StaleReportError(
                "the inputs changed since the latest report; run `tally reconcile` and "
                "review the new report"
            )

    # -- verification ----------------------------------------------------------------

    def verify(self) -> VerifyResult:
        """Check the chain, the decision store, and replay the last reconciliation."""
        result = VerifyResult(ok=True)
        chain = verify_chain(self.audit)
        if not chain.ok:
            for problem in chain.problems:
                result.fail(f"audit chain: {problem}")
            return result
        events = chain.events
        head = f"; head {events[-1].hash[:16]}" if events else ""
        result.note(f"audit chain intact ({len(events)} events{head})")

        folded = latest(
            Decision.model_validate(e.data) for e in events if e.event == "decision_recorded"
        )
        stored = latest(self.decisions.load())
        differing = sorted(
            k for k in folded.keys() | stored.keys() if folded.get(k) != stored.get(k)
        )
        if differing:
            result.fail(f"decisions.json differs from the audit log for: {', '.join(differing)}")
        else:
            result.note(f"decisions.json matches the audit log ({len(stored)} decisions)")

        self._verify_last_run(events, result)
        return result

    def _verify_last_run(self, events: list[Any], result: VerifyResult) -> None:
        completed = [e for e in events if e.event == "run_completed"]
        if not completed:
            if (self.reports_dir / "latest.json").exists():
                result.fail("reports/latest.json exists but the audit log records no completed run")
            else:
                result.note("no completed reconciliation run to replay")
            return
        last = completed[-1]
        started = next(e for e in events if e.seq == last.data["run"])
        recorded_inputs = started.data["inputs"]
        current_inputs = self.input_fingerprints()
        if recorded_inputs != current_inputs:
            changed = sorted(
                k for k in recorded_inputs if recorded_inputs[k] != current_inputs.get(k)
            )
            result.fail(
                f"inputs changed since run {started.seq} ({', '.join(changed)}); "
                "run `tally reconcile` to record a new run"
            )
            return
        decisions = [Decision.model_validate(d) for d in started.data["decisions"]]
        period = Period.model_validate(started.data["period"])
        replayed = self._reconcile(decisions, period)
        if replayed.digest != last.data["report_digest"]:
            result.fail(f"replay of run {started.seq} gives a different report digest")
        else:
            result.note(f"replay of run {started.seq} reproduces digest {replayed.digest[:16]}")
        saved = self.reports_dir / "latest.json"
        if saved.exists():
            report = ReconReport.model_validate_json(saved.read_text(encoding="utf-8"))
            if (
                report_digest(report) != report.digest
                or report.digest != last.data["report_digest"]
            ):
                result.fail("reports/latest.json does not match the recorded digest")
            else:
                result.note("reports/latest.json matches the recorded digest")


def summarize_decisions(decisions: list[Decision]) -> dict[str, int]:
    effective = latest(decisions).values()
    return dict(Counter(d.verdict.value for d in effective))
