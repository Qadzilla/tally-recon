"""Assemble per-source outcomes into a balanced, versioned report; render it as text."""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from collections.abc import Sequence

from tally.models.money import format_minor_units
from tally.models.records import BankTransaction
from tally.reconcile.config import MatchConfig, coverage_for
from tally.reconcile.engine import (
    Classifier,
    Constraints,
    SourceInput,
    _Outcome,
    default_classifier,
    match_source,
)
from tally.reconcile.model import (
    BankCoverage,
    BankSummary,
    CurrencyTotals,
    MatchStatus,
    Period,
    ReconReport,
    SourceCounts,
    SourceResult,
)


class ReconcileError(RuntimeError):
    """An internal invariant failed (for example, totals that do not balance)."""


def _totals(source: SourceInput, out: _Outcome) -> list[CurrencyTotals]:
    sums: dict[str, Counter[str]] = defaultdict(Counter)
    for b in out.covered:
        sums[b.amount.currency]["bank_covered"] += b.amount.amount
    for r in source.records:
        sums[r.amount.currency]["records_total"] += r.amount.amount
    for m in out.matches:
        sums[m.currency]["bank_matched"] += m.bank_amount
        sums[m.currency]["records_matched"] += m.record_amount
        sums[m.currency]["matched_difference"] += m.amount_difference
    for ub in out.unmatched_bank:
        sums[ub.currency]["bank_unmatched"] += ub.amount
    for ur in out.unmatched_records:
        sums[ur.currency]["records_unmatched"] += ur.amount
    result = []
    for currency in sorted(sums):
        s = sums[currency]
        balanced = (
            s["bank_covered"] == s["bank_matched"] + s["bank_unmatched"]
            and s["records_total"] == s["records_matched"] + s["records_unmatched"]
            and s["matched_difference"] == s["bank_matched"] - s["records_matched"]
            and s["bank_covered"]
            == s["records_total"]
            - s["records_unmatched"]
            + s["matched_difference"]
            + s["bank_unmatched"]
        )
        result.append(
            CurrencyTotals(
                currency=currency,
                bank_covered=s["bank_covered"],
                bank_matched=s["bank_matched"],
                bank_unmatched=s["bank_unmatched"],
                records_total=s["records_total"],
                records_matched=s["records_matched"],
                records_unmatched=s["records_unmatched"],
                matched_difference=s["matched_difference"],
                balanced=balanced,
            )
        )
    return result


def _counts(source: SourceInput, out: _Outcome) -> SourceCounts:
    matched_bank = sum(len(m.bank_ids) for m in out.matches)
    matched_recs = sum(len(m.record_ids) for m in out.matches)
    counts = SourceCounts(
        bank_covered=len(out.covered),
        bank_matched=matched_bank,
        bank_unmatched=len(out.unmatched_bank),
        bank_out_of_coverage=out.out_of_coverage,
        records=len(source.records),
        records_matched=matched_recs,
        records_unmatched=len(out.unmatched_records),
        matches=len(out.matches),
        by_tier=dict(sorted(Counter(m.tier.value for m in out.matches).items())),
        by_shape=dict(sorted(Counter(m.shape.value for m in out.matches).items())),
        by_status=dict(sorted(Counter(m.status.value for m in out.matches).items())),
    )
    if counts.bank_covered != counts.bank_matched + counts.bank_unmatched:
        raise ReconcileError(f"{source.name}: bank transactions not accounted for exactly once")
    if counts.records != counts.records_matched + counts.records_unmatched:
        raise ReconcileError(f"{source.name}: records not accounted for exactly once")
    return counts


