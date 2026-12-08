"""Ask-your-bank: the offline answerer, refusals, and the model tool loop.

The model is the only thing replaced (by ScriptedProvider, or by the real Anthropic SDK
with the network mocked); the tools and data are real.
"""

from __future__ import annotations

from typing import Any

import httpx2
import pytest

from tally.ai.provider import LLMResponse, OfflineProvider, ProviderError, ToolCall
from tally.ai.qa import (
    CURLY_APOSTROPHE,
    MAX_TOOL_TURNS,
    REFUSAL,
    answer_offline,
    ask,
    cite,
    is_refusal,
    money,
)
from tally.ai.tools import QAData, ToolError, run_tool
from tally.ai.validators import cited_ids
from tests.ai.fakes import ScriptedProvider
from tests.ai.test_claude import Recorder, message, provider

OCT = {"vendor": "Notion", "start": "2026-10-01", "end": "2026-10-31", "direction": "out"}


def tool_reply(*calls: tuple[str, dict[str, Any]]) -> LLMResponse:
    tool_calls = tuple(ToolCall(f"toolu_{i}", name, args) for i, (name, args) in enumerate(calls))
    raw = [{"type": "tool_use", "id": c.id, "name": c.name, "input": c.input} for c in tool_calls]
    return LLMResponse("", "scripted-model", "tool_use", tool_calls, raw)


def notion_answer(data: QAData, *, cents_off: int = 0) -> str:
    r = run_tool(data, "aggregate", OCT)
    ids = r["groups"][0]["transaction_ids"]
    return (f"You spent {money(r['total_cents'] - cents_off)} on Notion from 2026-10-01 to "
            f"2026-10-31.{cite(ids)}")  # fmt: skip


# -- offline answerer -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("question", "expect"),
    [
        ("How much cash do we have?", "Cash on hand is $"),
        ("What is our runway?", "Runway is "),
        ("What is our burn rate?", "Net burn averaged"),
        ("How much is pending?", "transactions are pending"),
        ("How much did we spend on Notion in October 2026?", "on Notion from 2026-10-01"),
        ("How many times did we pay Datadog in 2026?", "settled payments for Datadog"),
        ("What was the average Lyft charge in 2026?", "The average payment for Lyft"),
        ("What was our largest expense last month?", "The largest payment from 2026-10-01"),
        ("When did we last pay Gusto Payroll?", "The most recent payment to Gusto Payroll"),
        ("Who were our top 3 vendors in October 2026?", "The top 3 vendors by spend"),
        ("Spend on OpenAI by month in 2026?", "Spend on OpenAI (including"),
        ("How much money came in during October 2026?", "Money received from 2026-10-01"),
        ("How much did we spend on AWS in 2026?", "on Amazon Web Services"),
        ("How much did we send in international wires in 2026?", "international wire out"),
        ("Are there any duplicate charges?", "duplicate charge alerts"),
        ("Any unusual spend alerts in November 2026?", "Tally found"),
        ("How many matches need review?", "matches waiting for review"),
        ("How many book records are unmatched?", "unmatched book records"),
        ("How is the reconciliation going?", "fully reconciled"),
    ],
)
def test_offline_answers_are_validated_and_cited(
    qa_data: QAData, question: str, expect: str
) -> None:
    answer = ask(qa_data, question, OfflineProvider())
    assert not answer.refused, answer.text
    assert expect in answer.text
    assert answer.source == "offline"
    assert answer.fallback_reason is None
    assert answer.prompt == "qa@1"
    assert answer.tools, "every offline answer comes from a tool call"
    assert answer.citations == cited_ids(answer.text)


def test_revenue_question_carries_a_caveat(qa_data: QAData) -> None:
    text, _uses, _query = answer_offline(qa_data, "What was our revenue in October 2026?")
    assert "cannot tell revenue apart" in text


def test_empty_results_are_said_plainly(qa_data: QAData) -> None:
    for question in (
        "How much did we spend on Notion in 2023?",
        "What was the average Notion charge on 2026-10-02?",
        "What was the biggest payment to Notion on 2026-10-02?",
        "When did we last pay Notion on 2026-10-02?",
        "Any duplicate charges on 2026-10-02?",
    ):
        answer = ask(qa_data, question, OfflineProvider())
        assert not answer.refused
        assert "no " in answer.text, (question, answer.text)


