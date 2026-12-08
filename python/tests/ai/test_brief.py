"""The rendered brief: template validity on varied data, model path, fallback, outputs."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from zoneinfo import ZoneInfo

import anthropic
import httpx2
import pytest

from tally.ai.brief import brief_payload, change_bps, pct_text, render_brief, summary_template
from tally.ai.claude import ClaudeProvider
from tally.ai.provider import OfflineProvider
from tally.ai.validators import FactIndex, validate_text
from tally.demo import create_demo
from tally.insights.alerts import detect_alerts
from tally.insights.metrics import BriefFacts, compute_brief
from tally.snapshot import load_bundled_sandbox
from tests.ai.fakes import ScriptedProvider
from tests.conftest import fake_secret

TZ = ZoneInfo("America/New_York")


def test_change_and_percent_helpers() -> None:
    assert change_bps(150, 100) == 5000
    assert change_bps(50, 100) == -5000
    assert change_bps(1, 3) == -6666  # toward zero
    assert change_bps(5, 0) is None
    assert pct_text(3567) == "35.7%"
    assert pct_text(-3565) == "35.7%"  # magnitude, half up
    assert pct_text(4) == "0.0%"


@pytest.fixture(scope="module")
def sandbox_facts() -> BriefFacts:
    return compute_brief(load_bundled_sandbox(), tz=TZ)


def test_offline_brief_on_sandbox(sandbox_facts: BriefFacts) -> None:
    brief = render_brief(sandbox_facts, OfflineProvider())
    assert brief.summary.source == "template"
    assert brief.summary.attempts[0].errors == []
    md = brief.markdown
    for heading in ("# Weekly brief: Acme Labs", "## Summary", "## Cash", "## Operating flows",
                    "## Largest outflows this week", "## Method"):  # fmt: skip
        assert heading in md
    assert "$11,048,884.80" in md
    assert "runway is 21.2 months" in md
    assert "the offline template (brief@1)" in md
    doc = json.loads(brief.to_json())
    assert doc["schema_version"] == "1.0"
    assert doc["summary_meta"]["source"] == "template"
    assert doc["facts"]["cash_total_cents"] == sandbox_facts.cash_total_cents
    assert render_brief(sandbox_facts, OfflineProvider()).to_json() == brief.to_json()


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_template_always_passes_the_validator(tmp_path: Path, seed: int) -> None:
    """With alerts, a reconciliation and new vendors present, every bullet still validates."""
    ws = create_demo(tmp_path / f"demo{seed}", seed=seed, difficulty="hard")
    report = ws.run()
    snapshot = ws.snapshot()
    bank = snapshot.bank_transactions(TZ)
    for as_of in (report.period.end, report.period.end - dt.timedelta(days=40)):
        alerts = detect_alerts(bank, as_of=as_of, tz=TZ)
        facts = compute_brief(snapshot, tz=TZ, as_of=as_of, report=report, alerts=alerts)
        payload = brief_payload(facts)
        text = summary_template(payload)
        assert validate_text(text, FactIndex.from_facts(payload)) == [], (seed, as_of)
        if facts.alerts:
            assert "alerts in the last 14 days" in text


def test_template_without_runway_limit(sandbox_facts: BriefFacts) -> None:
    facts = sandbox_facts.model_copy(update={"runway": sandbox_facts.runway.model_copy(
        update={"months_tenths": None})})  # fmt: skip
    payload = brief_payload(facts)
    text = summary_template(payload)
    assert "burn does not limit runway" in text
    assert validate_text(text, FactIndex.from_facts(payload)) == []


def test_model_summary_is_used_when_valid(sandbox_facts: BriefFacts) -> None:
    good = "- Cash on hand is $11.0M.\n- Net burn is $520.2k a month; runway is 21.2 months."
    brief = render_brief(sandbox_facts, ScriptedProvider(good))
    assert brief.summary.source == "llm"
    assert good in brief.markdown
    assert "written by scripted-model (brief@1)" in brief.markdown


def test_rejected_figures_are_not_repeated_in_the_brief(sandbox_facts: BriefFacts) -> None:
    # The fallback reason is printed in the brief's Method section; it must say that the
    # model's text was rejected without quoting the figure that was rejected.
    bad = "- Runway is 37.5 months."
    brief = render_brief(sandbox_facts, ScriptedProvider(bad, bad))
    assert brief.summary.source == "template"
    assert "37.5" not in brief.markdown
    assert "(1 unsupported figure or ID)" in brief.markdown
    assert brief.summary.attempts[-1].errors  # the details stay in the metadata


def test_invented_figures_fall_back_to_template(sandbox_facts: BriefFacts) -> None:
    bad = "- Runway is 30 months."
    brief = render_brief(sandbox_facts, ScriptedProvider(bad, bad))
    assert brief.summary.source == "template"
    assert "runway is 21.2 months" in brief.markdown
    assert "model output was rejected" in brief.markdown


def test_brief_through_the_real_sdk_with_a_mocked_network(sandbox_facts: BriefFacts) -> None:
    replies = [
        "- Cash is $11.5M.",  # wrong: rejected
        "- Cash is $11.0M and runway is 21.2 months.",  # corrected
    ]
    seen: list[dict[str, object]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(json.loads(request.content))
        text = replies[len(seen) - 1]
        return httpx2.Response(200, json={
            "id": "msg", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
            "content": [{"type": "text", "text": text}], "stop_reason": "end_turn",
            "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}})  # fmt: skip

    client = anthropic.Anthropic(
        api_key=fake_secret("sk-ant-", "test-00000000000"), max_retries=0,
        http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler)),
    )  # fmt: skip
    brief = render_brief(sandbox_facts, ClaudeProvider(client=client, env={}))
    assert brief.summary.source == "llm_retry"
    assert "$11.0M" in brief.markdown
    second = seen[1]["messages"]
    assert isinstance(second, list)
    assert '"$11.5M" does not match' in second[2]["content"]
    first_user = seen[0]["messages"]
    assert isinstance(first_user, list)
    assert '"cash_total_cents": 1104888480' in first_user[0]["content"]
