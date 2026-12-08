"""The language-model boundary.

Everything that talks to a model goes through :class:`LLMProvider`. Two implementations
ship: :class:`tally.ai.claude.ClaudeProvider` (the Anthropic API) and
:class:`OfflineProvider`, which returns deterministic template text and never touches the
network. Callers never trust provider output directly: phrased text goes through
:mod:`tally.ai.validators` first (see :mod:`tally.ai.phrase`).
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

AI_MODE_ENV = "TALLY_AI"
MODES = ("auto", "offline", "claude")


class ProviderError(RuntimeError):
    """The provider could not produce a usable response (network, refusal, truncation)."""


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    input: dict[str, Any]


@dataclass(frozen=True)
class LLMRequest:
    task: str
    system: str
    messages: list[dict[str, Any]]
    payload: Mapping[str, Any] = field(default_factory=dict)
    tools: tuple[ToolSpec, ...] = ()
    max_tokens: int = 4000


@dataclass(frozen=True)
class LLMResponse:
    text: str
    model: str
    stop_reason: str
    tool_calls: tuple[ToolCall, ...] = ()
    raw_content: Any = None  # the provider's own content blocks, to send back unchanged


class LLMProvider(Protocol):
    name: str
    model: str | None
    offline: bool

    def complete(self, request: LLMRequest) -> LLMResponse: ...


Template = Callable[[Mapping[str, Any]], str]
TEMPLATES: dict[str, Template] = {}


def register_template(task: str) -> Callable[[Template], Template]:
    """Register the deterministic text the offline provider returns for ``task``."""

    def wrap(fn: Template) -> Template:
        TEMPLATES[task] = fn
        return fn

    return wrap


class OfflineProvider:
    """Deterministic, network-free provider: renders the registered template for a task."""

    name = "offline"
    model: str | None = None
    offline = True

    def complete(self, request: LLMRequest) -> LLMResponse:
        template = TEMPLATES.get(request.task)
        if template is None:
            raise ProviderError(f"offline mode has no template for task {request.task!r}")
        return LLMResponse(text=template(request.payload), model="offline-template",
                           stop_reason="end_turn")  # fmt: skip


def make_provider(mode: str | None = None, env: Mapping[str, str] | None = None) -> LLMProvider:
    """Pick a provider. ``auto`` uses Claude only when an Anthropic credential is present."""
    env = os.environ if env is None else env
    mode = (mode or env.get(AI_MODE_ENV) or "auto").lower()
    if mode not in MODES:
        raise ValueError(f"{AI_MODE_ENV} must be one of {', '.join(MODES)}, got {mode!r}")
    has_key = bool(env.get("ANTHROPIC_API_KEY") or env.get("ANTHROPIC_AUTH_TOKEN"))
    if mode == "offline" or (mode == "auto" and not has_key):
        return OfflineProvider()
    from tally.ai.claude import ClaudeProvider  # noqa: PLC0415 - keep the SDK import lazy

    return ClaudeProvider(env=env)
