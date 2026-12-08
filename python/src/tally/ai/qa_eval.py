"""Run the Q&A evaluation set and grade the answers.

Questions: ``tally/data/qa_eval.yaml``. Expected answers: ``tally/data/qa_eval_expected.json``,
computed by ``scripts/qa_oracle.py`` without Tally's Q&A code. The evaluation runs on a
freshly built demo workspace (seed 1, medium), so it needs no network and no files.

A question passes when:

- ``refuse``: the answer is a refusal;
- ``answer``: the answer is not a refusal, every expected figure appears in it (rounded
  no further than the text shows), and, where the expected answer has supporting IDs and
  calls for citations, at least one supporting ID is cited.

Citation precision (the share of cited transaction IDs that are supporting IDs) is
reported but does not decide pass or fail: listing a real alert that the oracle does not
consider (for example one already present in the base data) is not wrong.
"""

from __future__ import annotations

import datetime as dt
import json
import tempfile
import time
from dataclasses import dataclass, field
from decimal import Decimal
from importlib import resources
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml

from tally.ai.provider import LLMProvider
from tally.ai.qa import Answer, ask
from tally.ai.tools import QAData
from tally.ai.validators import FactIndex, check_claim, extract_claims
from tally.demo import create_demo

EVAL_SEED = 1
EVAL_DIFFICULTY = "medium"
SPLITS = ("dev", "held-out", "blind")


@dataclass(frozen=True)
class Graded:
    id: str
    split: str
    question: str
    expected_kind: str
    answer: Answer
    passed: bool
    problems: list[str]
    cited: int
    cited_supporting: int
    seconds: float


@dataclass
class EvalResult:
    provider: str
    model: str | None
    command: str
    generated_at: dt.datetime
    rows: list[Graded] = field(default_factory=list)

    def score(self, split: str | None = None, kind: str | None = None) -> tuple[int, int]:
        rows = [r for r in self.rows if (split is None or r.split == split)
                and (kind is None or r.expected_kind == kind)]  # fmt: skip
        return sum(r.passed for r in rows), len(rows)


def load_questions() -> list[dict[str, Any]]:
    text = (resources.files("tally.data") / "qa_eval.yaml").read_text(encoding="utf-8")
    questions: list[dict[str, Any]] = yaml.safe_load(text)["questions"]
    return questions


def load_expected() -> dict[str, Any]:
    text = (resources.files("tally.data") / "qa_eval_expected.json").read_text(encoding="utf-8")
    expected: dict[str, Any] = json.loads(text)
    return expected


def _figure_index(figure: dict[str, Any]) -> tuple[str, FactIndex]:
    index = FactIndex()
    if "money_cents" in figure:
        index.money_cents.add(int(figure["money_cents"]))
        return f"${Decimal(figure['money_cents']) / 100:,.2f}", index
    if "number" in figure:
        index.numbers.add(Decimal(figure["number"]))
        return str(figure["number"]), index
    day = dt.date.fromisoformat(figure["date"])
    index.dates.add(day)
    return figure["date"], index


def figure_present(text: str, figure: dict[str, Any]) -> bool:
    _label, index = _figure_index(figure)
    return any(check_claim(c, index) is None for c in extract_claims(text))


def grade(answer: Answer, expected: dict[str, Any]) -> tuple[bool, list[str], int, int]:
    support = set(expected.get("support_ids", []))
    cited = [c for c in answer.citations if not c.startswith(("a_", "m_"))]
    good = sum(1 for c in cited if c in support)
    if expected["kind"] == "refuse":
        return answer.refused, [] if answer.refused else ["expected a refusal"], len(cited), good
    problems: list[str] = []
    if answer.refused:
        problems.append("refused a question the data can answer")
    for figure in expected.get("figures", []):
        if not figure_present(answer.text, figure):
            problems.append(f"missing expected figure {_figure_index(figure)[0]}")
    if expected.get("cite") and support and good == 0:
        problems.append("cites none of the supporting IDs")
    return not problems, problems, len(cited), good


def eval_data(root: Path) -> QAData:
    ws = create_demo(root, seed=EVAL_SEED, difficulty=EVAL_DIFFICULTY)
    report = ws.run()
    tz = ZoneInfo(ws.config().timezone)
    return QAData(ws.snapshot(), tz, report=report)