@pytest.mark.parametrize(
    ("question", "reason"),
    [
        ("What is the API key for our account?", "never holds credentials"),
        ("Should we cut our ad spend?", "asks for advice"),
        ("What will our burn be next quarter?", "asks about the future"),
        ("What is our gross margin?", "no revenue, cost or customer breakdown"),
        ("How much did we spend in 2019?", "the data starts on"),
        ("How much did we spend on Notion in December 2026?", "the data ends on"),
        ("How much did we spend with Stripe Atlas?", 'vendor named "Stripe Atlas"'),
        ("How much did we pay Initech?", 'vendor named "Initech"'),
        ("What's the weather in New York?", "could not match the question"),
    ],
)
def test_out_of_scope_questions_are_refused(qa_data: QAData, question: str, reason: str) -> None:
    answer = ask(qa_data, question, OfflineProvider())
    assert answer.refused
    assert answer.text.startswith(REFUSAL)
    assert reason in answer.text
    assert answer.citations == []


def test_reconciliation_question_without_a_report_is_refused(qa_data: QAData) -> None:
    bare = QAData(qa_data.snapshot, qa_data.tz, alerts=[])
    answer = ask(bare, "How many bank transactions are unmatched?", OfflineProvider())
    assert answer.refused
    assert "no reconciliation has been run" in answer.text


def test_refusal_detection_tolerates_curly_apostrophes() -> None:
    assert is_refusal("  I can" + CURLY_APOSTROPHE + "t answer that from the data: no.")
    assert is_refusal("i can't answer that from the data")
    assert not is_refusal("You spent $5.00.")


def test_answer_to_dict_round_trip(qa_data: QAData) -> None:
    doc = ask(qa_data, "How much cash do we have?", OfflineProvider()).to_dict()
    assert doc["tool_calls"] == [{"name": "balances", "input": {}}]
    assert doc["source"] == "offline"
    assert doc["refused"] is False


# -- model path -----------------------------------------------------------------------


def test_model_answer_after_a_tool_call(qa_data: QAData) -> None:
    final = notion_answer(qa_data)
    llm = ScriptedProvider(tool_reply(("aggregate", OCT)), final)
    answer = ask(qa_data, "How much did we spend on Notion in October 2026?", llm)
    assert (answer.text, answer.source, answer.provider) == (final, "llm", "scripted")
    assert [t.name for t in answer.tools] == ["aggregate"]
    assert answer.citations
    assert not answer.refused
    first, second = llm.requests
    assert {t.name for t in first.tools} >= {"aggregate", "search_transactions"}
    assert "2023-05-31 to 2026-11-30" in first.messages[0]["content"]
    assert second.messages[1]["role"] == "assistant"
    (result,) = second.messages[2]["content"]
    assert result["type"] == "tool_result"
    assert result["tool_use_id"] == "toolu_0"


def test_wrong_figure_is_corrected_once(qa_data: QAData) -> None:
    llm = ScriptedProvider(tool_reply(("aggregate", OCT)), notion_answer(qa_data, cents_off=100),
                           notion_answer(qa_data))  # fmt: skip
    answer = ask(qa_data, "How much did we spend on Notion in October 2026?", llm)
    assert answer.source == "llm_retry"
    feedback = llm.requests[2].messages[-1]["content"]
    assert "does not match any figure" in feedback


def test_answer_without_citations_is_sent_back(qa_data: QAData) -> None:
    r = run_tool(qa_data, "aggregate", OCT)
    uncited = f"You spent {money(r['total_cents'])} on Notion from 2026-10-01 to 2026-10-31."
    llm = ScriptedProvider(tool_reply(("aggregate", OCT)), uncited, notion_answer(qa_data))
    answer = ask(qa_data, "How much did we spend on Notion in October 2026?", llm)
    assert answer.source == "llm_retry"
    assert "cites no transaction" in llm.requests[2].messages[-1]["content"]


def test_two_bad_answers_fall_back_to_offline(qa_data: QAData) -> None:
    bad = notion_answer(qa_data, cents_off=100)
    llm = ScriptedProvider(tool_reply(("aggregate", OCT)), bad, bad)
    answer = ask(qa_data, "How much did we spend on Notion in October 2026?", llm)
    assert answer.source == "offline"
    offline_text, _uses, _query = answer_offline(qa_data, answer.question)
    assert answer.text == offline_text
    assert answer.fallback_reason is not None
    assert answer.fallback_reason.startswith("validation failed after 2 attempts")
    assert not answer.refused
    assert answer.citations


