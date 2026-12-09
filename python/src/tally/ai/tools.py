"""Read-only data tools for questions about the bank data.

Both question-answering paths use these: the model calls them through tool use, and the
offline answerer calls them directly. Every tool returns JSON-ready data with money in
integer cents (keys ending ``_cents``) and the IDs that support each figure, so answers
can be validated and cited.

Definitions used by every tool:

- Dates are business-timezone dates (see :class:`tally.models.records.BankTransaction`).
- Only settled transactions are counted, unless ``status`` says otherwise.
- ``direction="out"`` means spend: negative amounts, excluding moves between the
  company's own accounts (card repayments, internal and savings transfers).
  ``direction="in"`` means money received, with the same exclusion.
- A vendor filter matches a counterparty when the normalized names are equal, or the
  counterparty's name starts with the query as whole words ("OpenAI" matches "OpenAI"
  and "OpenAI ChatGPT Team"). If nothing matches that way, a close fuzzy match
  (similarity 90 or more) is used. The names matched are returned.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from zoneinfo import ZoneInfo

from tally.ai.categorize import (
    CATEGORIES,
    SPEND_CATEGORIES,
    Categorized,
    Categorizer,
    all_categories,
)
from tally.ai.provider import ToolSpec
from tally.insights.alerts import NON_SPEND_TYPES, Alert, detect_alerts
from tally.insights.metrics import compute_brief
from tally.models.records import BankTransaction
from tally.reconcile.model import MatchStatus, ReconReport
from tally.reconcile.vendors import normalize_vendor, vendor_similarity
from tally.snapshot import Snapshot

LIST_LIMIT = 20
GROUP_LIMIT = 10
IDS_PER_GROUP = 5
FUZZY_VENDOR_MIN = 90
DIRECTIONS = ("out", "in", "any")
STATUSES = ("settled", "pending", "any")
GROUPS = ("vendor", "category", "month", "type", "none")


class ToolError(ValueError):
    """Bad tool input; the message is returned to the caller as the tool result."""


def _norm(name: str) -> str:
    return normalize_vendor(name) or name.strip().lower()


@dataclass
class QAData:
    """Everything the tools can see: one snapshot, plus an optional report and alerts."""

    snapshot: Snapshot
    tz: ZoneInfo
    report: ReconReport | None = None
    alerts: list[Alert] | None = None
    categorizer: Categorizer | None = None
    spend_categories: tuple[str, ...] = SPEND_CATEGORIES
    # The snapshot as the bank sent it, when ``snapshot`` shows vendors under nicknames:
    # categories are worked out from the bank's own names, so a rule keeps matching after
    # its vendor is renamed.
    categorize_from: Snapshot | None = None
    bank: list[BankTransaction] = field(init=False)
    as_of: dt.date = field(init=False)
    first_date: dt.date = field(init=False)
    categories: dict[str, Categorized] = field(init=False)

    def __post_init__(self) -> None:
        self.bank = sorted(self.snapshot.bank_transactions(self.tz), key=lambda t: (t.date, t.id))
        self.as_of = max(t.date for t in self.bank)
        self.first_date = min(t.date for t in self.bank)
        if self.alerts is None:
            self.alerts = detect_alerts(self.bank, as_of=self.as_of, tz=self.tz)
        source = (
            self.bank
            if self.categorize_from is None
            else self.categorize_from.bank_transactions(self.tz)
        )
        self.categories = (self.categorizer or Categorizer()).categorize(source)

    @property
    def category_names(self) -> tuple[str, ...]:
        return all_categories(self.spend_categories)

    @property
    def vendors(self) -> list[str]:
        return sorted({t.counterparty for t in self.bank})

    def match_vendors(self, query: str) -> list[str]:
        q = _norm(query)
        if not q:
            return []
        exact = [v for v in self.vendors if _norm(v) == q or _norm(v).startswith(q + " ")]
        if exact:
            return exact
        return [v for v in self.vendors if vendor_similarity(query, v) >= FUZZY_VENDOR_MIN]


def _date(value: Any, name: str) -> dt.date | None:
    if value in (None, ""):
        return None
    try:
        return dt.date.fromisoformat(str(value))
    except ValueError:
        raise ToolError(f"{name} must be a date like 2026-10-31, got {value!r}") from None


def _row(data: QAData, t: BankTransaction) -> dict[str, Any]:
    return {
        "id": t.id,
        "date": t.date.isoformat(),
        "counterparty": t.counterparty,
        "amount_cents": t.amount.amount,
        "type": t.transaction_type,
        "status": t.status,
        "category": data.categories[t.id].category,
    }


@dataclass(frozen=True)
class Filters:
    start: dt.date
    end: dt.date
    direction: str
    vendors: list[str] | None
    category: str | None
    transaction_type: str | None
    status: str

    def describe(self) -> dict[str, Any]:
        return {
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "direction": self.direction,
            "vendor_matches": self.vendors,
            "category": self.category,
            "transaction_type": self.transaction_type,
            "status": self.status,
        }


def parse_filters(data: QAData, args: Mapping[str, Any]) -> Filters:
    start = _date(args.get("start"), "start") or data.first_date
    end = _date(args.get("end"), "end") or data.as_of
    if start > end:
        raise ToolError(f"start {start} is after end {end}")
    direction = str(args.get("direction") or "any")
    if direction not in DIRECTIONS:
        raise ToolError(f"direction must be one of {', '.join(DIRECTIONS)}")
    vendors = None
    if args.get("vendor"):
        vendors = data.match_vendors(str(args["vendor"]))
    category = args.get("category") or None
    if category is not None and category not in data.category_names:
        raise ToolError(f"category must be one of: {', '.join(data.category_names)}")
    # Every string echoed back in a tool result must come from the data or a fixed list,
    # never from the model: the validator treats figures inside result strings as facts.
    tx_type = args.get("transaction_type") or None
    types = sorted({t.transaction_type for t in data.bank})
    if tx_type is not None and tx_type not in types:
        raise ToolError(f"transaction_type must be one of: {', '.join(types)}")
    status = str(args.get("status") or "settled")
    if status not in STATUSES:
        raise ToolError(f"status must be one of: {', '.join(STATUSES)}")
    return Filters(start, end, direction, vendors, category, tx_type, status)


def select(data: QAData, f: Filters) -> list[BankTransaction]:
    def keep(t: BankTransaction) -> bool:
        if not (f.start <= t.date <= f.end) or f.status not in ("any", t.status):
            return False
        amount = t.amount.amount
        if f.direction != "any" and (
            t.transaction_type in NON_SPEND_TYPES or (amount < 0) != (f.direction == "out")
        ):
            return False
        if f.vendors is not None and t.counterparty not in f.vendors:
            return False
        if f.category and data.categories[t.id].category != f.category:
            return False
        return not f.transaction_type or t.transaction_type == f.transaction_type

    return [t for t in data.bank if keep(t)]


def search_transactions(data: QAData, args: Mapping[str, Any]) -> dict[str, Any]:
    f = parse_filters(data, args)
    found = select(data, f)
    order = str(args.get("order") or "newest")
    if order == "largest":
        found = sorted(found, key=lambda t: (-abs(t.amount.amount), t.date, t.id))
    elif order == "newest":
        found = sorted(found, key=lambda t: (t.date, t.id), reverse=True)
    else:
        raise ToolError("order must be newest or largest")
    return {
        "filters": f.describe(),
        "count": len(found),
        "total_cents": sum(t.amount.amount for t in found),
        "transactions": [_row(data, t) for t in found[:LIST_LIMIT]],
        "truncated": len(found) > LIST_LIMIT,
    }


def _group_key(data: QAData, t: BankTransaction, by: str) -> str:
    keys: dict[str, Callable[[], str]] = {
        "vendor": lambda: t.counterparty,
        "category": lambda: data.categories[t.id].category,
        "month": lambda: f"{t.date:%Y-%m}",
        "type": lambda: t.transaction_type,
        "none": lambda: "all",
    }
    return keys[by]()


def aggregate(data: QAData, args: Mapping[str, Any]) -> dict[str, Any]:
    f = parse_filters(data, args)
    by = str(args.get("group_by") or "none")
    if by not in GROUPS:
        raise ToolError(f"group_by must be one of {', '.join(GROUPS)}")
    groups: dict[str, list[BankTransaction]] = defaultdict(list)
    found = select(data, f)
    for t in found:
        groups[_group_key(data, t, by)].append(t)
    rows: list[dict[str, Any]] = []
    for key, txns in groups.items():
        total = sum(t.amount.amount for t in txns)
        biggest = sorted(txns, key=lambda t: (-abs(t.amount.amount), t.id))[:IDS_PER_GROUP]
        rows.append({
            "key": key, "total_cents": total, "count": len(txns),
            "average_cents": _toward_zero(total, len(txns)),
            "transaction_ids": [t.id for t in biggest],
        })  # fmt: skip
    if by == "month":
        rows.sort(key=lambda r: r["key"])
    else:
        rows.sort(key=lambda r: (-abs(r["total_cents"]), r["key"]))
    return {
        "filters": f.describe(),
        "group_by": by,
        "count": len(found),
        "total_cents": sum(t.amount.amount for t in found),
        "groups": rows[:GROUP_LIMIT] if by != "month" else rows,
        "groups_truncated": by != "month" and len(rows) > GROUP_LIMIT,
    }


def _toward_zero(total: int, count: int) -> int:
    magnitude = abs(total) // count
    return magnitude if total >= 0 else -magnitude


def balances(data: QAData, args: Mapping[str, Any]) -> dict[str, Any]:
    del args
    facts = compute_brief(data.snapshot, tz=data.tz, as_of=data.as_of)
    credit = [
        {"account_id": a.id, "name": a.account_name or a.account_type,
         "account_type": a.account_type, "balance_cents": a.balance.amount}
        for a in sorted(data.snapshot.accounts, key=lambda a: a.id)
        if a.account_type not in ("checking", "savings")
    ]  # fmt: skip
    return {
        "data_through": data.as_of.isoformat(),
        "balances_as_of": data.snapshot.fetched_at,
        "cash_total_cents": facts.cash_total_cents,
        "cash_accounts": [a.model_dump(mode="json") for a in facts.accounts],
        "other_accounts": credit,
        "net_burn_cents": facts.burn.net_burn_cents,
        "gross_burn_cents": facts.burn.gross_burn_cents,
        "burn_months": facts.burn.months,
        "burn_method": facts.burn.method,
        "runway_months_tenths": facts.runway.months_tenths,
        "runway_method": facts.runway.method,
        "pending_count": facts.pending_count,
        "pending_cents": facts.pending_cents,
    }


def reconciliation_status(data: QAData, args: Mapping[str, Any]) -> dict[str, Any]:
    del args
    report = data.report
    if report is None:
        return {"available": False, "reason": "no reconciliation has been run"}
    review = [
        {"match_id": m.id, "source": s.name, "bank_ids": m.bank_ids, "record_ids": m.record_ids,
         "bank_amount_cents": m.bank_amount, "amount_difference_cents": m.amount_difference,
         "reasons": m.review_reasons}
        for s in report.sources for m in s.matches if m.status is MatchStatus.REVIEW
    ]  # fmt: skip
    bank = [
        {"id": u.bank_id, "source": u.source, "date": u.date.isoformat(),
         "counterparty": u.counterparty, "amount_cents": u.amount, "reason": u.reason.value}
        for s in report.sources for u in s.unmatched_bank
    ]  # fmt: skip
    records = [
        {"record_id": u.record_id, "source": u.source, "date": u.date.isoformat(),
         "vendor": u.vendor, "amount_cents": u.amount, "reason": u.reason.value}
        for s in report.sources for u in s.unmatched_records
    ]  # fmt: skip
    return {
        "available": True,
        "report_digest": report.digest,
        "period_start": report.period.start.isoformat(),
        "period_end": report.period.end.isoformat(),
        "bank_in_period": report.bank.in_period,
        "bank_reconciled": report.bank.reconciled,
        "bank_partial": report.bank.partial,
        "bank_unreconciled": report.bank.unreconciled,
        "needs_review_count": len(review),
        "needs_review": review[:LIST_LIMIT],
        "unmatched_bank_count": len(bank),
        "unmatched_bank": bank[:LIST_LIMIT],
        "unmatched_records_count": len(records),
        "unmatched_records": records[:LIST_LIMIT],
    }


def list_alerts(data: QAData, args: Mapping[str, Any]) -> dict[str, Any]:
    start = _date(args.get("start"), "start") or data.first_date
    end = _date(args.get("end"), "end") or data.as_of
    kind, severity = args.get("type") or None, args.get("severity") or None
    alerts = [
        a for a in data.alerts or []
        if start <= a.date <= end and (kind is None or a.type == kind)
        and (severity is None or a.severity.value == severity)
    ]  # fmt: skip
    rows = [
        {"id": a.id, "type": a.type, "severity": a.severity.value, "date": a.date.isoformat(),
         "vendor": a.vendor, "title": a.title, "explanation": a.explanation,
         "transaction_ids": a.transaction_ids}
        for a in alerts[:LIST_LIMIT]
    ]  # fmt: skip
    return {
        "window": {"start": start.isoformat(), "end": end.isoformat()},
        "count": len(alerts),
        "alerts": rows,
    }


_PERIOD = {
    "start": {"type": "string", "description": "First date, YYYY-MM-DD (default: earliest)"},
    "end": {"type": "string", "description": "Last date, YYYY-MM-DD (default: latest)"},
}
_FILTERS = {
    **_PERIOD,
    "direction": {"type": "string", "enum": list(DIRECTIONS),
                  "description": "out = spend, in = money received, any = both"},
    "vendor": {"type": "string", "description": "Vendor or counterparty name"},
    "category": {"type": "string", "enum": list(CATEGORIES)},
    "transaction_type": {"type": "string", "description": "Rho type, e.g. card_debit"},
    "status": {"type": "string", "enum": list(STATUSES)},
}  # fmt: skip


def _schema(props: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "properties": props, "additionalProperties": False}


TOOLS: dict[str, tuple[ToolSpec, Callable[[QAData, Mapping[str, Any]], dict[str, Any]]]] = {
    "search_transactions": (
        ToolSpec("search_transactions",
                 "List transactions matching filters, with the total and count.",
                 _schema({**_FILTERS, "order": {"type": "string",
                                                "enum": ["newest", "largest"]}})),
        search_transactions,
    ),
    "aggregate": (
        ToolSpec("aggregate", "Sum and count transactions matching filters, optionally grouped "
                 "by vendor, category, month or type. Use this for any total.",
                 _schema({**_FILTERS, "group_by": {"type": "string", "enum": list(GROUPS)}})),
        aggregate,
    ),
    "balances": (
        ToolSpec("balances", "Cash balances, net burn, runway and pending totals.", _schema({})),
        balances,
    ),
    "reconciliation_status": (
        ToolSpec("reconciliation_status", "Latest reconciliation: counts, matches waiting for "
                 "review and unmatched items.", _schema({})),
        reconciliation_status,
    ),
    "list_alerts": (
        ToolSpec("list_alerts", "Unusual-spend alerts (spikes, new vendors, duplicates, "
                 "unusual timing, round numbers, subscription price changes).",
                 _schema({**_PERIOD, "type": {"type": "string"},
                          "severity": {"type": "string", "enum": ["high", "medium", "low"]}})),
        list_alerts,
    ),
}  # fmt: skip
TOOL_SPECS: tuple[ToolSpec, ...] = tuple(spec for spec, _ in TOOLS.values())


def tool_specs(data: QAData) -> tuple[ToolSpec, ...]:
    """The tools, with the category filter listing this workspace's categories."""
    if data.category_names == CATEGORIES:
        return TOOL_SPECS

    def with_categories(spec: ToolSpec) -> ToolSpec:
        props = spec.input_schema.get("properties", {})
        if "category" not in props:
            return spec
        category = {**props["category"], "enum": list(data.category_names)}
        schema = {**spec.input_schema, "properties": {**props, "category": category}}
        return dataclasses.replace(spec, input_schema=schema)

    return tuple(with_categories(s) for s in TOOL_SPECS)


def run_tool(data: QAData, name: str, args: Mapping[str, Any]) -> dict[str, Any]:
    if name not in TOOLS:
        raise ToolError(f"unknown tool {name!r}")
    return TOOLS[name][1](data, args)


def tool_names() -> Sequence[str]:
    return list(TOOLS)
