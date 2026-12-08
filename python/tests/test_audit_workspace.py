"""Audit log, decision store and workspace runs: persistence, replay and tampering."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tally.audit import GENESIS, AuditError, AuditLog, verify_chain
from tally.demo import create_demo
from tally.reconcile.decisions import (
    Decision,
    DecisionError,
    DecisionStore,
    Verdict,
    constraints_from,
    latest,
)
from tally.reconcile.model import MatchStatus, ReconReport
from tally.workspace import Workspace, WorkspaceError, summarize_decisions


def ticking_clock() -> Callable[[], datetime]:
    """A fake clock that advances one second per call."""
    state = {"now": datetime(2026, 12, 1, 9, 0, tzinfo=UTC)}

    def now() -> datetime:
        state["now"] += timedelta(seconds=1)
        return state["now"]

    return now


# -- audit log -----------------------------------------------------------------------


def test_chain_links_and_verifies(tmp_path: Path) -> None:
    log = AuditLog(tmp_path / "audit.jsonl", clock=ticking_clock())
    first = log.append("a", {"x": 1})
    second = log.append("b", {"y": [1, 2]})
    assert (first.seq, first.prev) == (1, GENESIS)
    assert (second.seq, second.prev) == (2, first.hash)
    assert second.ts == "2026-12-01T09:00:02.000000Z"
    check = verify_chain(log)
    assert check.ok
    assert [e.event for e in check.events] == ["a", "b"]


def _lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines()


def _write(path: Path, lines: list[str]) -> None:
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


@pytest.mark.parametrize("target", [0, 1, 2])
def test_editing_any_line_is_detected(tmp_path: Path, target: int) -> None:
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path, clock=ticking_clock())
    for i in range(3):
        log.append("run_completed", {"report_digest": f"d{i}"})
    lines = _lines(path)
    event = json.loads(lines[target])
    event["data"]["report_digest"] = "forged"
    lines[target] = json.dumps(event, sort_keys=True, separators=(",", ":"))
    _write(path, lines)
    check = verify_chain(log)
    assert not check.ok
    assert check.problems == [f"line {target + 1}: content does not match its hash"]


def test_rehashing_an_edited_line_breaks_the_next_link(tmp_path: Path) -> None:
    from tally.audit import event_hash  # noqa: PLC0415 - only this test forges hashes

    path = tmp_path / "audit.jsonl"
    log = AuditLog(path, clock=ticking_clock())
    for i in range(3):
        log.append("e", {"i": i})
    lines = _lines(path)
    ev = json.loads(lines[0])
    ev["data"] = {"i": 99}
    ev["hash"] = event_hash(ev["seq"], ev["ts"], ev["event"], ev["data"], ev["prev"])
    lines[0] = json.dumps(ev)
    _write(path, lines)
    assert verify_chain(log).problems == ["line 2: link to the previous line is broken"]


def test_deleting_or_reordering_lines_is_detected(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path, clock=ticking_clock())
    for i in range(3):
        log.append("e", {"i": i})
    lines = _lines(path)
    _write(path, [lines[0], lines[2]])
    assert not verify_chain(log).ok
    _write(path, [lines[1], lines[0], lines[2]])
    assert not verify_chain(log).ok
    _write(path, [lines[0], "", lines[1]])
    assert verify_chain(log).problems == ["line 2: blank line in the log"]
    _write(path, ["not json"])
    assert verify_chain(log).problems == ["line 1: not a valid audit event"]


def test_cutting_lines_from_the_end_is_detected(tmp_path: Path) -> None:
    # Found by an independent review: a shorter log is still a valid chain, so without the
    # head file, deleting the last lines passed verification.
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path, clock=ticking_clock())
    for i in range(3):
        log.append("e", {"i": i})
    assert log.head() is not None
    lines = _lines(path)
    _write(path, lines[:2])
    problems = verify_chain(log).problems
    assert problems == [
        "the log ends at event 2 but audit.head records event 3: lines were removed from "
        "the end, or added without the head"
    ]
    path.write_text("", encoding="utf-8")
    assert "the log ends at no events" in verify_chain(log).problems[0]


def test_missing_or_broken_head_is_reported(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path, clock=ticking_clock())
    log.append("e", {})
    log.head_path.unlink()
    assert verify_chain(log).problems == [
        "audit.head is missing; the log cannot be checked for lines removed from the end"
    ]
    log.head_path.write_text("{}", encoding="utf-8")
    assert "is not a valid audit head" in verify_chain(log).problems[0]
    # An empty workspace has neither file, and that is fine.
    empty = AuditLog(tmp_path / "other" / "audit.jsonl")
    assert verify_chain(empty).ok


def test_unreadable_log_raises(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    path.write_text("{broken\n", encoding="utf-8")
    with pytest.raises(AuditError, match="line 1"):
        AuditLog(path).read()


def test_log_is_only_appended(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path, clock=ticking_clock())
    log.append("a", {})
    before = path.read_bytes()
    log.append("b", {})
    assert path.read_bytes().startswith(before)


# -- decisions -----------------------------------------------------------------------


def _decision(mid: str, verdict: Verdict) -> Decision:
    return Decision(match_id=mid, source="gl", bank_ids=["b"], record_ids=["gl:r"],
                    content=f"c_{mid}", verdict=verdict,
                    decided_at="2026-12-01T09:00:00Z")  # fmt: skip


def test_latest_decision_wins_and_becomes_constraints() -> None:
    ds = [_decision("m1", Verdict.ACCEPT), _decision("m2", Verdict.REJECT),
          _decision("m1", Verdict.REJECT)]  # fmt: skip
    eff = latest(ds)
    assert eff["m1"].verdict is Verdict.REJECT
    cons = constraints_from(ds)
    assert cons.rejected == {"m1": "c_m1", "m2": "c_m2"}
    assert cons.accepted == ()
    assert summarize_decisions(ds) == {"reject": 2}


def test_decision_store_round_trip_and_errors(tmp_path: Path) -> None:
    store = DecisionStore(tmp_path / "decisions.json")
    assert store.load() == []
    store.add(_decision("m1", Verdict.ACCEPT))
    assert [d.match_id for d in store.load()] == ["m1"]
    store.path.write_text("{", encoding="utf-8")
    with pytest.raises(DecisionError, match="not valid JSON"):
        store.load()
    store.path.write_text('{"schema_version": "0"}', encoding="utf-8")
    with pytest.raises(DecisionError, match="schema_version"):
        store.load()
    store.path.write_text('{"schema_version": "1.0", "decisions": [{}]}', encoding="utf-8")
    with pytest.raises(DecisionError, match="invalid decision"):
        store.load()


# -- workspace -----------------------------------------------------------------------


@pytest.fixture
def ws(tmp_path: Path) -> Workspace:
    created = create_demo(tmp_path, seed=2, difficulty="easy")
    return Workspace(created.root, clock=ticking_clock())


def _review(report: ReconReport) -> list[str]:
    return [m.id for s in report.sources for m in s.matches if m.status is MatchStatus.REVIEW]


def test_missing_workspace_has_a_helpful_error(tmp_path: Path) -> None:
    with pytest.raises(WorkspaceError, match="tally demo"):
        Workspace(tmp_path).config()


def test_demo_refuses_to_overwrite(ws: Workspace) -> None:
    with pytest.raises(FileExistsError):
        create_demo(ws.root)
    assert create_demo(ws.root, force=True).exists()


def test_invalid_config_is_reported(ws: Workspace) -> None:
    ws.config_path.write_text("sources:\n  - name: GL!\n    adapter: gl\n    path: x\n")
    with pytest.raises(WorkspaceError, match=r"sources\.0\.name"):
        ws.config()
    ws.config_path.write_text("sources: [\n")
    with pytest.raises(WorkspaceError, match="not valid YAML"):
        ws.config()


def test_decisions_are_reapplied_on_the_next_run(ws: Workspace) -> None:
    first = ws.run()
    review = _review(first)
    assert len(review) >= 2
    accepted, rejected = review[0], review[1]
    ws.decide(accepted, Verdict.ACCEPT, "checked the invoice")
    ws.decide(rejected, Verdict.REJECT)
    second = ws.run()
    by_id = {m.id: m for s in second.sources for m in s.matches}
    assert by_id[accepted].status is MatchStatus.ACCEPTED
    assert rejected not in by_id
    assert len(_review(second)) < len(review)


def _rewrite_gl_entry(ws: Workspace, entry_id: str, name: str, amount: str) -> None:
    """Give the GL entry ``entry_id`` a different payee and amount, keeping its id."""
    gl = ws.root / "books" / "gl.csv"
    lines = gl.read_text(encoding="utf-8").splitlines()
    for i, line in enumerate(lines):
        cells = line.split(",")
        if cells[0] == entry_id:
            cells[2] = name
            cells[7], cells[8] = ("", amount) if cells[8] else (amount, "")
            lines[i] = ",".join(cells)
    gl.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_acceptance_does_not_carry_over_to_a_changed_record(ws: Workspace) -> None:
    """Ids can outlive content (row numbers, re-used entry ids): a decision must not."""
    first = ws.run()
    target = next(m for s in first.sources if s.name == "gl" for m in s.matches
                  if m.status is MatchStatus.REVIEW and len(m.record_ids) == 1)  # fmt: skip
    ws.decide(target.id, Verdict.ACCEPT)
    accepted = {m.id: m for s in ws.run().sources for m in s.matches}
    assert accepted[target.id].status is MatchStatus.ACCEPTED
    _rewrite_gl_entry(ws, target.record_ids[0].removeprefix("gl:"),
                      "Totally Different LLC", "9999.99")  # fmt: skip
    after = {m.id: m for s in ws.run().sources for m in s.matches}
    assert target.id not in after or after[target.id].status is not MatchStatus.ACCEPTED
    assert ws.verify().ok


def test_decide_refuses_when_inputs_changed_since_the_report(ws: Workspace) -> None:
    first = ws.run()
    gl = ws.root / "books" / "gl.csv"
    gl.write_text(gl.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    with pytest.raises(WorkspaceError, match="inputs changed since the latest report"):
        ws.decide(_review(first)[0], Verdict.ACCEPT)
    assert ws.decisions.load() == []


def test_decide_unknown_match(ws: Workspace) -> None:
    with pytest.raises(WorkspaceError, match="no reconciliation report"):
        ws.decide("m_nope", Verdict.ACCEPT)
    ws.run()
    with pytest.raises(WorkspaceError, match="no match"):
        ws.decide("m_nope", Verdict.ACCEPT)


def test_verify_passes_after_runs_and_decisions(ws: Workspace) -> None:
    assert ws.verify().lines == ["ok   audit chain intact (0 events)",
                                 "ok   decisions.json matches the audit log (0 decisions)",
                                 "ok   no completed reconciliation run to replay"]  # fmt: skip
    first = ws.run()
    ws.decide(_review(first)[0], Verdict.REJECT)
    ws.run()
    result = ws.verify()
    assert result.ok, result.lines
    assert any("replay of run" in line for line in result.lines)


def test_verify_detects_edited_decisions(ws: Workspace) -> None:
    first = ws.run()
    ws.decide(_review(first)[0], Verdict.ACCEPT)
    data = json.loads(ws.decisions.path.read_text())
    data["decisions"][0]["verdict"] = "reject"
    ws.decisions.path.write_text(json.dumps(data))
    result = ws.verify()
    assert not result.ok
    assert any("decisions.json differs" in line for line in result.lines)


def test_verify_detects_changed_inputs(ws: Workspace) -> None:
    ws.run()
    gl = ws.root / "books" / "gl.csv"
    gl.write_text(gl.read_text() + "\n", encoding="utf-8")
    result = ws.verify()
    assert not result.ok
    assert any("inputs changed" in line and "sources" in line for line in result.lines)


def test_verify_detects_edited_report(ws: Workspace) -> None:
    ws.run()
    path = ws.reports_dir / "latest.json"
    data = json.loads(path.read_text())
    data["sources"][0]["counts"]["matches"] += 1
    path.write_text(json.dumps(data))
    result = ws.verify()
    assert not result.ok
    assert "FAIL reports/latest.json does not match the recorded digest" in result.lines


def test_verify_detects_tampered_log(ws: Workspace) -> None:
    ws.run()
    lines = _lines(ws.audit.path)
    ev = json.loads(lines[-1])
    ev["data"]["report_digest"] = "0" * 64
    lines[-1] = json.dumps(ev)
    _write(ws.audit.path, lines)
    result = ws.verify()
    assert not result.ok
    assert result.lines[0].startswith("FAIL audit chain")


def test_verify_fails_when_the_last_run_is_cut_from_the_log(ws: Workspace) -> None:
    ws.run()
    lines = _lines(ws.audit.path)
    assert json.loads(lines[-1])["event"] == "run_completed"
    _write(ws.audit.path, lines[:-1])
    result = ws.verify()
    assert not result.ok
    assert any("lines were removed from the end" in line for line in result.lines)


def test_report_without_a_recorded_run_fails(ws: Workspace) -> None:
    # Even with a consistent head, a saved report must come from a recorded run.
    ws.run()
    ws.audit.path.unlink()
    ws.audit.head_path.unlink()
    result = ws.verify()
    assert not result.ok
    assert (
        "FAIL reports/latest.json exists but the audit log records no completed run" in result.lines
    )


def test_period_inferred_when_not_configured(ws: Workspace) -> None:
    cfg = ws.config().model_copy(update={"period": None})
    ws.write_config(cfg)
    report = ws.run()
    dates = [r.date for s in ws.load_sources() for r in s.records]
    assert (report.period.start, report.period.end) == (min(dates), max(dates))


def test_written_config_is_compact_and_round_trips(ws: Workspace) -> None:
    text = ws.config_path.read_text()
    assert "strong_max_days" not in text  # defaults are not written out
    cfg = ws.config()
    ws.write_config(cfg)
    assert ws.config() == cfg
