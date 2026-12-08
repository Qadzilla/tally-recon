"""Trust rules: per-field rules that decide auto-accept versus review, and which side wins.

A rule file looks like this::

    version: 1
    review_groups: true          # split and batch matches always go to review
    rules:
      - field: amount            # amount | date | vendor
        trust: bank              # bank | books: the value reported as resolved
        max_difference_cents: 0  # auto-accept limit (amount)
      - field: date
        trust: books
        max_days: 3
      - field: vendor
        trust: bank
        min_similarity: 85
      - field: amount            # a vendor-scoped override
        vendor: Amazon Web Services
        max_difference_cents: 500
      - field: amount            # a category-scoped override
        category: Travel
        max_difference_bps: 200

For each match and field, the most specific applicable rules win: vendor-scoped rules,
then a category-scoped rule, then the field's default rule. More than one vendor rule can
apply to a match, for example one for the name in the books and one for the bank
counterparty; then every one of them must allow the difference, and if they trust
different sides the match goes to review. Two rules for the same field and the same
scope are an error. So the order of rules in the file never matters.
"""

from __future__ import annotations

from collections.abc import Sequence
from enum import StrEnum
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from tally.models.money import format_minor_units
from tally.models.records import BankTransaction, SourceRecord
from tally.reconcile.model import Match, MatchStatus, Shape
from tally.reconcile.scoring import gap_bps
from tally.reconcile.vendors import normalize_vendor

TRUST_SCHEMA_VERSION = 1
DEFAULT_LEVEL, CATEGORY_LEVEL, VENDOR_LEVEL = 0, 1, 2


class TrustRuleError(ValueError):
    """The trust rule file is invalid. The message names the rule and the problem."""


class FieldName(StrEnum):
    AMOUNT = "amount"
    DATE = "date"
    VENDOR = "vendor"


class Side(StrEnum):
    BANK = "bank"
    BOOKS = "books"


