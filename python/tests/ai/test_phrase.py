"""Validate, retry once with the errors, then fall back to the template."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

import pytest

from tally.ai.phrase import phrase
from tally.ai.prompt import parse_prompt
from tally.ai.provider import OfflineProvider, ProviderError, register_template
from tests.ai.fakes import ScriptedProvider

PROMPT = parse_prompt("---\nid: t\nversion: 1\n---\n# system\nS\n# user\nU\n")
PAYLOAD = {"cash_cents": 123456, "as_of": "2026-11-30"}
GOOD = "Cash was $1,234.56 on 2026-11-30."
BAD = "Cash was $9,999.00 on 2026-11-30."


@register_template("test_task")
def _template(payload: Mapping[str, Any]) -> str:
    return f"Cash was ${payload['cash_cents'] // 100:,}.{payload['cash_cents'] % 100:02d}."


def run(provider: Any) -> Any:
    return phrase(task="test_task", prompt=PROMPT, user_message="U", payload=PAYLOAD,
                  provider=provider)  # fmt: skip


def test_first_answer_accepted() -> None:
    fake = ScriptedProvider(GOOD)
    out = run(fake)
    assert (out.text, out.source, out.model, out.prompt) == (GOOD, "llm", "scripted-model", "t@1")
    assert out.fallback_reason is None
    assert len(fake.requests) == 1
    assert fake.requests[0].payload == PAYLOAD


def test_retry_gets_the_errors_and_can_recover() -> None:
    fake = ScriptedProvider(BAD, GOOD)
    out = run(fake)
    assert out.source == "llm_retry"
    assert out.attempts[0].errors == ['amount "$9,999.00" does not match any figure in the facts']
    second = fake.requests[1].messages
    assert [m["role"] for m in second] == ["user", "assistant", "user"]
    assert second[1]["content"] == BAD
    assert '"$9,999.00"' in second[2]["content"]


def test_two_failures_fall_back_to_template(caplog: pytest.LogCaptureFixture) -> None:
    fake = ScriptedProvider(BAD, BAD)
    with caplog.at_level(logging.WARNING, logger="tally.ai"):
        out = run(fake)
    assert out.source == "template"
    assert out.text == "Cash was $1,234.56."
    assert out.fallback_reason is not None
    assert out.fallback_reason.startswith("validation failed after 2 attempts")
    assert "using the template" in caplog.text
    assert len(fake.requests) == 2


def test_provider_error_falls_back_without_retry() -> None:
    fake = ScriptedProvider(ProviderError("could not reach the Anthropic API"))
    out = run(fake)
    assert out.source == "template"
    assert out.fallback_reason == "provider error: could not reach the Anthropic API"
    assert out.attempts == []


def test_offline_uses_template_and_validates_it() -> None:
    out = run(OfflineProvider())
    assert (out.source, out.provider, out.model) == ("template", "offline", None)
    assert out.attempts[0].errors == []
    meta = out.meta()
    assert meta["source"] == "template"
    assert meta["attempts"] == [{"errors": []}]


def test_broken_template_is_logged_not_hidden(caplog: pytest.LogCaptureFixture) -> None:
    @register_template("broken_task")
    def _broken(_payload: Mapping[str, Any]) -> str:
        return "Cash was $1.00."

    with caplog.at_level(logging.ERROR, logger="tally.ai"):
        out = phrase(task="broken_task", prompt=PROMPT, user_message="U", payload=PAYLOAD,
                     provider=OfflineProvider())  # fmt: skip
    assert out.attempts[0].errors
    assert "failed validation" in caplog.text
