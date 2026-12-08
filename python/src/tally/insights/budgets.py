"""Monthly spending limits by category, and how this month is tracking against them.

Limits live in ``.tally/budgets.yaml``, written by hand or from the dashboard::

    version: 1
    budgets:
      Software: "45000.00"     # per month, in the workspace currency
      Travel: "12,500"

Spend in a month is the sum of outflows (settled or pending, not transfers or other
money movements) in the workspace currency whose category is that budget's category.
Refunds are categorized separately and are not netted against a budget.

For the month that contains the latest transaction, the projection is the spend so far
plus the category's average daily spend over the three previous full months for the
days that remain. A budget is ``over`` once spend passes the limit, ``at_risk`` when the
projection passes it, and ``on_track`` otherwise. ``expected_cents`` is where spend
would be today at an even pace through the month. A month before that one is complete,
so its projection is its spend.
"""

from __future__ import annotations

import calendar
import datetime as dt
from collections import defaultdict
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

from tally.ai.categorize import SPEND_CATEGORIES
from tally.ai.tools import QAData
from tally.insights.alerts import NON_SPEND_TYPES
from tally.insights.metrics import VendorSpend
from tally.models.money import MoneyParseError, minor_units, parse_minor_units
from tally.models.records import BankTransaction

if TYPE_CHECKING:
    from tally.workspace import Workspace

BUDGETS_SCHEMA_VERSION = "1.0"
BUDGETS_FILE = "budgets.yaml"
AVERAGE_MONTHS = 3
MONTHS_LISTED = 12
TOP_VENDORS = 3
SUGGEST_STEP_MAJOR = 100
MAX_LIMIT_CENTS = 10**13


class BudgetError(ValueError):
    """budgets.yaml is invalid, or a limit cannot be set."""


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class CategoryBudget(_Frozen):
    category: str
    limit_cents: int | None = Field(description="Null for a category with no budget")
    spent_cents: int = Field(description="Positive")
    remaining_cents: int | None = Field(description="Negative once over")
    used_bps: int | None = Field(description="Spend as basis points of the limit")
    expected_cents: int | None = Field(description="Spend by now at an even pace")
    projected_cents: int = Field(description="Expected month-end spend")
    status: str = Field(description="over, at_risk, on_track or unbudgeted")
    average_cents: int = Field(description="Average of the three previous full months")
    suggested_cents: int = Field(description="The average rounded up to a whole $100")
    transaction_count: int
    top_vendors: list[VendorSpend]


class BudgetsFacts(_Frozen):
    schema_version: str = BUDGETS_SCHEMA_VERSION
    currency: str
    as_of: dt.date
    month: str = Field(description="YYYY-MM")
    month_start: dt.date
    month_end: dt.date
    days_in_month: int
    days_elapsed: int
    complete: bool = Field(description="False for the month of the latest transaction")
    months: list[str] = Field(description="Months that can be shown, newest first")
    limit_cents: int = Field(description="Sum of the limits")
    budgeted_spent_cents: int = Field(description="Spend in categories with a budget")
    total_spent_cents: int = Field(description="Spend in all categories")
    over_count: int
    at_risk_count: int
    budgets: list[CategoryBudget] = Field(description="Most used first")
    unbudgeted: list[CategoryBudget] = Field(description="Largest spend first")


# -- the file -------------------------------------------------------------------------


def _format_major(cents: int, currency: str) -> str:
    return str(Decimal(cents).scaleb(-minor_units(currency)))


def load_budgets(path: Path, currency: str,
                 categories: Sequence[str] = SPEND_CATEGORIES) -> dict[str, int]:  # fmt: skip
    """Limits in minor units by category; empty when the file does not exist."""
    if not path.exists():
        return {}
    try:
        body: Any = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise BudgetError(f"{path}: not valid YAML ({exc})") from None
    if not isinstance(body, dict) or not isinstance(body.get("budgets") or {}, dict):
        raise BudgetError(f"{path}: expected `budgets:` mapping category to a monthly amount")
    limits = {}
    for category, value in (body.get("budgets") or {}).items():
        limits[str(category)] = _parse_limit(str(category), value, currency, path, categories)
    return limits