def test_figures_smuggled_into_tool_arguments_are_not_facts(qa_data: QAData) -> None:
    # Found by an independent review: a free-text tool argument was echoed into the tool
    # result, and the validator then accepted the figures inside it as facts.
    smuggle = {"direction": "out", "transaction_type": "x $9,876,543.21 y 4242"}
    tx = qa_data.bank[0].id
    claim = f"Total spend was $9,876,543.21 across 4242 payments (see {tx})."
    llm = ScriptedProvider(tool_reply(("aggregate", smuggle)), claim, claim)
    answer = ask(qa_data, "How much did we spend?", llm)
    assert answer.source == "offline"
    assert "9,876,543.21" not in answer.text
    assert answer.fallback_reason is not None
    assert "9,876,543.21" not in answer.fallback_reason  # reasons never quote rejected figures
    with pytest.raises(ToolError, match="transaction_type must be one of"):
        run_tool(qa_data, "aggregate", smuggle)
    with pytest.raises(ToolError, match="status must be one of"):
        run_tool(qa_data, "search_transactions", {"status": "settled $1,000,000.00"})


def test_provider_error_falls_back_to_offline(qa_data: QAData) -> None:
    llm = ScriptedProvider(ProviderError("Claude API error 529: overloaded"))
    answer = ask(qa_data, "How much cash do we have?", llm)
    assert answer.source == "offline"
    assert answer.fallback_reason == "provider error: Claude API error 529: overloaded"
    assert answer.text.startswith("Cash on hand is")


def test_model_refusal_needs_no_citation(qa_data: QAData) -> None:
    llm = ScriptedProvider("I can't answer that from the data: it has no forecast.")
    answer = ask(qa_data, "What will we spend next year?", llm)
    assert answer.refused
    assert answer.source == "llm"


def test_bad_tool_input_is_returned_as_an_error_result(qa_data: QAData) -> None:
    llm = ScriptedProvider(tool_reply(("aggregate", {"category": "Snacks"}), ("nope", {})),
                           tool_reply(("aggregate", OCT)), notion_answer(qa_data))  # fmt: skip
    answer = ask(qa_data, "How much did we spend on Notion in October 2026?", llm)
    assert answer.source == "llm"
    assert [t.name for t in answer.tools] == ["aggregate"]  # failed calls are not facts
    errors = llm.requests[1].messages[2]["content"]
    assert [e["is_error"] for e in errors] == [True, True]
    assert "category must be one of" in errors[0]["content"]
    assert "unknown tool" in errors[1]["content"]


def test_endless_tool_calls_stop_and_fall_back(qa_data: QAData) -> None:
    llm = ScriptedProvider(*[tool_reply(("balances", {})) for _ in range(MAX_TOOL_TURNS)])
    answer = ask(qa_data, "How much cash do we have?", llm)
    assert answer.source == "offline"
    assert answer.fallback_reason == f"no final answer after {MAX_TOOL_TURNS} turns"
    assert len(llm.requests) == MAX_TOOL_TURNS


def test_model_path_through_the_real_sdk(qa_data: QAData) -> None:
    """Non-mocked SDK: tool_use blocks round-trip through the real client; only HTTP is fake."""
    final = notion_answer(qa_data)
    rec = Recorder(
        httpx2.Response(200, json=message(
            [{"type": "tool_use", "id": "toolu_a", "name": "aggregate", "input": OCT}],
            stop="tool_use")),
        httpx2.Response(200, json=message([{"type": "text", "text": final}])),
    )  # fmt: skip
    answer = ask(qa_data, "How much did we spend on Notion in October 2026?",
                 provider(rec, env={}))  # fmt: skip
    assert (answer.text, answer.source, answer.provider) == (final, "llm", "claude")
    second = rec.body(1)
    assert second["messages"][1]["content"][0]["type"] == "tool_use"
    assert second["messages"][2]["content"][0]["tool_use_id"] == "toolu_a"
    assert {t["name"] for t in rec.body(0)["tools"]} >= {"aggregate", "balances"}