class TrustRule(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    field: FieldName
    trust: Side = Side.BANK
    vendor: str | None = None
    category: str | None = None
    max_difference_cents: int | None = Field(default=None, ge=0)
    max_difference_bps: int | None = Field(default=None, ge=0)
    max_days: int | None = Field(default=None, ge=0)
    min_similarity: int | None = Field(default=None, ge=0, le=100)

    @model_validator(mode="after")
    def _check(self) -> TrustRule:
        if self.vendor is not None and self.category is not None:
            raise ValueError("a rule may be scoped by vendor or by category, not both")
        limits = {
            FieldName.AMOUNT: ("max_difference_cents", "max_difference_bps"),
            FieldName.DATE: ("max_days",),
            FieldName.VENDOR: ("min_similarity",),
        }
        allowed = limits[self.field]
        for name in ("max_difference_cents", "max_difference_bps", "max_days", "min_similarity"):
            if getattr(self, name) is not None and name not in allowed:
                raise ValueError(
                    f"{name} does not apply to field {self.field.value!r} "
                    f"(allowed: {', '.join(allowed)})"
                )
        return self

    @property
    def scope(self) -> tuple[int, str]:
        """(specificity, key): vendor 2, category 1, default 0."""
        if self.vendor is not None:
            return VENDOR_LEVEL, normalize_vendor(self.vendor)
        if self.category is not None:
            return CATEGORY_LEVEL, self.category.strip().lower()
        return DEFAULT_LEVEL, ""

    def describe(self) -> str:
        if self.vendor is not None:
            return f"{self.field.value} rule for vendor {self.vendor!r}"
        if self.category is not None:
            return f"{self.field.value} rule for category {self.category!r}"
        return f"default {self.field.value} rule"


DEFAULT_RULES = (
    TrustRule(field=FieldName.AMOUNT, trust=Side.BANK, max_difference_cents=0),
    TrustRule(field=FieldName.DATE, trust=Side.BANK, max_days=3),
    TrustRule(field=FieldName.VENDOR, trust=Side.BANK, min_similarity=85),
)


class TrustRules(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int = TRUST_SCHEMA_VERSION
    review_groups: bool = True
    rules: tuple[TrustRule, ...] = DEFAULT_RULES

    @model_validator(mode="after")
    def _unique_scopes(self) -> TrustRules:
        if self.version != TRUST_SCHEMA_VERSION:
            raise ValueError(f"unsupported version {self.version}; expected 1")
        seen: dict[tuple[str, int, str], int] = {}
        for i, rule in enumerate(self.rules):
            key = (rule.field.value, *rule.scope)
            if key in seen:
                raise ValueError(
                    f"rules[{i}] repeats the {rule.describe()} (also rules[{seen[key]}]). "
                    "Rules are chosen by specificity, so each field may have one rule per scope."
                )
            seen[key] = i
        return self

    def rules_for(
        self, field: FieldName, vendors: Sequence[str], category: str | None
    ) -> tuple[TrustRule, ...]:
        """The most specific rules for ``field`` that apply, sorted by scope key.

        One rule, except when several vendor rules match different names on the two
        sides. Falls back to the built-in default when the file has no rule for ``field``.
        """
        keys = {normalize_vendor(v) for v in vendors if v}
        cat = (category or "").strip().lower()
        applicable = []
        for rule in self.rules:
            if rule.field is not field:
                continue
            level, key = rule.scope
            if (
                level == DEFAULT_LEVEL
                or (level == VENDOR_LEVEL and key in keys)
                or (level == CATEGORY_LEVEL and key == cat)
            ):
                applicable.append(rule)
        if not applicable:
            return (next(r for r in DEFAULT_RULES if r.field is field),)
        top = max(r.scope[0] for r in applicable)
        return tuple(sorted((r for r in applicable if r.scope[0] == top), key=lambda r: r.scope))


def load_trust_rules(path: Path | None) -> TrustRules:
    """Load and validate a rule file. ``None`` or a missing file gives the defaults."""
    if path is None or not path.exists():
        return TrustRules()
    try:
        data: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise TrustRuleError(f"{path}: not valid YAML ({exc})") from None
    if data is None:
        return TrustRules()
    if not isinstance(data, dict):
        raise TrustRuleError(f"{path}: expected a mapping with 'version' and 'rules'")
    try:
        return TrustRules.model_validate(data)
    except ValidationError as exc:
        problems = []
        for err in exc.errors():
            where = ".".join(str(p) for p in err["loc"]) or "file"
            problems.append(f"  {where}: {err['msg'].removeprefix('Value error, ')}")
        raise TrustRuleError(f"{path}: invalid trust rules\n" + "\n".join(problems)) from None


def _money(amount: int, currency: str) -> str:
    return format_minor_units(amount, currency)


class TrustClassifier:
    """Applies trust rules to matches: sets status, review reasons and resolved values."""

    def __init__(self, rules: TrustRules) -> None:
        self.rules = rules

    def __call__(
        self, match: Match, banks: Sequence[BankTransaction], recs: Sequence[SourceRecord]
    ) -> Match:
        vendors = [*(r.vendor for r in recs), *(b.counterparty for b in banks)]
        category = next((r.category for r in recs if r.category), None)
        amount_rules = self.rules.rules_for(FieldName.AMOUNT, vendors, category)
        date_rules = self.rules.rules_for(FieldName.DATE, vendors, category)
        vendor_rules = self.rules.rules_for(FieldName.VENDOR, vendors, category)
        reasons = [r for rule in amount_rules for r in self._amount(match, rule)]
        reasons += [r for rule in date_rules for r in self._date(match, rule)]
        reasons += [r for rule in vendor_rules for r in self._vendor(match, rule)]
        for rules in (amount_rules, date_rules, vendor_rules):
            if len({r.trust for r in rules}) > 1:
                names = " and ".join(r.describe() for r in rules)
                reasons.append(f"the {names} trust different sides")
        if self.rules.review_groups and match.shape is not Shape.ONE_TO_ONE:
            reasons.append("split and batch matches are always reviewed (review_groups)")
        resolved = self._resolved(
            match,
            banks,
            recs,
            amount_rule=amount_rules[0],
            date_rule=date_rules[0],
            vendor_rule=vendor_rules[0],
        )
        if match.status is MatchStatus.ACCEPTED:
            return match.model_copy(update={"resolved": resolved})
        status = MatchStatus.REVIEW if reasons else MatchStatus.AUTO
        return match.model_copy(
            update={"status": status, "review_reasons": reasons, "resolved": resolved}
        )

    @staticmethod
    def _amount(match: Match, rule: TrustRule) -> list[str]:
        diff = match.amount_difference
        if diff == 0:
            return []
        cents_ok = rule.max_difference_cents is not None and abs(diff) <= rule.max_difference_cents
        bps = gap_bps(diff, match.bank_amount)
        bps_ok = rule.max_difference_bps is not None and bps <= rule.max_difference_bps
        if cents_ok or bps_ok:
            return []
        limit = []
        if rule.max_difference_cents is not None:
            limit.append(_money(rule.max_difference_cents, match.currency))
        if rule.max_difference_bps is not None:
            limit.append(f"{rule.max_difference_bps} bps")
        return [
            f"amounts differ by {_money(diff, match.currency)}; the {rule.describe()} allows "
            f"{' or '.join(limit) or 'no difference'}"
        ]

    @staticmethod
    def _date(match: Match, rule: TrustRule) -> list[str]:
        limit = rule.max_days if rule.max_days is not None else 0
        if match.date_difference_days <= limit:
            return []
        return [
            f"dates are {match.date_difference_days} day(s) apart; the {rule.describe()} "
            f"allows {limit}"
        ]

    @staticmethod
    def _vendor(match: Match, rule: TrustRule) -> list[str]:
        if match.reference_match:
            return []
        floor = rule.min_similarity if rule.min_similarity is not None else 0
        if match.vendor_similarity >= floor:
            return []
        return [
            f"vendor similarity {match.vendor_similarity} is below {floor} "
            f"required by the {rule.describe()}"
        ]

    @staticmethod
    def _resolved(
        match: Match,
        banks: Sequence[BankTransaction],
        recs: Sequence[SourceRecord],
        *,
        amount_rule: TrustRule,
        date_rule: TrustRule,
        vendor_rule: TrustRule,
    ) -> dict[str, str]:
        amount = match.bank_amount if amount_rule.trust is Side.BANK else match.record_amount
        if date_rule.trust is Side.BANK:
            day = min(b.date for b in banks)
        else:
            day = max(r.date for r in recs)
        vendor = banks[0].counterparty if vendor_rule.trust is Side.BANK else recs[0].vendor
        return {
            "amount": format_minor_units(amount, match.currency, grouping=False, symbol=False),
            "amount_from": amount_rule.trust.value,
            "date": day.isoformat(),
            "date_from": date_rule.trust.value,
            "vendor": vendor,
            "vendor_from": vendor_rule.trust.value,
        }
