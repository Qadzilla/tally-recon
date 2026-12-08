"""Append-only audit log: one JSON object per line, linked by SHA-256 hashes.

Each line is ``{"seq", "ts", "event", "data", "prev", "hash"}``. ``hash`` is the SHA-256
of the canonical JSON of the other five fields, and ``prev`` is the previous line's
``hash`` (64 zeros for the first line). Changing, removing, inserting or reordering any
line breaks the chain at that point, which :func:`verify_chain` reports.

The log is only ever opened in append mode. It stores ids, fingerprints and counts,
never tokens or raw bank data.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

GENESIS = "0" * 64
AUDIT_FORMAT = 1


class AuditError(ValueError):
    """The audit log cannot be read."""


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def event_hash(seq: int, ts: str, event: str, data: dict[str, Any], prev: str) -> str:
    body = {"seq": seq, "ts": ts, "event": event, "data": data, "prev": prev}
    return sha256_text(canonical_json(body))


class AuditEvent(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    seq: int
    ts: str
    event: str
    data: dict[str, Any]
    prev: str
    hash: str


def utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass
class ChainCheck:
    ok: bool
    events: list[AuditEvent] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


class AuditLog:
    def __init__(self, path: Path, clock: Callable[[], datetime] = utc_now) -> None:
        self.path = path
        self.clock = clock

    def lines(self) -> list[str]:
        if not self.path.exists():
            return []
        return self.path.read_text(encoding="utf-8").splitlines()

    def read(self) -> list[AuditEvent]:
        events = []
        for n, line in enumerate(self.lines(), start=1):
            if not line.strip():
                continue
            try:
                events.append(AuditEvent.model_validate_json(line))
            except ValidationError as exc:
                raise AuditError(
                    f"{self.path}: line {n} is not a valid audit event "
                    f"({exc.error_count()} problem(s)); run `tally audit verify`"
                ) from None
        return events

    def append(self, event: str, data: dict[str, Any]) -> AuditEvent:
        events = self.read()
        seq = events[-1].seq + 1 if events else 1
        prev = events[-1].hash if events else GENESIS
        ts = self.clock().astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        digest = event_hash(seq, ts, event, data, prev)
        record = AuditEvent(seq=seq, ts=ts, event=event, data=data, prev=prev, hash=digest)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(canonical_json(record.model_dump(mode="json")) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        return record


def verify_chain(log: AuditLog) -> ChainCheck:
    """Check every line's hash and link. Stops describing after the first break."""
    check = ChainCheck(ok=True)
    prev = GENESIS
    expected_seq = 1
    for n, line in enumerate(log.lines(), start=1):
        if not line.strip():
            check.problems.append(f"line {n}: blank line in the log")
            check.ok = False
            break
        try:
            ev = AuditEvent.model_validate_json(line)
        except ValidationError:
            check.problems.append(f"line {n}: not a valid audit event")
            check.ok = False
            break
        recomputed = event_hash(ev.seq, ev.ts, ev.event, ev.data, ev.prev)
        if ev.seq != expected_seq:
            check.problems.append(f"line {n}: sequence {ev.seq}, expected {expected_seq}")
        if ev.prev != prev:
            check.problems.append(f"line {n}: link to the previous line is broken")
        if ev.hash != recomputed:
            check.problems.append(f"line {n}: content does not match its hash")
        if check.problems:
            check.ok = False
            break
        check.events.append(ev)
        prev = ev.hash
        expected_seq += 1
    return check