def _parse_limit(category: str, value: object, currency: str, where: Path | str,
                 categories: Sequence[str]) -> int:  # fmt: skip
    if category not in categories:
        raise BudgetError(f"{where}: {category!r} is not a spending category; use one of: "
                          f"{', '.join(categories)}")  # fmt: skip
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise BudgetError(f"{where}: {category}: the limit must be an amount like 2500.00")
    try:
        cents = parse_minor_units(str(value), currency)
    except MoneyParseError as exc:
        raise BudgetError(f"{where}: {category}: {exc}") from None
    validate_limit(category, cents, categories)
    return cents


def validate_limit(category: str, cents: int,
                   categories: Sequence[str] = SPEND_CATEGORIES) -> None:  # fmt: skip
    if category not in categories:
        raise BudgetError(f"{category!r} is not a spending category")
    if not 0 < cents < MAX_LIMIT_CENTS:
        raise BudgetError(f"{category}: the monthly limit must be more than zero")


def render_budgets(limits: dict[str, int], currency: str,
                   categories: Sequence[str] = SPEND_CATEGORIES) -> str:  # fmt: skip
    order = [*categories, *sorted(c for c in limits if c not in categories)]
    ordered = {c: _format_major(limits[c], currency) for c in order if c in limits}
    return (
        f"# Monthly spending limits by category, in {currency}. Edit here or on the "
        "dashboard's Budgets page.\n"
        + yaml.safe_dump({"version": 1, "budgets": ordered}, sort_keys=False)
    )


def budget_categories(path: Path) -> list[str]:
    """Category names in the file, unvalidated."""
    if not path.exists():
        return []
    try:
        body: Any = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError:
        return []
    budgets = body.get("budgets") if isinstance(body, dict) else None
    return [str(k) for k in budgets] if isinstance(budgets, dict) else []


# -- the numbers ----------------------------------------------------------------------


def _month_bounds(month: str) -> tuple[dt.date, dt.date]:
    start = dt.date.fromisoformat(month + "-01")
    return start, start.replace(day=calendar.monthrange(start.year, start.month)[1])


