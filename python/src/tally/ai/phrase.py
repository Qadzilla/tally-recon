"""Phrase facts with a model, validate, retry once, then fall back to the template.

This is the single path by which model-written text reaches a user:

1. the provider writes text from the facts (offline: the deterministic template);
2. :func:`tally.ai.validators.validate_text` checks every figure against the facts;
3. on failure the errors are sent back and the model gets exactly one more attempt;
4. if that also fails, or the provider errors, the template is used and the reason is
   logged and recorded in the result.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from tally.ai.prompt import Prompt
from tally.ai.provider import TEMPLATES, LLMProvider, LLMRequest, ProviderError
from tally.ai.validators import FactIndex, validate_text
from tally.rho.redact import redacting_logger

log = redacting_logger("tally.ai")

Source = Literal["llm", "llm_retry", "template"]
MAX_ATTEMPTS = 2


@dataclass(frozen=True)
class Attempt:
    text: str
    errors: list[str]


@dataclass(frozen=True)
class Phrased:
    text: str
    source: Source
    provider: str
    model: str | None
    prompt: str
    attempts: list[Attempt] = field(default_factory=list)
    fallback_reason: str | None = None

    def meta(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "provider": self.provider,
            "model": self.model,
            "prompt": self.prompt,
            "attempts": [{"errors": a.errors} for a in self.attempts],
            "fallback_reason": self.fallback_reason,
        }


def unsupported(errors: list[str]) -> str:
    """A reader-facing count of validation errors that does not quote them."""
    n = len(errors)
    return f"({n} unsupported figure{'' if n == 1 else 's'} or ID{'' if n == 1 else 's'})"


def feedback(errors: list[str]) -> str:
    listed = "\n".join(f"- {e}" for e in errors)
    return (
        "Your answer used figures that are not in the facts:\n"
        f"{listed}\n"
        "Rewrite it using only figures, dates and IDs exactly as they appear in the facts. "
        "Do not calculate new numbers. Reply with the corrected text only."
    )


def phrase(
    *,
    task: str,
    prompt: Prompt,
    user_message: str,
    payload: Mapping[str, Any],
    provider: LLMProvider,
    max_tokens: int = 4000,
) -> Phrased:
    template = TEMPLATES[task]
    index = FactIndex.from_facts(payload)
    if provider.offline:
        text = template(payload)
        errors = validate_text(text, index)
        if errors:  # a template bug; the tests guard against it, but never hide it
            log.error("template for %s failed validation: %s", task, errors)
        return Phrased(text, "template", provider.name, None, prompt.ref,
                       [Attempt(text, errors)])  # fmt: skip

    messages: list[dict[str, Any]] = [{"role": "user", "content": user_message}]
    attempts: list[Attempt] = []
    reason: str
    for n in range(MAX_ATTEMPTS):
        request = LLMRequest(task=task, system=prompt.system, messages=list(messages),
                             payload=payload, max_tokens=max_tokens)  # fmt: skip
        try:
            response = provider.complete(request)
        except ProviderError as exc:
            reason = f"provider error: {exc}"
            break
        errors = validate_text(response.text, index)
        attempts.append(Attempt(response.text, errors))
        if not errors:
            return Phrased(response.text, "llm" if n == 0 else "llm_retry", provider.name,
                           response.model, prompt.ref, attempts)  # fmt: skip
        messages.append({"role": "assistant", "content": response.raw_content or response.text})
        messages.append({"role": "user", "content": feedback(errors)})
    else:
        # The reason is shown to readers, so it must not repeat the rejected figures; the
        # validator's messages stay in ``attempts`` (machine-readable metadata).
        reason = f"validation failed after {MAX_ATTEMPTS} attempts " + unsupported(
            attempts[-1].errors
        )
    log.warning("%s: using the template instead of model text (%s)", task, reason)
    return Phrased(template(payload), "template", provider.name, provider.model, prompt.ref,
                   attempts, reason)  # fmt: skip
