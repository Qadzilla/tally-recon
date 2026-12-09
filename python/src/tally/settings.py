"""Personal settings for a workspace: profile, own categories, vendor nicknames and rules.

Two files in ``.tally/``, both readable and editable by hand::

    settings.yaml
      version: 1
      profile: personal            # business (default) or personal: the built-in
                                   # spending categories and vendor rules to use
      categories: [Pets, Kids]     # spending categories of your own, added to those
      nicknames:                   # the name a bank shows -> the name to show instead
        "CHECKCARD 0103 BLUE BOTTLE": Blue Bottle Coffee
      pinned:                      # Ask questions answered again on every visit to Today
        - How much did I spend on groceries this month?

    category_rules.yaml            # vendor rules, checked before the built-in ones
      version: 1
      rules:
        - category: Groceries
          keywords: [corner market]

Nicknames apply to everything read from the snapshot (dashboard, brief, alerts, ask),
matching the bank's name exactly but ignoring case. Reconciliation keeps reading the bank
names as they are, so a nickname never changes a match or a recorded run.

Every change made through :func:`save_settings` or :func:`save_rules` is recorded in the
audit log. Nothing here talks to a bank.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from tally.ai.categorize import (
    PROFILE_CATEGORIES,
    TYPE_CATEGORIES,
    UNCATEGORIZED,
    CategoryRule,
    CategoryRules,
    parse_rules,
)
from tally.snapshot import Snapshot

if TYPE_CHECKING:
    from tally.workspace import Workspace

SETTINGS_FILE = "settings.yaml"
RULES_FILE = "category_rules.yaml"
MAX_NAME = 48
MAX_PINNED = 8
MAX_QUESTION = 300
RESERVED = frozenset({*TYPE_CATEGORIES, UNCATEGORIZED})


class SettingsError(ValueError):
    """settings.yaml or category_rules.yaml is invalid, or a change was refused."""


def _clean(name: str) -> str:
    text = " ".join(str(name).split())
    if not text or len(text) > MAX_NAME:
        raise ValueError(f"names must be 1 to {MAX_NAME} characters")
    return text


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: Literal[1] = 1
    profile: Literal["business", "personal"] = "business"
    categories: list[str] = Field(default_factory=list)
    nicknames: dict[str, str] = Field(default_factory=dict)
    pinned: list[str] = Field(default_factory=list)

    @field_validator("categories")
    @classmethod
    def _categories(cls, value: list[str]) -> list[str]:
        out: list[str] = []
        for raw in value:
            name = _clean(raw)
            if name in RESERVED:
                raise ValueError(f"{name!r} is a built-in category for money movements")
            if name.lower() in {o.lower() for o in out}:
                raise ValueError(f"{name!r} is listed twice")
            out.append(name)
        return out

    @field_validator("nicknames")
    @classmethod
    def _nicknames(cls, value: dict[str, str]) -> dict[str, str]:
        out: dict[str, str] = {}
        for raw, nick in value.items():
            key = " ".join(str(raw).split())
            if not key:
                raise ValueError("a nickname needs the bank's name")
            out[key] = _clean(nick)
        return out

    @field_validator("pinned")
    @classmethod
    def _pinned(cls, value: list[str]) -> list[str]:
        out: list[str] = []
        for raw in value:
            question = " ".join(str(raw).split())
            if not question or len(question) > MAX_QUESTION:
                raise ValueError(f"pinned questions must be 1 to {MAX_QUESTION} characters")
            if question.lower() in {o.lower() for o in out}:
                raise ValueError(f"{question!r} is pinned twice")
            out.append(question)
        if len(out) > MAX_PINNED:
            raise ValueError(f"at most {MAX_PINNED} questions can be pinned")
        return out

    @property
    def spend_categories(self) -> tuple[str, ...]:
        """The profile's spending categories, then the user's own (``Other`` stays last)."""
        base = list(PROFILE_CATEGORIES[self.profile])
        tail = [base.pop()] if base and base[-1] == "Other" else []
        own = [c for c in self.categories if c.lower() not in {b.lower() for b in base}]
        return (*base, *own, *tail)

    def nickname(self, name: str) -> str:
        lookup = {k.lower(): v for k, v in self.nicknames.items()}
        return lookup.get(" ".join(name.split()).lower(), name)


# -- files ----------------------------------------------------------------------------


def load_settings(ws: Workspace) -> Settings:
    path = ws.dir / SETTINGS_FILE
    if not path.exists():
        return Settings()
    try:
        body: Any = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return Settings.model_validate(body)
    except yaml.YAMLError as exc:
        raise SettingsError(f"{path}: not valid YAML ({exc})") from None
    except ValidationError as exc:
        problems = "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}"
                             for e in exc.errors())  # fmt: skip
        raise SettingsError(f"{path}: {problems}") from None


def load_own_rules(ws: Workspace, settings: Settings) -> CategoryRules:
    path = ws.dir / RULES_FILE
    if not path.exists():
        return CategoryRules()
    try:
        return parse_rules(path.read_text(encoding="utf-8"), str(path), settings.spend_categories)
    except ValueError as exc:
        raise SettingsError(str(exc)) from None


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def save_settings(ws: Workspace, settings: Settings, *, change: str) -> None:
    """Validate, check nothing refers to a removed category, write, and audit."""
    try:
        settings = Settings.model_validate(settings.model_dump())
    except ValidationError as exc:
        raise SettingsError("; ".join(e["msg"] for e in exc.errors())) from None
    _check_references(ws, settings)
    body = settings.model_dump(mode="json")
    _write(
        ws.dir / SETTINGS_FILE,
        "# Tally settings. Edit here or on the dashboard's Settings page.\n"
        + yaml.safe_dump(body, sort_keys=False, allow_unicode=True),
    )
    ws.audit.append("settings_changed", {"change": change, "settings": body})


def save_rules(ws: Workspace, rules: CategoryRules, settings: Settings, *, change: str) -> None:
    allowed = set(settings.spend_categories)
    for rule in rules.rules:
        if rule.category not in allowed:
            raise SettingsError(f"unknown category {rule.category!r}")
    body = rules.model_dump(mode="json")
    _write(
        ws.dir / RULES_FILE,
        "# Your vendor rules, checked before the built-in ones. A rule matches when a\n"
        "# keyword appears as a whole word in the bank's name or description.\n"
        + yaml.safe_dump(body, sort_keys=False, allow_unicode=True),
    )
    ws.audit.append("category_rules_changed", {"change": change, "rules": body["rules"]})


def _check_references(ws: Workspace, settings: Settings) -> None:
    """A category in use by a rule or a budget cannot disappear from under it."""
    from tally.insights.budgets import BUDGETS_FILE, budget_categories  # noqa: PLC0415

    allowed = set(settings.spend_categories)
    path = ws.dir / RULES_FILE
    if path.exists():
        raw: Any = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for rule in raw.get("rules") or []:
            if isinstance(rule, dict) and rule.get("category") not in allowed:
                words = ", ".join(rule.get("keywords") or [])
                raise SettingsError(f"the rule for {words} uses {rule.get('category')!r}; "
                                    "change or delete it first")  # fmt: skip
    for category in budget_categories(ws.dir / BUDGETS_FILE):
        if category not in allowed:
            raise SettingsError(f"{category!r} has a budget; remove the budget first")


# -- applying them --------------------------------------------------------------------


def apply_nicknames(snapshot: Snapshot, settings: Settings) -> Snapshot:
    if not settings.nicknames:
        return snapshot
    txns = [
        t.model_copy(update={"counterparty_name": settings.nickname(t.counterparty_name)})
        for t in snapshot.transactions
    ]
    return snapshot.model_copy(update={"transactions": txns})


def _rule(category: str, keywords: list[str]) -> CategoryRule:
    # Built without validation: the category is checked against the workspace's own
    # categories when the rules are saved, not against the built-in business list.
    return CategoryRule.model_construct(category=category, keywords=keywords)


def add_rule(rules: CategoryRules, category: str, keyword: str) -> CategoryRules:
    """Put a keyword on the rule for ``category`` (creating it), and off any other rule."""
    word = " ".join(keyword.lower().split())
    if not word:
        raise SettingsError("a rule needs a keyword")
    kept: list[CategoryRule] = []
    placed = False
    for rule in rules.rules:
        words = [w for w in rule.keywords if w != word]
        if rule.category == category:
            words.append(word)
            placed = True
        if words:
            kept.append(_rule(rule.category, words))
    if not placed:
        kept.append(_rule(category, [word]))
    return CategoryRules.model_construct(rules=kept)


def remove_rule(rules: CategoryRules, keyword: str) -> CategoryRules:
    word = " ".join(keyword.lower().split())
    kept: list[CategoryRule] = []
    for rule in rules.rules:
        words = [w for w in rule.keywords if w != word]
        if words:
            kept.append(_rule(rule.category, words))
    return CategoryRules.model_construct(rules=kept)
