"""The weekly founder brief: facts from code, summary from the model (or the template).

:func:`render_brief` returns Markdown and a JSON document. Only the short summary section
is written by a model; tables, totals and method notes are rendered here from
:class:`tally.insights.metrics.BriefFacts`. Comparisons the summary may mention (this
week against last week and against the 8-week average) are computed here, in integer
basis points, and handed to the model as facts.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from tally.ai.phrase import Phrased, phrase
from tally.ai.prompt import load_prompt
from tally.ai.provider import LLMProvider, register_template
from tally.insights.metrics import ALERT_DAYS, BURN_MONTHS, TOP_N, BriefFacts
from tally.models.money import format_minor_units

BRIEF_OUTPUT_VERSION = "1.0"
WEEKS_AVERAGED = 8
DAYS_IN_WEEK = 7


def change_bps(current: int, base: int) -> int | None:
    """Change from ``base`` to ``current`` in basis points, rounded toward zero."""
    if base == 0:
        return None
    diff = (current - base) * 10_000
    magnitude = abs(diff) // abs(base)
    return magnitude if diff >= 0 else -magnitude


def pct_text(bps: int) -> str:
    """One-decimal percentage of a magnitude, rounded half up: 3567 -> '35.7%'."""
    tenths = (abs(bps) + 5) // 10
    return f"{tenths // 10}.{tenths % 10}%"


def money(cents: int, currency: str = "USD") -> str:
    return format_minor_units(cents, currency)


def brief_payload(facts: BriefFacts) -> dict[str, Any]:
    """The JSON the summary is written from: the facts plus precomputed comparisons."""
    out_this = -facts.this_week.outflow_cents
    payload = facts.model_dump(mode="json")
    payload["comparisons"] = {
        "outflow_vs_previous_week_bps": change_bps(out_this, -facts.previous_week.outflow_cents),
        "outflow_vs_average_week_bps": change_bps(out_this, -facts.average_week.outflow_cents),
        "inflow_vs_previous_week_bps": change_bps(
            facts.this_week.inflow_cents, facts.previous_week.inflow_cents
        ),
    }
    payload["counts"] = {
        "accounts": len(facts.accounts),
        "alerts": len(facts.alerts),
        "high_alerts": sum(1 for a in facts.alerts if a.severity == "high"),
        "new_vendors": len(facts.new_vendors),
    }
    payload["windows"] = {
        "days_in_week": DAYS_IN_WEEK,
        "weeks_averaged": WEEKS_AVERAGED,
        "burn_months": BURN_MONTHS,
        "alert_days": ALERT_DAYS,
        "top_n": TOP_N,
    }
    cur = facts.currency
    payload["display"] = {
        "cash_total": money(facts.cash_total_cents, cur),
        "net_burn_per_month": money(facts.burn.net_burn_cents, cur),
        "gross_burn_per_month": money(facts.burn.gross_burn_cents, cur),
        "runway_months": _runway_text(facts),
        "this_week_in": money(facts.this_week.inflow_cents, cur),
        "this_week_out": money(-facts.this_week.outflow_cents, cur),
        "this_week_net": money(facts.this_week.net_cents, cur),
        "previous_week_out": money(-facts.previous_week.outflow_cents, cur),
        "average_week_out": money(-facts.average_week.outflow_cents, cur),
        "pending_total": money(facts.pending_cents, cur),
    }
    return payload


_DERIVED = frozenset({"comparisons", "counts", "windows", "display"})


def _runway_text(facts: BriefFacts) -> str | None:
    tenths = facts.runway.months_tenths
    return None if tenths is None else f"{tenths // 10}.{tenths % 10} months"


def _up_down(bps: int) -> str:
    return f"{'up' if bps >= 0 else 'down'} {pct_text(bps)}"


@register_template("brief")
def summary_template(payload: Mapping[str, Any]) -> str:
    """Deterministic summary bullets; the offline mode and the fallback both use this."""
    f = BriefFacts.model_validate({k: v for k, v in payload.items() if k not in _DERIVED})
    d, c, n, cur = payload["display"], payload["comparisons"], payload["counts"], f.currency
    bullets = [
        f"Cash on hand is {d['cash_total']} across {n['accounts']} checking and savings "
        f"accounts, as of {f.cash_as_of[:10]}."
    ]
    months = f"{f.burn.months[0]} to {f.burn.months[-1]}"
    if f.runway.months_tenths is None:
        bullets.append(
            f"Operating flows were net positive over {months}, so burn does not limit runway."
        )
    else:
        bullets.append(
            f"Net burn averaged {d['net_burn_per_month']} a month over {months}; at that "
            f"rate runway is {d['runway_months']}."
        )
    bullets.append(
        f"This week ({f.week_start} to {f.week_end}) money out was {d['this_week_out']} and "
        f"money in was {d['this_week_in']}, a net of {d['this_week_net']} over "
        f"{f.this_week.count} transactions."
    )
    vs_avg, vs_prev = c["outflow_vs_average_week_bps"], c["outflow_vs_previous_week_bps"]
    if vs_avg is not None and vs_prev is not None:
        bullets.append(
            f"Money out was {_up_down(vs_avg)} on the average of the previous "
            f"{WEEKS_AVERAGED} weeks ({d['average_week_out']}) and {_up_down(vs_prev)} on "
            f"the previous week ({d['previous_week_out']})."
        )
    if f.top_outflows:
        top = f.top_outflows[0]
        bullets.append(
            f"The largest payment was {money(-top.amount_cents, cur)} to {top.counterparty} "
            f"on {top.date} [{top.transaction_id}]."
        )
    if f.new_vendors:
        names = ", ".join(
            f"{v.vendor} ({money(-v.amount_cents, cur)})" for v in f.new_vendors[:TOP_N]
        )
        bullets.append(f"New vendors this week: {names}.")
    if f.alerts:
        high = [a for a in f.alerts if a.severity == "high"]
        lead = high[0] if high else f.alerts[0]
        bullets.append(
            f"{n['alerts']} alerts in the last {ALERT_DAYS} days ({n['high_alerts']} high "
            f"severity); the first to look at: {lead.title} [{lead.id}]."
        )
    if f.reconciliation:
        r = f.reconciliation
        bullets.append(
            f"Reconciliation for {r.period_start} to {r.period_end}: {r.bank_reconciled} bank "
            f"transactions reconciled, {r.needs_review} matches waiting for review, "
            f"{r.unmatched_bank} bank and {r.unmatched_records} book items unmatched."
        )
    return "\n".join(f"- {b}" for b in bullets)


@dataclass(frozen=True)
class Brief:
    facts: BriefFacts
    payload: dict[str, Any]
    summary: Phrased
    markdown: str

    def to_json(self) -> str:
        doc = {
            "schema_version": BRIEF_OUTPUT_VERSION,
            "facts": self.facts.model_dump(mode="json"),
            "comparisons": self.payload["comparisons"],
            "summary": self.summary.text,
            "summary_meta": self.summary.meta(),
            "markdown": self.markdown,
        }
        return json.dumps(doc, indent=2, sort_keys=True) + "\n"


def _table(header: list[str], rows: list[list[str]]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |", "|" + " --- |" * len(header)]
    lines += ["| " + " | ".join(r) + " |" for r in rows]
    return lines


def render_markdown(facts: BriefFacts, summary: Phrased) -> str:
    cur = facts.currency
    lines = [
        f"# Weekly brief: {facts.business_name}",
        "",
        f"Week of {facts.week_start} to {facts.week_end}. Built on the public Rho API; every "
        "figure below is computed by Tally from the bank data.",
        "",
        "## Summary",
        "",
        summary.text,
        "",
        "## Cash",
        "",
    ]
    rows = [[a.name, a.account_type, money(a.balance_cents, cur)] for a in facts.accounts]
    rows.append(["**Total**", "", f"**{money(facts.cash_total_cents, cur)}**"])
    lines += _table(["Account", "Type", "Balance"], rows)
    weeks = (facts.this_week, facts.previous_week, facts.average_week)
    lines += ["", "## Operating flows", ""]
    lines += _table(
        ["", "This week", "Previous week", f"{WEEKS_AVERAGED}-week average"],
        [
            ["Money in", *(money(w.inflow_cents, cur) for w in weeks)],
            ["Money out", *(money(w.outflow_cents, cur) for w in weeks)],
            ["Net", *(money(w.net_cents, cur) for w in weeks)],
            ["Transactions", *(str(w.count) for w in weeks)],
        ],
    )
    if facts.top_outflows:
        lines += ["", "## Largest outflows this week", ""]
        lines += _table(
            ["Date", "Counterparty", "Amount", "Transaction"],
            [[str(t.date), t.counterparty, money(t.amount_cents, cur), f"`{t.transaction_id}`"]
             for t in facts.top_outflows],
        )  # fmt: skip
    if facts.alerts:
        lines += ["", f"## Alerts in the last {ALERT_DAYS} days", ""]
        lines += _table(
            ["Date", "Severity", "Alert", "ID"],
            [[str(a.date), a.severity, a.title, f"`{a.id}`"] for a in facts.alerts],
        )
    runway = _runway_text(facts) or "not limited by burn"
    lines += [
        "",
        "## Method",
        "",
        "- Cash: the sum of checking and savings balances when the data was fetched "
        f"({facts.cash_as_of}). Credit and rewards accounts are not cash.",
        f"- Net burn ({money(facts.burn.net_burn_cents, cur)} a month): {facts.burn.method}",
        f"- Runway ({runway}): {facts.runway.method}",
        f"- Pending: {facts.pending_count} pending transactions totalling "
        f"{money(facts.pending_cents, cur)} are not included in the flows above.",
        f"- Summary: written by {_writer(summary)} from the facts above and checked by "
        "Tally's figure validator.",
    ]
    return "\n".join(lines) + "\n"


def _writer(summary: Phrased) -> str:
    if summary.source == "template":
        why = f"; model output was rejected: {summary.fallback_reason}" if (
            summary.fallback_reason) else ""  # fmt: skip
        return f"the offline template ({summary.prompt}{why})"
    retry = ", after one correction" if summary.source == "llm_retry" else ""
    return f"{summary.model} ({summary.prompt}{retry})"


def render_brief(facts: BriefFacts, provider: LLMProvider) -> Brief:
    prompt = load_prompt("brief")
    payload = brief_payload(facts)
    user = prompt.render(facts_json=json.dumps(payload, indent=1, sort_keys=True))
    summary = phrase(task="brief", prompt=prompt, user_message=user, payload=payload,
                     provider=provider)  # fmt: skip
    return Brief(facts, payload, summary, render_markdown(facts, summary))
