"""Pinned questions: Ask questions saved in settings.yaml and answered again on each visit.

A pinned question is answered by the offline answerer every time, never by a model, so
the answers on Today are computed in code, cost nothing and are the same on every
reload. Relative periods ("this month", "last month") are read against the latest day
in the data, so the answer moves with it. A question can only be pinned if the offline
answerer can answer it today; if it later cannot (the period has left the data, a
vendor was renamed), its answer is shown as a refusal with the reason.
"""

from __future__ import annotations

import datetime as dt

from pydantic import BaseModel, ConfigDict, Field

from tally.ai.provider import OfflineProvider
from tally.ai.qa import ask
from tally.ai.tools import QAData
from tally.settings import Settings, SettingsError


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class PinnedAnswer(_Frozen):
    question: str
    answer: str
    refused: bool
    citations: list[str] = Field(description="Transaction and report IDs the answer cites")


class PinnedFacts(_Frozen):
    as_of: dt.date = Field(description="Latest day in the data; relative periods use it")
    questions: list[PinnedAnswer] = Field(description="In the order they were pinned")


def answer_pinned(data: QAData, questions: list[str]) -> PinnedFacts:
    provider = OfflineProvider()
    out = []
    for question in questions:
        answer = ask(data, question, provider)
        out.append(PinnedAnswer(question=question, answer=answer.text, refused=answer.refused,
                                citations=answer.citations))  # fmt: skip
    return PinnedFacts(as_of=data.as_of, questions=out)


def clean(question: str) -> str:
    return " ".join(question.split())


def with_pin(settings: Settings, data: QAData, question: str) -> Settings:
    """``settings`` with ``question`` pinned last. Refused if the offline answerer can't."""
    question = clean(question)
    if question.lower() in {q.lower() for q in settings.pinned}:
        raise SettingsError(f"{question!r} is already pinned")
    answer = ask(data, question, OfflineProvider())
    if answer.refused:
        reason = answer.text.split(":", 1)[-1].strip() or answer.text
        raise SettingsError("only questions Tally answers without a model can be pinned, "
                            f"and it can't answer this one: {reason}")  # fmt: skip
    return Settings.model_validate({**settings.model_dump(),
                                    "pinned": [*settings.pinned, question]})  # fmt: skip


def without_pin(settings: Settings, question: str) -> Settings:
    question = clean(question)
    kept = [q for q in settings.pinned if q.lower() != question.lower()]
    if len(kept) == len(settings.pinned):
        raise SettingsError(f"{question!r} is not pinned")
    return Settings.model_validate({**settings.model_dump(), "pinned": kept})
