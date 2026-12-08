"""A scripted stand-in for the language model: the one external boundary these tests mock."""

from __future__ import annotations

from tally.ai.provider import LLMRequest, LLMResponse, ProviderError


class ScriptedProvider:
    """Returns the given replies in order; an exception in the script is raised instead.

    A string reply becomes a plain text response; an ``LLMResponse`` (for example one with
    tool calls) is returned as given.
    """

    name = "scripted"
    offline = False

    def __init__(
        self, *replies: str | LLMResponse | ProviderError, model: str = "scripted-model"
    ) -> None:
        self.replies = list(replies)
        self.model: str | None = model
        self.requests: list[LLMRequest] = []

    def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        if not self.replies:
            raise AssertionError("the provider was called more times than scripted")
        reply = self.replies.pop(0)
        if isinstance(reply, ProviderError):
            raise reply
        if isinstance(reply, LLMResponse):
            return reply
        return LLMResponse(text=reply, model=self.model or "", stop_reason="end_turn")
