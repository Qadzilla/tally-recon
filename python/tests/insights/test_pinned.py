"""Pinned questions: stored in settings.yaml, answered offline on every visit."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from tally.ingest.statement import import_statement
from tally.insights.pinned import answer_pinned, with_pin, without_pin
from tally.service import workspace_data
from tally.settings import MAX_PINNED, Settings, SettingsError, load_settings, save_settings
from tally.workspace import Workspace

STATEMENT = """Date,Description,Amount
2026-10-02,PARK SLOPE VET CLINIC,-120.00
2026-10-09,PARK SLOPE VET CLINIC,-80.00
2026-10-03,CHECKCARD 1001 TRADER JOE S #552,-54.20
2026-10-04,NORTHWIND LABS DES:PAYROLL,2500.00
"""


@pytest.fixture
def ws(tmp_path: Path) -> Workspace:
    ws = Workspace(tmp_path)
    import_statement(ws, STATEMENT, account_name="Checking", account_type="checking")
    return ws


def test_pinned_questions_are_validated() -> None:
    s = Settings(pinned=["  How much   cash do I have? "])
    assert s.pinned == ["How much cash do I have?"]
    for bad in (["a", "A"], [""], ["x" * 301], [f"q{i}" for i in range(MAX_PINNED + 1)]):
        with pytest.raises(ValidationError):
            Settings(pinned=bad)


def test_pin_answer_and_unpin(ws: Workspace) -> None:
    data = workspace_data(ws, None)
    s = with_pin(load_settings(ws), data, "How much did I spend at Trader Joe's this month?")
    s = with_pin(s, data, "how much did I spend at park slope vet clinic this month?")
    save_settings(ws, s, change="pin")
    assert load_settings(ws).pinned == s.pinned

    facts = answer_pinned(workspace_data(ws, None), load_settings(ws).pinned)
    assert facts.as_of.isoformat() == "2026-10-09"
    joes, vet = facts.questions
    assert not joes.refused
    assert "$54.20" in joes.answer
    assert len(joes.citations) == 1
    assert "$200.00" in vet.answer
    assert len(vet.citations) == 2

    with pytest.raises(SettingsError, match="already pinned"):
        with_pin(s, data, "HOW MUCH DID I SPEND AT TRADER JOE'S THIS MONTH?")
    s = without_pin(s, "how much did i spend at trader joe's this month?")
    assert s.pinned == ["how much did I spend at park slope vet clinic this month?"]
    with pytest.raises(SettingsError, match="not pinned"):
        without_pin(s, "What is my runway?")


def test_only_questions_answered_offline_can_be_pinned(ws: Workspace) -> None:
    data = workspace_data(ws, None)
    with pytest.raises(SettingsError, match="advice"):
        with_pin(load_settings(ws), data, "Should I get a dog?")


def test_a_pin_that_stops_being_answerable_shows_the_refusal(ws: Workspace) -> None:
    # Pinned by hand in settings.yaml (or answerable once, before the data changed).
    s = Settings.model_validate({**load_settings(ws).model_dump(), "pinned": ["Will I be rich?"]})
    save_settings(ws, s, change="pin")
    (answer,) = answer_pinned(workspace_data(ws, None), load_settings(ws).pinned).questions
    assert answer.refused
    assert answer.citations == []
