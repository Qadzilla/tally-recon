"""Workspace settings: own categories, vendor rules and nicknames, and how readers see them."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tally.ai.categorize import CategoryRules
from tally.ai.provider import OfflineProvider
from tally.ai.qa import ask
from tally.ingest.statement import import_statement
from tally.insights.budgets import BUDGETS_FILE, set_budget
from tally.service import workspace_data
from tally.settings import (
    RULES_FILE,
    SETTINGS_FILE,
    Settings,
    SettingsError,
    add_rule,
    load_own_rules,
    load_settings,
    remove_rule,
    save_rules,
    save_settings,
)
from tally.workspace import Workspace

STATEMENT = """Date,Description,Amount
2026-10-02,PARK SLOPE VET CLINIC,-120.00
2026-10-09,PARK SLOPE VET CLINIC,-80.00
2026-10-03,CHECKCARD 1001 TRADER JOE S #552,-54.20
2026-10-04,NORTHWIND LABS DES:PAYROLL,2500.00
"""


@pytest.fixture
def ws(tmp_path: Path) -> Workspace:
    import_statement(Workspace(tmp_path), STATEMENT, account_name="Checking",
                     account_type="checking")  # fmt: skip
    return Workspace(tmp_path)


def _events(ws: Workspace) -> list[str]:
    return [json.loads(line)["event"] for line in ws.audit.path.read_text().splitlines()]


def test_settings_validation() -> None:
    assert Settings(categories=["  Pets "]).categories == ["Pets"]
    for bad in (["Transfers"], ["Pets", "pets"], [""], ["x" * 49]):
        with pytest.raises(ValueError):  # noqa: PT011 - pydantic wraps the message
            Settings(categories=bad)
    with pytest.raises(ValueError):  # noqa: PT011
        Settings.model_validate({"profile": "family"})


def test_own_categories_go_before_other() -> None:
    s = Settings(profile="personal", categories=["Pets", "groceries"])
    assert s.spend_categories[-2:] == ("Pets", "Other")
    # A name the profile already has is not added twice.
    assert s.spend_categories.count("Groceries") == 1
    assert "groceries" not in s.spend_categories
    assert Settings(profile="business").spend_categories[0] != s.spend_categories[0]


def test_nicknames_match_whatever_the_case() -> None:
    s = Settings(nicknames={"Con Ed Of Ny": "Electric"})
    assert s.nickname("CON ED  OF NY") == "Electric"
    assert s.nickname("Verizon") == "Verizon"


def test_add_and_remove_rules() -> None:
    rules = add_rule(add_rule(CategoryRules(), "Health", "vet"), "Health", "dentist")
    assert [(r.category, r.keywords) for r in rules.rules] == [("Health", ["vet", "dentist"])]
    moved = add_rule(rules, "Pets", " VET ")
    assert [(r.category, r.keywords) for r in moved.rules] == [
        ("Health", ["dentist"]),
        ("Pets", ["vet"]),
    ]
    assert [r.keywords for r in remove_rule(moved, "vet").rules] == [["dentist"]]
    with pytest.raises(SettingsError):
        add_rule(moved, "Pets", "   ")


def test_saving_is_audited_and_round_trips(ws: Workspace) -> None:
    s = load_settings(ws)
    assert s.profile == "personal"
    s = s.model_copy(update={"categories": ["Pets"], "nicknames": {"Park Slope Vet Clinic": "Vet"}})
    save_settings(ws, s, change="test")
    assert load_settings(ws) == s
    save_rules(ws, add_rule(load_own_rules(ws, s), "Pets", "vet clinic"), s, change="test")
    assert [r.category for r in load_own_rules(ws, s).rules] == ["Pets"]
    assert _events(ws)[-2:] == ["settings_changed", "category_rules_changed"]
    assert (ws.dir / SETTINGS_FILE).exists()
    assert (ws.dir / RULES_FILE).exists()


def test_a_category_in_use_cannot_be_removed(ws: Workspace) -> None:
    s = load_settings(ws).model_copy(update={"categories": ["Pets"]})
    save_settings(ws, s, change="add")
    save_rules(ws, add_rule(load_own_rules(ws, s), "Pets", "vet"), s, change="rule")
    without = s.model_copy(update={"categories": []})
    with pytest.raises(SettingsError, match="rule for vet"):
        save_settings(ws, without, change="remove")
    save_rules(ws, remove_rule(load_own_rules(ws, s), "vet"), s, change="unrule")
    set_budget(ws, "Pets", 10000, "USD", s.spend_categories)
    with pytest.raises(SettingsError, match="has a budget"):
        save_settings(ws, without, change="remove")
    assert (ws.dir / BUDGETS_FILE).exists()
    # Switching profile is checked the same way: the business profile has no Groceries.
    set_budget(ws, "Groceries", 30000, "USD", s.spend_categories)
    with pytest.raises(SettingsError, match="Groceries"):
        save_settings(ws, s.model_copy(update={"profile": "business"}), change="profile")


def test_rules_using_an_unknown_category_are_refused(ws: Workspace) -> None:
    s = load_settings(ws)
    with pytest.raises(SettingsError, match="Pets"):
        save_rules(ws, add_rule(load_own_rules(ws, s), "Pets", "vet"), s, change="rule")


def test_readers_see_rules_nicknames_and_own_categories(ws: Workspace) -> None:
    data = workspace_data(ws, None)
    by_name = {t.counterparty: data.categories[t.id] for t in data.bank}
    assert by_name["Park Slope Vet Clinic"].category == "Health"  # a built-in rule
    assert by_name["Trader Joe's"].category == "Groceries"
    s = load_settings(ws).model_copy(
        update={"categories": ["Pets"], "nicknames": {"Park Slope Vet Clinic": "The vet"}}
    )
    save_settings(ws, s, change="test")
    save_rules(ws, add_rule(load_own_rules(ws, s), "Pets", "park slope vet clinic"), s,
               change="test")  # fmt: skip
    data = workspace_data(ws, None)
    vet = [t for t in data.bank if t.counterparty == "The vet"]
    assert len(vet) == 2
    # Own rules win over the built-in ones, and still match after the vendor is renamed.
    assert {data.categories[t.id].category for t in vet} == {"Pets"}
    assert {data.categories[t.id].source for t in vet} == {"rule"}
    assert "Pets" in data.category_names


def test_ask_knows_the_workspace_categories(ws: Workspace) -> None:
    s = load_settings(ws).model_copy(update={"categories": ["Pets"]})
    save_settings(ws, s, change="test")
    save_rules(ws, add_rule(load_own_rules(ws, s), "Pets", "vet"), s, change="test")
    data = workspace_data(ws, None)
    pets = ask(data, "How much did I spend on pets?", OfflineProvider())
    assert "$200.00 on pets" in pets.text
    groceries = ask(data, "what did we spend on groceries", OfflineProvider())
    assert "$54.20 on groceries" in groceries.text
    # A business word for a category this workspace does not have names no category.
    software = ask(data, "how much on software?", OfflineProvider())
    assert software.refused
    assert "no Software category" in software.text
    assert "Pets" in software.text