def _shift(month_start: dt.date, back: int) -> dt.date:
    index = month_start.year * 12 + month_start.month - 1 - back
    return dt.date(index // 12, index % 12 + 1, 1)


def _key(day: dt.date) -> str:
    return f"{day.year:04d}-{day.month:02d}"


def spending(data: QAData, currency: str) -> list[BankTransaction]:
    """Outflows that count against a budget."""
    return [
        t
        for t in data.bank
        if t.status in ("settled", "pending")
        and t.amount.amount < 0
        and t.amount.currency == currency
        and t.transaction_type not in NON_SPEND_TYPES
        and data.categories[t.id].category in data.spend_categories
    ]


def _vendors(txns: list[BankTransaction]) -> list[VendorSpend]:
    groups: dict[str, list[BankTransaction]] = defaultdict(list)
    for t in txns:
        groups[t.counterparty].append(t)
    ranked = sorted(groups.items(), key=lambda kv: (sum(t.amount.amount for t in kv[1]), kv[0]))
    return [VendorSpend(vendor=v, amount_cents=-sum(t.amount.amount for t in ts), count=len(ts),
                        transaction_ids=sorted(t.id for t in ts))
            for v, ts in ranked[:TOP_VENDORS]]  # fmt: skip


def _round_up(cents: int, currency: str) -> int:
    step = SUGGEST_STEP_MAJOR * int(10 ** minor_units(currency))
    return -(-cents // step) * step


def available_months(data: QAData) -> list[str]:
    last = data.as_of.replace(day=1)
    first = data.first_date.replace(day=1)
    months = []
    for back in range(MONTHS_LISTED):
        start = _shift(last, back)
        if start < first:
            break
        months.append(_key(start))
    return months


def compute_budgets(data: QAData, limits: dict[str, int], currency: str,
                    month: str | None = None) -> BudgetsFacts:  # fmt: skip
    months = available_months(data)
    month = month or months[0]
    if month not in months:
        raise BudgetError(f"month must be one of: {', '.join(months)}")
    start, end = _month_bounds(month)
    complete = month != months[0]
    days = end.day
    elapsed = days if complete else data.as_of.day

    spend = spending(data, currency)
    this_month: dict[str, list[BankTransaction]] = defaultdict(list)
    history: dict[str, int] = defaultdict(int)
    history_start = _shift(start, AVERAGE_MONTHS)
    for t in spend:
        category = data.categories[t.id].category
        if start <= t.date <= end:
            this_month[category].append(t)
        elif history_start <= t.date < start:
            history[category] -= t.amount.amount
    # Average over the previous months the data covers, at most three.
    covered = sum(1 for back in range(1, AVERAGE_MONTHS + 1)
                  if _shift(start, back) >= data.first_date.replace(day=1))  # fmt: skip
    history_days = (start - max(history_start, data.first_date.replace(day=1))).days

    rows: list[CategoryBudget] = []
    for category in data.spend_categories:
        txns = this_month.get(category, [])
        limit = limits.get(category)
        if not txns and not history.get(category) and limit is None:
            continue
        spent = -sum(t.amount.amount for t in txns)
        past = history.get(category, 0)
        average = past // covered if covered else 0
        if complete:
            projected = spent
        elif history_days:
            projected = spent + past * (days - elapsed) // history_days
        else:
            projected = spent * days // elapsed
        status, remaining, used, expected = "unbudgeted", None, None, None
        if limit is not None:
            remaining = limit - spent
            used = spent * 10000 // limit
            expected = limit * elapsed // days
            status = "over" if spent > limit else "at_risk" if projected > limit else "on_track"
        rows.append(CategoryBudget(
            category=category, limit_cents=limit, spent_cents=spent, remaining_cents=remaining,
            used_bps=used, expected_cents=expected, projected_cents=projected, status=status,
            average_cents=average, suggested_cents=_round_up(average or spent, currency),
            transaction_count=len(txns), top_vendors=_vendors(txns),
        ))  # fmt: skip

    budgets = sorted((r for r in rows if r.limit_cents is not None),
                     key=lambda r: (-(r.used_bps or 0), r.category))  # fmt: skip
    unbudgeted = sorted((r for r in rows if r.limit_cents is None),
                        key=lambda r: (-r.spent_cents, -r.average_cents, r.category))  # fmt: skip
    return BudgetsFacts(
        currency=currency,
        as_of=data.as_of,
        month=month,
        month_start=start,
        month_end=end,
        days_in_month=days,
        days_elapsed=elapsed,
        complete=complete,
        months=months,
        limit_cents=sum(r.limit_cents or 0 for r in budgets),
        budgeted_spent_cents=sum(r.spent_cents for r in budgets),
        total_spent_cents=sum(r.spent_cents for r in rows),
        over_count=sum(1 for r in budgets if r.status == "over"),
        at_risk_count=sum(1 for r in budgets if r.status == "at_risk"),
        budgets=budgets,
        unbudgeted=unbudgeted,
    )


def set_budget(ws: Workspace, category: str, cents: int | None, currency: str,
               categories: Sequence[str] = SPEND_CATEGORIES) -> int | None:  # fmt: skip
    """Set (or with None remove) a category's limit; returns the previous limit.

    Writes ``.tally/budgets.yaml`` and records the change in the audit log. Nothing
    outside the workspace changes.
    """
    path = ws.dir / BUDGETS_FILE
    # Read without validating categories, so a limit left on a category that was since
    # removed can still be removed.
    limits = load_budgets(path, currency, [*categories, *budget_categories(path)])
    if cents is None:
        if category not in limits and category not in categories:
            raise BudgetError(f"{category!r} is not a spending category")
        previous = limits.pop(category, None)
    else:
        validate_limit(category, cents, categories)
        previous = limits.get(category)
        limits[category] = cents
    tmp = path.with_suffix(".yaml.tmp")
    tmp.write_text(render_budgets(limits, currency, categories), encoding="utf-8")
    tmp.replace(path)
    ws.audit.append("budget_set", {"category": category, "monthly_cents": cents,
                                   "previous_cents": previous, "currency": currency})  # fmt: skip
    return previous
