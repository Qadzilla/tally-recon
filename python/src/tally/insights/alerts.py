"""Unusual-spend alerts computed from bank transactions.

Every detector looks at outflows dated inside the alert window and compares each one
only with transactions that happened before it, so an alert never depends on the
future. Each alert carries a severity, the transaction ids involved, integer and string
facts, and an explanation built from those facts.

Detectors and their rules (thresholds are in :class:`AlertConfig`):

- amount_spike: a charge at least 3x the median of the vendor's charges in the previous
  60 days (or of its last 6 charges when there are fewer than 4 in 60 days), and at least
  $200 above that median. High at 5x. A rolling baseline keeps fast-growing usage-based
  vendors from alerting every week.
- new_vendor: the first charge ever from a vendor, at least $1,000. High at $5,000.
- duplicate_charge: the same vendor and amount charged again within 3 days.
- unusual_timing: a charge between 00:00 and 05:00 local time, or on a weekend for a
  vendor whose previous charges (at least 5) were all on weekdays. Medium if both.
- round_number: a payment that is a whole multiple of $1,000 and at least $5,000, to a
  payee whose previous payments were not round. Medium at $25,000.
- subscription_price_change: a vendor charged once a month for 3+ months at one amount
  now charges a different amount (at least 5% different). High at 25%.

A charge is compared only with the vendor's earlier charges in the same currency, and
amounts are written in that currency. Thresholds are in minor units of the charge's
currency and are set for US dollars.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import statistics
from collections import defaultdict
from collections.abc import Callable, Sequence
from enum import StrEnum
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

from tally.models.money import format_minor_units
from tally.models.records import BankTransaction
from tally.reconcile.vendors import normalize_vendor

ALERTS_SCHEMA_VERSION = "1.0"
NON_SPEND_TYPES = frozenset(
    {"internal_transfer", "credit_repayment", "credit_repayment_refund", "savings_deposit",
     "savings_withdrawal", "treasury_deposit", "treasury_withdrawal", "treasury_maturity",
     "treasury_sale", "treasury_market_value_adjustment", "rewards_accrual"}
)  # fmt: skip
NIGHT_END_HOUR = 5
SATURDAY = 5


class Severity(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


SEVERITY_RANK = {Severity.HIGH: 0, Severity.MEDIUM: 1, Severity.LOW: 2}


class AlertConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    window_days: int = Field(default=90, ge=1)
    spike_min_history: int = 4
    spike_lookback_days: int = 60
    spike_fallback_count: int = 6
    spike_ratio_pct: int = 300
    spike_high_ratio_pct: int = 500
    spike_min_excess_cents: int = 20000
    new_vendor_min_cents: int = 100000
    new_vendor_high_cents: int = 500000
    duplicate_max_days: int = 3
    duplicate_min_cents: int = 1000
    timing_min_history: int = 5
    round_unit_cents: int = 100000
    round_min_cents: int = 500000
    round_medium_cents: int = 2500000
    price_min_months: int = 3
    price_min_change_bps: int = 500
    price_high_change_bps: int = 2500


class Alert(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    type: str
    severity: Severity
    date: dt.date
    vendor: str
    transaction_ids: list[str]
    title: str
    explanation: str
    facts: dict[str, int | str]


def _money(minor: int, t: BankTransaction) -> str:
    return format_minor_units(minor, t.amount.currency)


def _ratio_text(pct: int) -> str:
    return f"{pct // 100}.{(pct % 100) // 10}x"


def alert_id(kind: str, ids: Sequence[str]) -> str:
    key = f"{kind}|{','.join(sorted(ids))}"
    return "a_" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


class AlertContext:
    """Outflows grouped by vendor, in time order, plus the alert window."""

    def __init__(
        self,
        transactions: Sequence[BankTransaction],
        *,
        as_of: dt.date,
        tz: ZoneInfo,
        config: AlertConfig,
    ) -> None:
        self.config = config
        self.tz = tz
        self.as_of = as_of
        self.start = as_of - dt.timedelta(days=config.window_days - 1)
        spend = [
            t
            for t in transactions
            if t.status in ("settled", "pending")
            and t.amount.amount < 0
            and t.transaction_type not in NON_SPEND_TYPES
            and t.date <= as_of
        ]
        self.outflows = sorted(spend, key=lambda t: (t.initiated_at, t.id))
        self.by_vendor: dict[str, list[BankTransaction]] = defaultdict(list)
        for t in self.outflows:
            self.by_vendor[normalize_vendor(t.counterparty) or t.counterparty].append(t)

    def in_window(self, t: BankTransaction) -> bool:
        return self.start <= t.date <= self.as_of

    def history(self, vendor: str, t: BankTransaction) -> list[BankTransaction]:
        """The vendor's outflows in ``t``'s currency strictly before ``t``."""
        return [
            h
            for h in self.by_vendor[vendor]
            if (h.initiated_at, h.id) < (t.initiated_at, t.id)
            and h.amount.currency == t.amount.currency
        ]

    def make(
        self,
        kind: str,
        severity: Severity,
        txns: Sequence[BankTransaction],
        *,
        title: str,
        explanation: str,
        facts: dict[str, int | str],
    ) -> Alert:
        ids = sorted(t.id for t in txns)
        latest = max(txns, key=lambda t: (t.date, t.id))
        return Alert(
            id=alert_id(kind, ids),
            type=kind,
            severity=severity,
            date=latest.date,
            vendor=latest.counterparty,
            transaction_ids=ids,
            title=title,
            explanation=explanation,
            facts=facts,
        )


Detector = Callable[[AlertContext], list[Alert]]


def detect_spikes(ctx: AlertContext) -> list[Alert]:
    cfg = ctx.config
    out = []
    for vendor, txns in ctx.by_vendor.items():
        for t in txns:
            if not ctx.in_window(t):
                continue
            since = t.date - dt.timedelta(days=cfg.spike_lookback_days)
            history = ctx.history(vendor, t)
            prior = [p for p in history if p.date >= since]
            basis = f"its {len(prior)} charges in the previous {cfg.spike_lookback_days} days"
            if len(prior) < cfg.spike_min_history:
                prior = history[-cfg.spike_fallback_count :]
                basis = f"its last {len(prior)} charges"
            if len(prior) < cfg.spike_min_history:
                continue
            median = statistics.median_low(abs(p.amount.amount) for p in prior)
            amount = abs(t.amount.amount)
            if median <= 0 or amount * 100 < median * cfg.spike_ratio_pct:
                continue
            if amount - median < cfg.spike_min_excess_cents:
                continue
            ratio = amount * 100 // median
            sev = Severity.HIGH if ratio >= cfg.spike_high_ratio_pct else Severity.MEDIUM
            title = (
                f"{t.counterparty}: {_money(amount, t)} is {_ratio_text(ratio)} its usual amount"
            )
            text = (
                f"{t.counterparty} charged {_money(amount, t)} on {t.date}, "
                f"{_ratio_text(ratio)} the median of {basis} ({_money(median, t)})."
            )
            facts: dict[str, int | str] = {
                "amount_cents": amount,
                "median_cents": median,
                "ratio_pct": ratio,
                "history_count": len(prior),
            }
            out.append(ctx.make("amount_spike", sev, [t], title=title, explanation=text,
                                facts=facts))  # fmt: skip
    return out


def detect_new_vendors(ctx: AlertContext) -> list[Alert]:
    cfg = ctx.config
    out = []
    for vendor, txns in ctx.by_vendor.items():
        first = txns[0]
        amount = abs(first.amount.amount)
        if not ctx.in_window(first) or amount < cfg.new_vendor_min_cents:
            continue
        sev = Severity.HIGH if amount >= cfg.new_vendor_high_cents else Severity.MEDIUM
        title = f"New vendor {first.counterparty}: {_money(amount, first)}"
        text = (
            f"First payment ever to {first.counterparty}: {_money(amount, first)} on {first.date}."
        )
        facts: dict[str, int | str] = {"amount_cents": amount, "vendor_key": vendor}
        out.append(ctx.make("new_vendor", sev, [first], title=title, explanation=text,
                            facts=facts))  # fmt: skip
    return out


def detect_duplicates(ctx: AlertContext) -> list[Alert]:
    cfg = ctx.config
    out = []
    for txns in ctx.by_vendor.values():
        for i, t in enumerate(txns):
            if not ctx.in_window(t) or abs(t.amount.amount) < cfg.duplicate_min_cents:
                continue
            for earlier in reversed(txns[:i]):
                gap = (t.date - earlier.date).days
                if gap > cfg.duplicate_max_days:
                    break
                if earlier.amount != t.amount:  # same amount and currency
                    continue
                amount = abs(t.amount.amount)
                title = f"Possible duplicate: {t.counterparty} {_money(amount, t)} twice"
                text = (
                    f"{t.counterparty} charged {_money(amount, t)} on {earlier.date} and again "
                    f"on {t.date} ({gap} day(s) apart)."
                )
                facts: dict[str, int | str] = {"amount_cents": amount, "days_apart": gap}
                out.append(ctx.make("duplicate_charge", Severity.MEDIUM, [earlier, t],
                                    title=title, explanation=text, facts=facts))  # fmt: skip
                break
    return out


def detect_unusual_timing(ctx: AlertContext) -> list[Alert]:
    cfg = ctx.config
    out = []
    for vendor, txns in ctx.by_vendor.items():
        for t in txns:
            if not ctx.in_window(t):
                continue
            local = t.initiated_at.astimezone(ctx.tz)
            night = local.hour < NIGHT_END_HOUR
            prior = ctx.history(vendor, t)
            weekend = (
                local.weekday() >= SATURDAY
                and len(prior) >= cfg.timing_min_history
                and all(p.initiated_at.astimezone(ctx.tz).weekday() < SATURDAY for p in prior)
            )
            if not (night or weekend):
                continue
            reasons = []
            if night:
                reasons.append(f"at {local:%H:%M} local time")
            if weekend:
                reasons.append(
                    f"on a {local:%A}, while its {len(prior)} previous charges were all on weekdays"
                )
            sev = Severity.MEDIUM if night and weekend else Severity.LOW
            amount = abs(t.amount.amount)
            title = f"{t.counterparty} charged at an unusual time"
            text = f"{t.counterparty} charged {_money(amount, t)} " + " and ".join(reasons) + "."
            facts: dict[str, int | str] = {
                "amount_cents": amount,
                "local_time": f"{local:%Y-%m-%d %H:%M}",
                "night": int(night),
                "weekend": int(weekend),
            }
            out.append(ctx.make("unusual_timing", sev, [t], title=title, explanation=text,
                                facts=facts))  # fmt: skip
    return out


def detect_round_numbers(ctx: AlertContext) -> list[Alert]:
    cfg = ctx.config
    out = []
    for vendor, txns in ctx.by_vendor.items():
        for t in txns:
            amount = abs(t.amount.amount)
            if not ctx.in_window(t) or amount < cfg.round_min_cents:
                continue
            if amount % cfg.round_unit_cents:
                continue
            prior = ctx.history(vendor, t)
            if prior and all(abs(p.amount.amount) % cfg.round_unit_cents == 0 for p in prior):
                continue  # this payee is always paid round amounts (rent, retainers)
            sev = Severity.MEDIUM if amount >= cfg.round_medium_cents else Severity.LOW
            title = f"Round-number payment to {t.counterparty}: {_money(amount, t)}"
            history_text = (
                f"{len(prior)} previous payment(s) to this payee were not round amounts"
                if prior
                else "it is the first payment to this payee"
            )
            text = (
                f"{t.counterparty} was paid exactly {_money(amount, t)} on {t.date}; "
                f"{history_text}."
            )
            facts: dict[str, int | str] = {"amount_cents": amount, "history_count": len(prior)}
            out.append(ctx.make("round_number", sev, [t], title=title, explanation=text,
                                facts=facts))  # fmt: skip
    return out


def detect_price_changes(ctx: AlertContext) -> list[Alert]:
    cfg = ctx.config
    out = []
    for vendor, txns in ctx.by_vendor.items():
        for t in txns:
            if not ctx.in_window(t):
                continue
            prior = ctx.history(vendor, t)
            if len(prior) < cfg.price_min_months:
                continue
            recent = prior[-cfg.price_min_months :]
            amounts = {abs(p.amount.amount) for p in recent}
            months = [(p.date.year, p.date.month) for p in recent]
            if len(amounts) != 1 or len(set(months)) != len(months):
                continue
            if (t.date.year, t.date.month) == months[-1]:
                continue
            previous = amounts.pop()
            current = abs(t.amount.amount)
            change_bps = abs(current - previous) * 10000 // previous
            if change_bps < cfg.price_min_change_bps:
                continue
            sev = Severity.HIGH if change_bps >= cfg.price_high_change_bps else Severity.MEDIUM
            direction = "up" if current > previous else "down"
            change = f"{change_bps // 100}.{(change_bps % 100) // 10}%"
            title = (
                f"{t.counterparty} price {direction}: {_money(previous, t)} to {_money(current, t)}"
            )
            text = (
                f"{t.counterparty} charged {_money(current, t)} on {t.date} after {len(recent)} "
                f"monthly charges of {_money(previous, t)} ({change} {direction})."
            )
            facts: dict[str, int | str] = {
                "previous_cents": previous,
                "amount_cents": current,
                "change_bps": change_bps,
                "months": len(recent),
            }
            out.append(ctx.make("subscription_price_change", sev, [t], title=title,
                                explanation=text, facts=facts))  # fmt: skip
    return out


DETECTORS: dict[str, Detector] = {
    "amount_spike": detect_spikes,
    "new_vendor": detect_new_vendors,
    "duplicate_charge": detect_duplicates,
    "unusual_timing": detect_unusual_timing,
    "round_number": detect_round_numbers,
    "subscription_price_change": detect_price_changes,
}


def detect_alerts(
    transactions: Sequence[BankTransaction],
    *,
    as_of: dt.date | None = None,
    tz: ZoneInfo,
    config: AlertConfig | None = None,
    detectors: Sequence[str] | None = None,
) -> list[Alert]:
    """Run detectors; return alerts sorted by severity, date (newest first), then id."""
    if as_of is None:
        dates = [t.date for t in transactions]
        if not dates:
            return []
        as_of = max(dates)
    ctx = AlertContext(transactions, as_of=as_of, tz=tz, config=config or AlertConfig())
    alerts: list[Alert] = []
    for name in detectors or DETECTORS:
        alerts.extend(DETECTORS[name](ctx))
    unique = {a.id: a for a in alerts}
    return sorted(
        unique.values(), key=lambda a: (SEVERITY_RANK[a.severity], -a.date.toordinal(), a.id)
    )
