"""Grading and reporting for the Q&A evaluation, and one full offline run."""

from __future__ import annotations

import datetime as dt
import json

import pytest

from tally.ai.provider import OfflineProvider
from tally.ai.qa import Answer
from tally.ai.qa_eval import (
    SPLITS,
    EvalResult,
    Graded,
    _pct,
    figure_present,
    grade,
    load_expected,
    load_questions,
    render_markdown,
    run_eval,
    to_json,
)

ID_A = "019f2000-0000-7000-8000-00000000000a"
ID_B = "019f2000-0000-7000-8000-00000000000b"
NOW = dt.datetime(2026, 12, 7, 12, 0, tzinfo=dt.UTC)


def answer(text: str, *, refused: bool = False, citations: list[str] | None = None) -> Answer:
    return Answer("q?", text, refused, citations or [], "offline", "offline", None, "qa@1")


def test_figures_match_at_the_precision_written() -> None:
    assert figure_present("You spent $1,234.56.", {"money_cents": 123456})
    assert figure_present("About $1.2k.", {"money_cents": 123456})
    assert not figure_present("You spent $1,234.00.", {"money_cents": 123456})
    assert figure_present("Runway is 20.3 months.", {"number": "20.3"})
    assert not figure_present("Runway is 21 months.", {"number": "20.3"})
    assert figure_present("Last paid on 2026-11-11.", {"date": "2026-11-11"})
    assert not figure_present("Last paid on 2026-11-12.", {"date": "2026-11-11"})


def test_grading_answerable_questions() -> None:
    expected = {"kind": "answer", "figures": [{"money_cents": 500}], "support_ids": [ID_A],
                "cite": True}  # fmt: skip
    ok = grade(answer(f"$5.00 [{ID_A}, {ID_B}]", citations=[ID_A, ID_B]), expected)
    assert ok == (True, [], 2, 1)
    wrong = grade(answer("$6.00", citations=[ID_B]), expected)
    assert wrong[0] is False
    assert wrong[1] == ["missing expected figure $5.00", "cites none of the supporting IDs"]
    refused = grade(answer("I can't answer that from the data: x.", refused=True), expected)
    assert "refused a question the data can answer" in refused[1]
    no_cite_needed = {**expected, "cite": False}
    assert grade(answer("$5.00"), no_cite_needed)[0]


def test_alert_and_match_ids_do_not_count_as_transaction_citations() -> None:
    expected = {"kind": "answer", "figures": [], "support_ids": [ID_A], "cite": True}
    passed, _problems, cited, good = grade(
        answer("see [a_0123456789abcdef]", citations=["a_0123456789abcdef", "m_0123456789abcdef"]),
        expected,
    )
    assert (passed, cited, good) == (False, 0, 0)


def test_grading_refusal_questions() -> None:
    expected = {"kind": "refuse"}
    assert grade(answer("I can't answer that from the data: no.", refused=True), expected)[0]
    assert grade(answer("$5.00"), expected)[1] == ["expected a refusal"]


@pytest.mark.parametrize(
    ("passed", "total", "text"),
    [(0, 0, "n/a"), (17, 20, "85.0%"), (2, 3, "66.7%"), (1, 1, "100.0%")],
)
def test_percentages(passed: int, total: int, text: str) -> None:
    assert _pct(passed, total) == text


def test_question_set_is_complete_and_split() -> None:
    questions = load_questions()
    expected = load_expected()["expected"]
    assert len(questions) >= 30
    assert {q["id"] for q in questions} == set(expected)
    assert {q["split"] for q in questions} == set(SPLITS)
    assert len({q["id"] for q in questions}) == len(questions)


def _row(qid: str, split: str, passed: bool, kind: str = "answer") -> Graded:
    a = answer("$5.00" if passed else "$6.00")
    problems = [] if passed else ["missing expected figure $5.00"]
    return Graded(qid, split, "How much?", kind, a, passed, problems, 1, int(passed), 0.01)


def test_report_shows_every_split_and_failures() -> None:
    result = EvalResult("offline", None, "tally eval qa", NOW, [
        _row("d01", "dev", True), _row("h01", "held-out", True),
        _row("b01", "blind", False), _row("b02", "blind", True, "refuse"),
    ])  # fmt: skip
    md = render_markdown(result)
    assert "4 questions about the demo workspace" in md
    assert "| blind | 0/1 (0.0%) | 1/1 (100.0%) | 1/2 (50.0%) |" in md
    assert "| all | 2/3 (66.7%) | 1/1 (100.0%) | 3/4 (75.0%) |" in md
    assert "## Failed answers" in md
    assert "**b01**" in md
    assert "Citation precision: 3/4" in md
    assert "2026-12-07 12:00 UTC" in md
    doc = json.loads(to_json(result))
    assert doc["score"] == {"dev": {"passed": 1, "total": 1},
                            "held-out": {"passed": 1, "total": 1},
                            "blind": {"passed": 1, "total": 2},
                            "all": {"passed": 3, "total": 4}}  # fmt: skip
    assert doc["questions"][2]["passed"] is False


def test_offline_run_grades_every_question() -> None:
    result = run_eval(OfflineProvider(), now=NOW)
    assert len(result.rows) == len(load_questions())
    assert result.provider == "offline"
    assert result.model is None
    for row in result.rows:
        assert row.answer.source == "offline"
        assert row.passed == (not row.problems)
    # dev questions were used to build the answerer, so they are a regression guard;
    # held-out and blind scores are reported, not asserted.
    assert result.score("dev") == (len([r for r in result.rows if r.split == "dev"]),) * 2
