"""Spend categories: rules first, a language model second, every answer labelled.

Order, first match wins:

1. ``type``: the transaction type decides (money in, transfers between own accounts,
   refunds, bank fees, interest and rewards). Rho transactions carry no merchant
   category code, so this replaces an MCC map.
2. ``rule``: a keyword rule on the vendor name (raw and normalized) or bank description. Workspace
   rules (``.tally/category_rules.yaml``) are checked before the bundled defaults.
3. ``cache``: an earlier model answer for the same vendor and prompt version.
4. ``llm``: one batched request for the remaining vendors; the reply must be a JSON
   object whose keys are the vendors asked about and whose values are categories from
   the fixed list. Invalid entries are reported back once; whatever is still invalid
   stays ``Uncategorized``.
5. ``none``: offline mode, or no valid answer.
"""

from __future__ import annotations

import json
import os
import re
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, ValidationInfo, field_validator

from tally.ai.prompt import load_prompt
from tally.ai.provider import LLMProvider, LLMRequest, ProviderError
from tally.insights.alerts import NON_SPEND_TYPES
from tally.models.records import BankTransaction
from tally.reconcile.vendors import normalize_vendor

SPEND_CATEGORIES = (
    "Advertising", "AI and APIs", "Cloud and hosting", "Software", "Payroll and benefits",
    "Rent and office", "Travel", "Meals and entertainment", "Professional services",
    "Insurance", "Office and supplies", "Contractors", "Inventory and shipping",
    "Taxes and government", "Other",
)  # fmt: skip
TYPE_CATEGORIES = (
    "Money in", "Transfers", "Refunds and returns", "Bank fees", "Interest and rewards",
    "Adjustments", "Reimbursements",
)  # fmt: skip
# Spending categories for a personal account (a workspace's `profile: personal`).
PERSONAL_SPEND_CATEGORIES = (
    "Groceries", "Dining", "Transport", "Shopping", "Housing", "Utilities", "Health",
    "Entertainment", "Travel", "Insurance", "Personal care", "Education",
    "Gifts and donations", "Other",
)  # fmt: skip
UNCATEGORIZED = "Uncategorized"
CATEGORIES = (*SPEND_CATEGORIES, *TYPE_CATEGORIES, UNCATEGORIZED)
PROFILE_RULES = {"business": "category_rules.yaml", "personal": "personal_category_rules.yaml"}
PROFILE_CATEGORIES = {"business": SPEND_CATEGORIES, "personal": PERSONAL_SPEND_CATEGORIES}


def all_categories(spend: Sequence[str]) -> tuple[str, ...]:
    """Spending categories, then the categories that come from the transaction type."""
    return (*spend, *TYPE_CATEGORIES, UNCATEGORIZED)


TYPE_RULES: dict[str, str] = {
    **dict.fromkeys(NON_SPEND_TYPES - {"rewards_accrual"}, "Transfers"),
    **dict.fromkeys(("ach_credit", "wire_in", "international_wire_in", "check_deposit"),
                    "Money in"),
    **dict.fromkeys(("card_refund", "ach_return", "ai_credit_refund"), "Refunds and returns"),
    **dict.fromkeys(("wire_fee", "international_wire_fee"), "Bank fees"),
    **dict.fromkeys(("savings_interest", "rewards_accrual", "rewards_cashback_redemption"),
                    "Interest and rewards"),
    **dict.fromkeys(("adjustment_debit", "adjustment_credit"), "Adjustments"),
    "expense_repayment": "Reimbursements",
    # Types given by `tally import` to bank-statement rows (they never come from Rho).
    "deposit": "Money in",
    "zelle_in": "Money in",
    "bank_fee": "Bank fees",
}  # fmt: skip

Source = Literal["type", "rule", "cache", "llm", "none"]
BATCH_SIZE = 40
CACHE_VERSION = 1
_JSON_OBJECT = re.compile(r"\{.*\}", re.DOTALL)


class CategoryRuleError(ValueError):
    pass


