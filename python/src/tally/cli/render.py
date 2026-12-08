"""Plain-text renderings for CLI output. JSON output never goes through here."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from tally.ai.qa import Answer
from tally.insights.alerts import Alert
from tally.models.money import format_minor_units
from tally.reconcile.model import Match, MatchStatus, ReconReport


def money(cents: int, currency: str = "USD") -> str:
    return format_minor_units(cents, currency)


def report_summary(report: ReconReport) -> dict[str, Any]:
    """The headline numbers of a report, for `demo`, `review` and JSON summaries."""
    return {
        "period": report.period.model_dump(mode="json"),
        "balanced": report.balanced,
        "report_digest": report.digest,
        "bank": report.bank.model_dump(mode="json"),
        "sources": {
            s.name: {
                "matches": s.counts.matches,
                "needs_review": s.counts.by_status.get(MatchStatus.REVIEW.value, 0),
                "unmatched_bank": s.counts.bank_unmatched,
                "unmatched_records": s.counts.records_unmatched,
            }
            for s in report.sources
        },
    }


def summary_text(report: ReconReport) -> str:
    b = report.bank
    lines = [
        f"Period {report.period.start} to {report.period.end}: {b.in_period} bank transactions",
        f"  reconciled {b.reconciled}, partly reconciled {b.partial}, "
        f"unreconciled {b.unreconciled}, not covered {b.not_covered}",
    ]
    for name, s in report_summary(report)["sources"].items():
        lines.append(
            f"  {name}: {s['matches']} matches, {s['needs_review']} need review, "
            f"{s['unmatched_bank']} unmatched bank, {s['unmatched_records']} unmatched records"
        )
    lines.append("  totals balance" if report.balanced else "  TOTALS DO NOT BALANCE")
    return "\n".join(lines)


def match_text(m: Match) -> str:
    head = (
        f"{m.id}  {m.source}  {m.tier.value} {m.shape.value}  confidence "
        f"{m.confidence_bps // 100}%  bank {money(m.bank_amount, m.currency)}"
    )
    detail = (
        f"    amount difference {money(m.amount_difference, m.currency)}, "
        f"{m.date_difference_days} day(s) apart, vendor similarity {m.vendor_similarity}"
    )
    lines = [head, detail]
    lines += [f"    review: {r}" for r in m.review_reasons]
    lines += [f"    why: {e}" for e in m.explanation]
    lines.append(f"    bank: {', '.join(m.bank_ids)}")
    lines.append(f"    records: {', '.join(m.record_ids)}")
    return "\n".join(lines)


def review_text(matches: Sequence[Match], decided: dict[str, int]) -> str:
    if not matches:
        lines = ["No matches are waiting for review."]
    else:
        lines = [f"{len(matches)} match(es) need review:", ""]
        for m in matches:
            lines += [match_text(m), ""]
        lines.append(
            "Accept with `tally review accept <id>`, reject with `tally review reject <id>`."
        )
    if decided:
        parts = ", ".join(f"{n} {verdict}ed" for verdict, n in sorted(decided.items()))
        lines.append(f"Decisions recorded so far: {parts}.")
    return "\n".join(lines)


def alerts_text(alerts: Sequence[Alert], total: int) -> str:
    if not alerts:
        return "No alerts."
    lines = [f"{total} alert(s)" + (f", showing {len(alerts)}" if total > len(alerts) else "")]
    for a in alerts:
        lines += [
            "",
            f"[{a.severity.value}] {a.date}  {a.title}  ({a.id})",
            f"    {a.explanation}",
            f"    transactions: {', '.join(a.transaction_ids)}",
        ]
    return "\n".join(lines)


def answer_text(answer: Answer) -> str:
    source = {
        "llm": f"{answer.provider} ({answer.model})",
        "llm_retry": f"{answer.provider} ({answer.model}), after one correction",
        "offline": "offline answerer",
    }[answer.source]
    lines = [answer.text, "", f"Answered by: {source}; prompt {answer.prompt}"]
    if answer.fallback_reason:
        lines.append(f"Note: {answer.fallback_reason}")
    return "\n".join(lines)