def report_digest(report: ReconReport) -> str:
    body = report.model_copy(update={"digest": ""}).model_dump(mode="json")
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def reconcile(
    bank: Sequence[BankTransaction],
    sources: Sequence[SourceInput],
    *,
    period: Period,
    timezone: str,
    config: MatchConfig | None = None,
    constraints: Constraints | None = None,
    classify: Classifier = default_classifier,
) -> ReconReport:
    """Reconcile every source against the bank transactions in ``period``."""
    cfg = config or MatchConfig()
    cons = constraints or Constraints()
    names = [s.name for s in sources]
    if len(set(names)) != len(names):
        raise ValueError(f"source names must be unique: {names}")
    in_period = [b for b in bank if period.contains(b.date)]
    scoped = [b for b in in_period if b.status in cfg.bank_statuses]
    excluded = Counter(b.status for b in in_period if b.status not in cfg.bank_statuses)

    results = []
    owners: dict[str, dict[str, str | None]] = {b.id: {} for b in scoped}
    for source in sorted(sources, key=lambda s: s.name):
        out = match_source(source, scoped, period=period, config=cfg, constraints=cons,
                           classify=classify)  # fmt: skip
        for b in out.covered:
            owners[b.id][source.name] = None
        for m in out.matches:
            for bid in m.bank_ids:
                owners[bid][source.name] = m.id
        results.append(
            SourceResult(
                name=source.name,
                kind=source.kind,
                fingerprint=source.fingerprint,
                coverage=list(coverage_for(source.kind, source.coverage)),
                counts=_counts(source, out),
                totals=_totals(source, out),
                matches=out.matches,
                unmatched_bank=out.unmatched_bank,
                unmatched_records=out.unmatched_records,
            )
        )

    coverage = []
    status_counts: Counter[str] = Counter()
    for bid in sorted(owners):
        per_source = dict(sorted(owners[bid].items()))
        if not per_source:
            status = "not_covered"
        elif all(per_source.values()):
            status = "reconciled"
        elif any(per_source.values()):
            status = "partial"
        else:
            status = "unreconciled"
        status_counts[status] += 1
        if per_source:
            coverage.append(BankCoverage(bank_id=bid, sources=per_source, status=status))

    balanced = all(t.balanced for r in results for t in r.totals)
    report = ReconReport(
        period=period,
        timezone=timezone,
        config=cfg.model_dump(mode="json"),
        bank=BankSummary(
            in_period=len(in_period),
            reconciled_statuses=list(cfg.bank_statuses),
            excluded_by_status=dict(sorted(excluded.items())),
            reconciled=status_counts["reconciled"],
            partial=status_counts["partial"],
            unreconciled=status_counts["unreconciled"],
            not_covered=status_counts["not_covered"],
        ),
        sources=results,
        bank_coverage=coverage,
        balanced=balanced,
    )
    if not balanced:
        raise ReconcileError("report totals do not balance; this is a bug in the matcher")
    return report.model_copy(update={"digest": report_digest(report)})


# -- text rendering ------------------------------------------------------------------


def _m(amount: int, currency: str) -> str:
    return format_minor_units(amount, currency)


def render_text(report: ReconReport, *, limit: int = 15) -> str:
    """Human-readable summary. ``limit`` caps each list of unmatched items."""
    lines = [
        f"Reconciliation {report.period.start} to {report.period.end} ({report.timezone})",
        "",
        f"Bank transactions in period: {report.bank.in_period}"
        + (
            "  (not reconciled: "
            + ", ".join(f"{n} {s}" for s, n in report.bank.excluded_by_status.items())
            + ")"
            if report.bank.excluded_by_status
            else ""
        ),
        f"  reconciled in every covering source: {report.bank.reconciled}",
        f"  partly reconciled: {report.bank.partial}",
        f"  unreconciled: {report.bank.unreconciled}",
        f"  not covered by any source: {report.bank.not_covered}",
    ]
    for src in report.sources:
        c = src.counts
        lines += [
            "",
            f"== {src.name} ({src.kind}) ==",
            f"Bank covered {c.bank_covered}: matched {c.bank_matched}, unmatched "
            f"{c.bank_unmatched}  (outside coverage: {c.bank_out_of_coverage})",
            f"Records {c.records}: matched {c.records_matched}, unmatched {c.records_unmatched}",
            "Matches by tier: " + ", ".join(f"{k} {v}" for k, v in c.by_tier.items()),
            "Matches by status: " + ", ".join(f"{k} {v}" for k, v in c.by_status.items()),
        ]
        for t in src.totals:
            cur = t.currency
            lines += [
                f"Totals ({cur}), each line added to the one above:",
                f"  records                   {_m(t.records_total, cur):>18}",
                f"  remove unmatched records  {_m(-t.records_unmatched, cur):>18}",
                f"  add match differences     {_m(t.matched_difference, cur):>18}",
                f"  add unmatched bank        {_m(t.bank_unmatched, cur):>18}",
                f"  = bank covered            {_m(t.bank_covered, cur):>18}  "
                + ("balanced" if t.balanced else "NOT BALANCED"),
            ]
        review = [m for m in src.matches if m.status is MatchStatus.REVIEW]
        if review:
            lines.append(f"Needs review: {len(review)} match(es); run `tally review list`")
        if src.unmatched_bank:
            lines.append(f"Unmatched bank transactions ({len(src.unmatched_bank)}):")
            for ub in src.unmatched_bank[:limit]:
                lines.append(
                    f"  {ub.date}  {_m(ub.amount, ub.currency):>14}  {ub.counterparty[:28]:<28}"
                    f"  {ub.reason.value}: {ub.detail}  [{ub.bank_id}]"
                )
            if len(src.unmatched_bank) > limit:
                lines.append(f"  ... {len(src.unmatched_bank) - limit} more (use --json)")
        if src.unmatched_records:
            lines.append(f"Unmatched records ({len(src.unmatched_records)}):")
            for ur in src.unmatched_records[:limit]:
                lines.append(
                    f"  {ur.date}  {_m(ur.amount, ur.currency):>14}  {ur.vendor[:28]:<28}"
                    f"  {ur.reason.value}: {ur.detail}  [{ur.record_id}, row {ur.row}]"
                )
            if len(src.unmatched_records) > limit:
                lines.append(f"  ... {len(src.unmatched_records) - limit} more (use --json)")
    lines += ["", f"Report digest: {report.digest}"]
    return "\n".join(lines) + "\n"


def to_json(report: ReconReport) -> str:
    return json.dumps(report.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n"