def run_eval(
    provider: LLMProvider, *, command: str = "tally eval qa", now: dt.datetime | None = None
) -> EvalResult:
    questions = load_questions()
    expected = load_expected()["expected"]
    result = EvalResult(provider.name, provider.model, command, now or dt.datetime.now(dt.UTC))
    with tempfile.TemporaryDirectory() as tmp:
        data = eval_data(Path(tmp) / "demo")
        for q in questions:
            started = time.perf_counter()
            answer = ask(data, q["question"], provider)
            seconds = time.perf_counter() - started
            exp = expected[q["id"]]
            passed, problems, cited, good = grade(answer, exp)
            result.rows.append(Graded(q["id"], q["split"], q["question"], exp["kind"], answer,
                                      passed, problems, cited, good, seconds))  # fmt: skip
    return result


def _pct(passed: int, total: int) -> str:
    if total == 0:
        return "n/a"
    tenths = (passed * 1000 + total // 2) // total
    return f"{tenths // 10}.{tenths % 10}%"


def render_markdown(result: EvalResult) -> str:
    model = f" ({result.model})" if result.model else ""
    lines = [
        "# Q&A evaluation",
        "",
        f"Generated by `{result.command}` on {result.generated_at:%Y-%m-%d %H:%M} UTC with the "
        f"`{result.provider}` provider{model}. Do not edit by hand.",
        "",
        f"{len(result.rows)} questions about the demo workspace (seed 1, medium). Expected "
        "answers come from `scripts/qa_oracle.py`, which computes them from the raw files "
        "without Tally's Q&A code.",
        "",
        "- **dev**: used while building the offline answerer.",
        "- **held-out**: committed before the answerer was written and not used to tune it, "
        "but written by the same author, so not blind.",
        "- **blind**: written by a separate agent that never saw the answerer's code; "
        "committed before the answerer was run on them, and the answerer was not changed "
        "in response. This is the most honest number here.",
        "",
        "## Score",
        "",
        "| Split | Answerable | Refusals | All |",
        "| --- | --- | --- | --- |",
    ]
    for split in (*SPLITS, None):
        cells = []
        for kind in ("answer", "refuse", None):
            p, n = result.score(split, kind)
            cells.append(f"{p}/{n} ({_pct(p, n)})")
        lines.append(f"| {split or 'all'} | " + " | ".join(cells) + " |")
    cited = sum(r.cited for r in result.rows)
    good = sum(r.cited_supporting for r in result.rows)
    lines += [
        "",
        f"Citation precision: {good}/{cited} cited transaction IDs ({_pct(good, cited)}) are "
        "supporting IDs for the question.",
        "",
        "## Questions",
        "",
        "| ID | Split | Question | Expected | Result | Problems |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for r in result.rows:
        status = "pass" if r.passed else "FAIL"
        problems = "; ".join(r.problems) or ""
        lines.append(f"| {r.id} | {r.split} | {r.question} | {r.expected_kind} | {status} | "
                     f"{problems} |")  # fmt: skip
    failed = [r for r in result.rows if not r.passed]
    if failed:
        lines += ["", "## Failed answers", ""]
        for r in failed:
            lines += [f"**{r.id}**: {r.question}", "", "> " + r.answer.text.replace("\n", "\n> "),
                      ""]  # fmt: skip
    lines += [
        "",
        "## How to read this",
        "",
        "- The offline answerer recognises fixed question shapes; it refuses anything else. "
        "A refusal of an answerable question counts as a failure.",
        "- Passing requires every expected figure, at the precision the answer writes it, and "
        "at least one supporting ID where the question is about specific transactions.",
        "- Re-run with `tally eval qa --write docs/qa-eval.md`; with `TALLY_AI=claude` and an "
        "API key, the model path is evaluated instead.",
    ]
    return "\n".join(lines) + "\n"


def to_json(result: EvalResult) -> str:
    doc = {
        "schema_version": "1.0",
        "provider": result.provider,
        "model": result.model,
        "command": result.command,
        "generated_at": result.generated_at.isoformat(),
        "score": {
            split or "all": dict(zip(("passed", "total"), result.score(split), strict=True))
            for split in (*SPLITS, None)
        },
        "questions": [
            {"id": r.id, "split": r.split, "expected": r.expected_kind, "passed": r.passed,
             "problems": r.problems, **r.answer.to_dict()}
            for r in result.rows
        ],
    }  # fmt: skip
    return json.dumps(doc, indent=2) + "\n"
