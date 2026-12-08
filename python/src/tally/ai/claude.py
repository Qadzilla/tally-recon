"""Claude provider, using the official Anthropic SDK.

Configuration comes from the environment only:

- ``ANTHROPIC_API_KEY`` (or any credential the SDK resolves): never logged or stored.
- ``TALLY_MODEL``: the model id; defaults to :data:`DEFAULT_MODEL`.
- ``TALLY_EFFORT``: optional effort level (``low`` to ``max``); the model default otherwise.

On models that support it, the request opts into the API's server-side refusal fallback
(``fallbacks="default"``) so a safety decline is retried on a fallback model inside the
same call. A final refusal, a truncated answer or any API error becomes a
:class:`ProviderError`, which callers turn into the offline template.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

import anthropic

from tally.ai.provider import LLMRequest, LLMResponse, ProviderError, ToolCall
from tally.rho.redact import redact, register_secret

DEFAULT_MODEL = "claude-opus-5-5"
MODEL_ENV = "TALLY_MODEL"
EFFORT_ENV = "TALLY_EFFORT"
EFFORTS = ("low", "medium", "high", "xhigh", "max")
FALLBACK_BETA = "server-side-fallback-2026-07-01"
FALLBACK_MODELS = frozenset(
    {"claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5", "claude-fable-5-1",
     "claude-fable-5-2"}
)  # fmt: skip
REQUEST_TIMEOUT_SECONDS = 120.0


class ClaudeProvider:
    name = "claude"
    offline = False

    def __init__(
        self,
        *,
        client: anthropic.Anthropic | None = None,
        model: str | None = None,
        effort: str | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        env = os.environ if env is None else env
        self.model: str | None = model or env.get(MODEL_ENV) or DEFAULT_MODEL
        self.effort = effort or env.get(EFFORT_ENV) or None
        if self.effort is not None and self.effort not in EFFORTS:
            raise ValueError(f"{EFFORT_ENV} must be one of {', '.join(EFFORTS)}")
        # Credentials come from the same mapping make_provider() checked, so the decision
        # to use Claude and the key the client sends cannot disagree.
        # None lets the SDK fall back to its own environment lookup.
        for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
            register_secret(env.get(name) or "")
        self._client = client or anthropic.Anthropic(
            timeout=REQUEST_TIMEOUT_SECONDS,
            api_key=env.get("ANTHROPIC_API_KEY") or None,
            auth_token=env.get("ANTHROPIC_AUTH_TOKEN") or None,
        )

    def _params(self, request: LLMRequest) -> dict[str, Any]:
        params: dict[str, Any] = {
            "model": self.model,
            "max_tokens": request.max_tokens,
            "system": request.system,
            "messages": request.messages,
        }
        if request.tools:
            params["tools"] = [
                {"name": t.name, "description": t.description, "input_schema": t.input_schema}
                for t in request.tools
            ]
        if self.effort:
            params["output_config"] = {"effort": self.effort}
        if self.model in FALLBACK_MODELS:
            params["betas"] = [FALLBACK_BETA]
            params["fallbacks"] = "default"
        return params

    def complete(self, request: LLMRequest) -> LLMResponse:
        try:
            message = self._client.beta.messages.create(**self._params(request))
        except anthropic.APIStatusError as exc:
            raise ProviderError(
                f"Anthropic API error {exc.status_code}: {redact(exc.message)}"
            ) from None
        except anthropic.APIConnectionError as exc:
            raise ProviderError(f"could not reach the Anthropic API: {redact(str(exc))}") from None
        if message.stop_reason == "refusal":
            category = message.stop_details.category if message.stop_details else None
            raise ProviderError(f"the model declined the request (category: {category})")
        if message.stop_reason == "max_tokens":
            raise ProviderError("the model's answer was cut off at max_tokens")
        text = "".join(b.text for b in message.content if b.type == "text")
        calls = tuple(
            ToolCall(id=b.id, name=b.name, input=dict(b.input))
            for b in message.content
            if b.type == "tool_use"
        )
        return LLMResponse(
            text=text.strip(),
            model=message.model,
            stop_reason=message.stop_reason or "",
            tool_calls=calls,
            raw_content=message.content,
        )
