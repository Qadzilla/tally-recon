"""Reviewer decisions: accept or reject a proposed match, persisted and re-applied.

Decisions live in ``.tally/decisions.json``. Each is keyed by the match id (a hash of
source, bank ids and record ids), so it applies to the same pairing on every later run,
as long as the items still have the content the reviewer saw (``content``, from
:func:`tally.reconcile.engine.pair_content`). Ids alone are not enough: a file without an
id column gets row numbers as ids, so an inserted row would otherwise carry an old
decision over to a different record. A decision whose items changed is not applied; the
items are matched afresh and, unless a trust rule accepts them, come back for review.
The latest decision for a match id wins, which is how a decision is changed. Every
decision is also written to the audit log; ``tally audit verify`` checks the two agree.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterable
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from tally.reconcile.engine import AcceptedLink, Constraints

DECISIONS_SCHEMA_VERSION = "1.0"


class DecisionError(ValueError):
    """The decision file is unreadable or a decision is invalid."""


class Verdict(StrEnum):
    ACCEPT = "accept"
    REJECT = "reject"


class Decision(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    match_id: str
    source: str
    bank_ids: list[str]
    record_ids: list[str]
    content: str = Field(description="Digest of the items' amounts, dates and names when decided")
    verdict: Verdict
    note: str = ""
    decided_at: str = Field(description="UTC timestamp")


def latest(decisions: Iterable[Decision]) -> dict[str, Decision]:
    """The effective decision per match id (later entries override earlier ones)."""
    out: dict[str, Decision] = {}
    for d in decisions:
        out[d.match_id] = d
    return dict(sorted(out.items()))


def constraints_from(decisions: Iterable[Decision]) -> Constraints:
    effective = latest(decisions).values()
    return Constraints(
        rejected={d.match_id: d.content for d in effective if d.verdict is Verdict.REJECT},
        accepted=tuple(
            AcceptedLink(d.source, tuple(d.bank_ids), tuple(d.record_ids), content=d.content)
            for d in effective
            if d.verdict is Verdict.ACCEPT
        ),
    )


class DecisionStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> list[Decision]:
        if not self.path.exists():
            return []
        try:
            data: Any = json.loads(self.path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise DecisionError(f"{self.path}: not valid JSON ({exc})") from None
        if not isinstance(data, dict) or data.get("schema_version") != DECISIONS_SCHEMA_VERSION:
            raise DecisionError(f"{self.path}: unsupported decisions schema_version")
        try:
            return [Decision.model_validate(d) for d in data.get("decisions", [])]
        except ValidationError as exc:
            raise DecisionError(
                f"{self.path}: invalid decision ({exc.error_count()} problem(s))"
            ) from None

    def save(self, decisions: list[Decision]) -> None:
        """Write atomically: a crash leaves either the old or the new file."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        body = {
            "schema_version": DECISIONS_SCHEMA_VERSION,
            "decisions": [d.model_dump(mode="json") for d in decisions],
        }
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(body, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, self.path)

    def add(self, decision: Decision) -> list[Decision]:
        decisions = [*self.load(), decision]
        self.save(decisions)
        return decisions
