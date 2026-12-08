"""ClaudeProvider against a mocked HTTP transport: request shape, parsing, errors.

The Anthropic SDK runs for real; only the network is replaced.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import anthropic
import httpx2
import pytest

from tally.ai.claude import DEFAULT_MODEL, FALLBACK_BETA, ClaudeProvider
from tally.ai.provider import LLMRequest, ProviderError, ToolSpec
from tests.conftest import fake_secret

KEY = fake_secret("sk-ant-", "api03-test-key-000000000000")
Handler = Callable[[httpx2.Request], httpx2.Response]


def message(content: list[dict[str, Any]], *, stop: str = "end_turn", model: str = DEFAULT_MODEL,
            details: dict[str, Any] | None = None) -> dict[str, Any]:  # fmt: skip
    return {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": content,
        "stop_reason": stop,
        "stop_sequence": None,
        "stop_details": details,
        "usage": {"input_tokens": 10, "output_tokens": 5},
    }


class Recorder:
    def __init__(self, *responses: httpx2.Response | Exception) -> None:
        self.responses = list(responses)
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        nxt = self.responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    def body(self, i: int = 0) -> dict[str, Any]:
        data: dict[str, Any] = json.loads(self.requests[i].content)
        return data


def provider(handler: Handler, **kwargs: Any) -> ClaudeProvider:
    client = anthropic.Anthropic(
        api_key=KEY,
        max_retries=0,
        http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler)),
    )
    return ClaudeProvider(client=client, **kwargs)


REQ = LLMRequest(task="brief", system="sys", messages=[{"role": "user", "content": "hi"}])


def test_text_reply_and_request_shape() -> None:
    rec = Recorder(httpx2.Response(200, json=message([{"type": "text", "text": " Hello. "}])))
    out = provider(rec, env={}).complete(REQ)
    assert (out.text, out.model, out.stop_reason) == ("Hello.", DEFAULT_MODEL, "end_turn")
    body = rec.body()
    assert body["model"] == DEFAULT_MODEL
    assert body["system"] == "sys"
    assert body["messages"] == [{"role": "user", "content": "hi"}]
    assert body["fallbacks"] == "default"
    assert "output_config" not in body
    assert FALLBACK_BETA in rec.requests[0].headers["anthropic-beta"]
    assert rec.requests[0].url.path.endswith("/v1/messages")


def test_model_and_effort_from_env_and_no_fallback_for_other_models() -> None:
    rec = Recorder(httpx2.Response(200, json=message([{"type": "text", "text": "ok"}],
                                                     model="claude-haiku-5-5")))  # fmt: skip
    p = provider(rec, env={"TALLY_MODEL": "claude-haiku-5-5", "TALLY_EFFORT": "low"})
    p.complete(REQ)
    body = rec.body()
    assert body["model"] == "claude-haiku-5-5"
    assert body["output_config"] == {"effort": "low"}
    assert "fallbacks" not in body
    assert "anthropic-beta" not in rec.requests[0].headers


def test_tool_calls_are_parsed_and_tools_sent() -> None:
    content: list[dict[str, Any]] = [
        {"type": "text", "text": "Checking."},
        {"type": "tool_use", "id": "toolu_1", "name": "search", "input": {"vendor": "Notion"}},
    ]
    rec = Recorder(httpx2.Response(200, json=message(content, stop="tool_use")))
    tool = ToolSpec("search", "Find transactions", {"type": "object", "properties": {}})
    req = LLMRequest(task="qa", system="s", messages=REQ.messages, tools=(tool,))
    out = provider(rec, env={}).complete(req)
    assert out.stop_reason == "tool_use"
    assert [(c.id, c.name, c.input) for c in out.tool_calls] == [
        ("toolu_1", "search", {"vendor": "Notion"})
    ]
    assert rec.body()["tools"][0]["name"] == "search"
    assert out.raw_content is not None


def test_refusal_and_truncation_are_errors() -> None:
    details = {"type": "refusal", "category": "cyber", "explanation": None}
    refusal = message([], stop="refusal", details=details)
    rec = Recorder(httpx2.Response(200, json=refusal),
                   httpx2.Response(200, json=message([{"type": "text", "text": "cut"}],
                                                     stop="max_tokens")))  # fmt: skip
    p = provider(rec, env={})
    with pytest.raises(ProviderError, match="declined the request \\(category: cyber\\)"):
        p.complete(REQ)
    with pytest.raises(ProviderError, match="cut off"):
        p.complete(REQ)


def test_api_errors_are_wrapped_and_redacted() -> None:
    body = {"type": "error", "error": {"type": "authentication_error",
                                       "message": f"invalid x-api-key {KEY}"}}  # fmt: skip
    rec = Recorder(httpx2.Response(401, json=body))
    with pytest.raises(ProviderError) as info:
        provider(rec, env={}).complete(REQ)
    text = str(info.value)
    assert "401" in text
    assert KEY not in text
    assert "[REDACTED]" in text
    assert info.value.__cause__ is None


def test_connection_errors_are_wrapped() -> None:
    rec = Recorder(httpx2.ConnectError("connection refused"))
    with pytest.raises(ProviderError, match="could not reach the Anthropic API"):
        provider(rec, env={}).complete(REQ)


def test_api_key_is_sent_only_as_a_header() -> None:
    rec = Recorder(httpx2.Response(200, json=message([{"type": "text", "text": "ok"}])))
    provider(rec, env={}).complete(REQ)
    sent = rec.requests[0]
    auth_headers = {k: v for k, v in sent.headers.items() if KEY in v}
    assert set(auth_headers) <= {"x-api-key", "authorization"}
    assert auth_headers
    assert KEY not in sent.content.decode()
    assert KEY not in str(sent.url)