class CategoryRule(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    category: str
    keywords: list[str] = Field(min_length=1)

    @field_validator("category")
    @classmethod
    def _known(cls, value: str, info: ValidationInfo) -> str:
        allowed = (info.context or {}).get("categories", SPEND_CATEGORIES)
        if value not in allowed:
            raise ValueError(f"unknown category {value!r}; use one of {', '.join(allowed)}")
        return value

    @field_validator("keywords")
    @classmethod
    def _lower(cls, value: list[str]) -> list[str]:
        return [k.strip().lower() for k in value if k.strip()]


class CategoryRules(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: Literal[1] = 1
    rules: list[CategoryRule] = Field(default_factory=list)

    def match(self, text: str) -> tuple[str, str] | None:
        for rule in self.rules:
            for keyword in rule.keywords:
                if re.search(rf"(?<![\w]){re.escape(keyword)}(?![\w])", text):
                    return rule.category, keyword
        return None


def parse_rules(text: str, origin: str,
                categories: Sequence[str] = SPEND_CATEGORIES) -> CategoryRules:  # fmt: skip
    try:
        return CategoryRules.model_validate(yaml.safe_load(text) or {},
                                            context={"categories": tuple(categories)})  # fmt: skip
    except (yaml.YAMLError, ValidationError) as exc:
        raise CategoryRuleError(f"{origin}: {exc}") from None


def default_rules(profile: str = "business") -> CategoryRules:
    name = PROFILE_RULES[profile]
    path = resources.files("tally.data") / name
    return parse_rules(path.read_text(encoding="utf-8"), f"bundled {name}",
                       PROFILE_CATEGORIES[profile])  # fmt: skip


def load_rules(workspace_rules: Path | None = None, *, profile: str = "business",
               categories: Sequence[str] | None = None) -> CategoryRules:  # fmt: skip
    """Workspace rules (if the file exists) followed by the bundled defaults for the profile.

    ``categories`` is the workspace's spending categories (the profile's plus any of the
    user's own); workspace rules may name any of them.
    """
    rules = default_rules(profile)
    if workspace_rules is None or not workspace_rules.exists():
        return rules
    allowed = categories if categories is not None else PROFILE_CATEGORIES[profile]
    own = parse_rules(workspace_rules.read_text(encoding="utf-8"), str(workspace_rules), allowed)
    return CategoryRules(rules=[*own.rules, *rules.rules])


@dataclass(frozen=True)
class Categorized:
    transaction_id: str
    category: str
    source: Source
    detail: str = ""


class CategoryCache:
    """Model answers keyed by prompt version and normalized vendor, in a JSON file."""

    def __init__(self, path: Path | None) -> None:
        self.path = path
        self.entries: dict[str, dict[str, str]] = {}
        if path is not None and path.exists():
            body = json.loads(path.read_text(encoding="utf-8"))
            if body.get("version") == CACHE_VERSION:
                self.entries = dict(body.get("entries", {}))

    @staticmethod
    def key(prompt_ref: str, vendor: str) -> str:
        return f"{prompt_ref}|{vendor}"

    def get(self, prompt_ref: str, vendor: str) -> dict[str, str] | None:
        return self.entries.get(self.key(prompt_ref, vendor))

    def put(self, prompt_ref: str, vendor: str, category: str, model: str) -> None:
        self.entries[self.key(prompt_ref, vendor)] = {"category": category, "model": model}

    def save(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        body = {"version": CACHE_VERSION, "entries": dict(sorted(self.entries.items()))}
        tmp.write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, self.path)


def vendor_key(t: BankTransaction) -> str:
    return normalize_vendor(t.counterparty) or t.counterparty.strip().lower()


def parse_answer(
    text: str, asked: Sequence[str], categories: Sequence[str] = SPEND_CATEGORIES
) -> tuple[dict[str, str], list[str]]:
    """Valid vendor->category pairs from a model reply, and what was wrong with the rest."""
    m = _JSON_OBJECT.search(text)
    if not m:
        return {}, ["the reply did not contain a JSON object"]
    try:
        data: Any = json.loads(m.group(0))
    except json.JSONDecodeError as exc:
        return {}, [f"the JSON object could not be parsed: {exc.msg}"]
    good: dict[str, str] = {}
    errors: list[str] = []
    wanted = set(asked)
    for vendor, category in data.items():
        if vendor not in wanted:
            errors.append(f'"{vendor}" was not one of the vendors asked about')
        elif category not in categories:
            errors.append(f'"{category}" for "{vendor}" is not one of the allowed categories')
        else:
            good[vendor] = category
    missing = [v for v in asked if v not in data]
    if missing:
        errors.append("no category was given for: " + ", ".join(missing))
    return good, errors


class Categorizer:
    def __init__(
        self,
        *,
        rules: CategoryRules | None = None,
        provider: LLMProvider | None = None,
        cache: CategoryCache | None = None,
        categories: Sequence[str] = SPEND_CATEGORIES,
    ) -> None:
        self.rules = rules or default_rules()
        self.categories = tuple(categories)
        self.provider = provider
        self.cache = cache or CategoryCache(None)
        self.prompt = load_prompt("categorize")

    def categorize(self, transactions: Iterable[BankTransaction]) -> dict[str, Categorized]:
        out: dict[str, Categorized] = {}
        pending: dict[str, list[BankTransaction]] = defaultdict(list)
        for t in transactions:
            if t.transaction_type in TYPE_RULES:
                out[t.id] = Categorized(t.id, TYPE_RULES[t.transaction_type], "type",
                                        t.transaction_type)  # fmt: skip
                continue
            key = vendor_key(t)
            hit = self.rules.match(
                f"{key} | {t.counterparty.lower()} | {(t.description or '').lower()}"
            )
            if hit:
                out[t.id] = Categorized(t.id, hit[0], "rule", hit[1])
                continue
            cached = self.cache.get(self.prompt.ref, key)
            if cached:
                out[t.id] = Categorized(t.id, cached["category"], "cache", cached["model"])
                continue
            pending[key].append(t)
        answers = self._ask(pending)
        for key, txns in pending.items():
            for t in txns:
                if key in answers:
                    category, model = answers[key]
                    out[t.id] = Categorized(t.id, category, "llm", model)
                else:
                    out[t.id] = Categorized(t.id, UNCATEGORIZED, "none")
        self.cache.save()
        return out

    def _ask(self, pending: dict[str, list[BankTransaction]]) -> dict[str, tuple[str, str]]:
        if not pending or self.provider is None or self.provider.offline:
            return {}
        keys = sorted(pending)
        answers: dict[str, tuple[str, str]] = {}
        for start in range(0, len(keys), BATCH_SIZE):
            batch = keys[start : start + BATCH_SIZE]
            names = {pending[k][0].counterparty: k for k in batch}
            got, model = self._ask_batch(self.provider, names, pending)
            for name, category in got.items():
                answers[names[name]] = (category, model)
                self.cache.put(self.prompt.ref, names[name], category, model)
        return answers

    def _ask_batch(
        self,
        provider: LLMProvider,
        names: dict[str, str],
        pending: dict[str, list[BankTransaction]],
    ) -> tuple[dict[str, str], str]:
        vendors = [
            {"vendor": name, "description": pending[k][0].description or "",
             "type": pending[k][0].transaction_type, "transactions": len(pending[k])}
            for name, k in names.items()
        ]  # fmt: skip
        user = self.prompt.render(categories=", ".join(self.categories),
                                  vendors_json=json.dumps(vendors, indent=1))  # fmt: skip
        messages: list[dict[str, Any]] = [{"role": "user", "content": user}]
        good: dict[str, str] = {}
        model = provider.model or provider.name
        for _ in range(2):
            request = LLMRequest(task="categorize", system=self.prompt.system,
                                 messages=list(messages), max_tokens=4000)  # fmt: skip
            try:
                response = provider.complete(request)
            except ProviderError:
                break
            model = response.model
            asked = [n for n in names if n not in good]
            found, errors = parse_answer(response.text, asked, self.categories)
            good.update(found)
            if not errors:
                break
            messages.append({"role": "assistant", "content": response.raw_content or response.text})
            messages.append({"role": "user", "content": "Problems with your reply:\n"
                             + "\n".join(f"- {e}" for e in errors)
                             + "\nReply again with a JSON object covering only: "
                             + json.dumps([n for n in names if n not in good])})  # fmt: skip
        return good, model
