"""Run the benchmark over seeds and difficulties and render docs/benchmark.md.

Seeds are split in two. Tuning seeds (1-5) are the only ones looked at while changing
the matcher. Held-out seeds (101-105) are reported separately as the honest estimate.
"""

from __future__ import annotations

import datetime as dt
import json
import platform
import statistics
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from tally import __version__
from tally.bench.scoring import LINK_TRAITS, PROBLEM_TYPES, SET_TYPES, Score, Tally, score_report
from tally.ingest import load_source
from tally.reconcile.engine import SourceInput
from tally.reconcile.model import Period
from tally.reconcile.report import reconcile
from tally.snapshot import Snapshot, load_bundled_sandbox
from tally.synth.generator import generate, write_output

SPLITS: dict[str, tuple[int, ...]] = {
    "tuning": (1, 2, 3, 4, 5),
    "held-out": (101, 102, 103, 104, 105),
}
DIFFICULTIES = ("easy", "medium", "hard")
SMALL: dict[str, tuple[int, ...]] = {"tuning": (1,), "held-out": (101,)}
KINDS = {"gl": "gl", "bills": "bill", "receipts": "receipt"}
BENCH_SCHEMA_VERSION = "1.0"


@dataclass
class RunResult:
    split: str
    seed: int
    difficulty: str
    score: Score
    ingest_ms: int
    reconcile_ms: int
    bank_count: int
    record_count: int
    extras: dict[str, Any] = field(default_factory=dict)


@dataclass
class BenchResult:
    runs: list[RunResult]
    generated_at: str
    command: str

    def combined(self, split: str, difficulty: str | None = None) -> Score:
        total = Score()
        for r in self.runs:
            if r.split == split and (difficulty is None or r.difficulty == difficulty):
                total.add(r.score)
        return total

    def splits(self) -> list[str]:
        return [s for s in SPLITS if any(r.split == s for r in self.runs)]

    def difficulties(self) -> list[str]:
        return [d for d in DIFFICULTIES if any(r.difficulty == d for r in self.runs)]


RunHook = Callable[[Snapshot, dict[str, Any], RunResult], None]


def run_one(
    snapshot: Snapshot, *, split: str, seed: int, difficulty: str, workdir: Path,
    hooks: tuple[RunHook, ...] = (),
) -> RunResult:  # fmt: skip
    out = generate(snapshot, seed=seed, difficulty=difficulty)
    paths = write_output(out, workdir / f"{split}-{seed}-{difficulty}")
    truth = out.ground_truth
    start = time.perf_counter_ns()
    loaded = {name: load_source(name, paths[name], name) for name in KINDS}
    ingest_ns = time.perf_counter_ns() - start
    tz = ZoneInfo(truth["timezone"])
    bank = out.snapshot.bank_transactions(tz)
    sources = [SourceInput(name, kind, loaded[name].records) for name, kind in KINDS.items()]
    period = Period.model_validate(truth["period"])
    start = time.perf_counter_ns()
    report = reconcile(bank, sources, period=period, timezone=truth["timezone"])
    recon_ns = time.perf_counter_ns() - start
    records = {name: loaded[name].records for name in KINDS}
    result = RunResult(
        split=split,
        seed=seed,
        difficulty=difficulty,
        score=score_report(report, truth, bank, records),
        ingest_ms=ingest_ns // 1_000_000,
        reconcile_ms=recon_ns // 1_000_000,
        bank_count=sum(1 for b in bank if period.contains(b.date)),
        record_count=sum(len(v) for v in records.values()),
    )
    for hook in hooks:
        hook(out.snapshot, truth, result)
    return result


def run_bench(
    *,
    splits: dict[str, tuple[int, ...]] | None = None,
    difficulties: tuple[str, ...] = DIFFICULTIES,
    command: str = "tally bench",
    hooks: tuple[RunHook, ...] = (),
    progress: Callable[[str], None] | None = None,
    now: dt.datetime | None = None,
) -> BenchResult:
    snapshot = load_bundled_sandbox()
    runs = []
    with tempfile.TemporaryDirectory(prefix="tally-bench-") as tmp:
        for split, seeds in (splits or SPLITS).items():
            for difficulty in difficulties:
                for seed in seeds:
                    if progress:
                        progress(f"{split} seed {seed} {difficulty}")
                    runs.append(run_one(snapshot, split=split, seed=seed, difficulty=difficulty,
                                        workdir=Path(tmp), hooks=hooks))  # fmt: skip
    stamp = (now or dt.datetime.now(dt.UTC)).strftime("%Y-%m-%d %H:%M UTC")
    return BenchResult(runs=runs, generated_at=stamp, command=command)


# -- rendering -----------------------------------------------------------------------


def pct(bps: int | None) -> str:
    """Basis points as a percentage with one decimal (truncated), or n/a."""
    if bps is None:
        return "n/a"
    return f"{bps // 100}.{(bps % 100) // 10}%"


def _span(values: list[int]) -> str:
    """``"5"`` when every value is 5, else ``"3-5"``."""
    low, high = min(values), max(values)
    return str(low) if low == high else f"{low}-{high}"


def _row(cells: list[str]) -> str:
    return "| " + " | ".join(cells) + " |"


def _tally_cells(t: Tally) -> list[str]:
    return [pct(t.precision_bps()), pct(t.recall_bps()), pct(t.f1_bps()),
            f"{t.found}/{t.actual}"]  # fmt: skip


Section = Callable[[BenchResult], list[str]]


def render_markdown(result: BenchResult, sections: Sequence[Section] = ()) -> str:
    """Render the benchmark. ``sections`` add parts (for example, alert scores)."""
    lines = [
        "# Benchmark",
        "",
        f"Generated by `{result.command}` on {result.generated_at}. Do not edit by hand;",
        "re-run the command to update it.",
        "",
        f"- Tally {__version__}, Python {sys.version.split()[0]}, {platform.system()} "
        f"{platform.machine()}",
        "- Bank data: the recorded Rho sandbox snapshot bundled with the package, with "
        "planted anomalies added per seed.",
        "- Books: synthetic ledger, bills and receipts generated per seed with planted "
        "problems (`tally synth`).",
        f"- Seeds: tuning {', '.join(str(s) for s in SPLITS['tuning'])}; held-out "
        f"{', '.join(str(s) for s in SPLITS['held-out'])}. Matcher changes were evaluated "
        "on tuning seeds only.",
        f"- Runs in this file: {len(result.runs)}.",
        "",
        "## Matched links",
        "",
        "Precision and recall of predicted matches against the ground-truth links, all "
        "sources combined.",
        "",
        _row(["Split", "Difficulty", "Precision", "Recall", "F1", "Found"]),
        _row(["---"] * 6),
    ]
    for split in result.splits():
        for diff in result.difficulties():
            t = result.combined(split, diff).overall_links()
            lines.append(_row([split, diff, *_tally_cells(t)]))
    for split in result.splits():
        lines += [
            "",
            f"## Problem types ({split} seeds)",
            "",
            _row(["Problem", "Difficulty", "Precision", "Recall", "F1", "Found"]),
            _row(["---"] * 6),
        ]
        for kind in PROBLEM_TYPES:
            for diff in result.difficulties():
                t = result.combined(split, diff).problems.get(kind, Tally())
                lines.append(_row([kind, diff, *_tally_cells(t)]))
    for section in sections:
        lines += section(result)
    recon = [r.reconcile_ms for r in result.runs]
    ingest = [r.ingest_ms for r in result.runs]
    sizes = [r.bank_count for r in result.runs]
    recs = [r.record_count for r in result.runs]
    lines += [
        "",
        "## Runtime",
        "",
        f"Per run: {_span(sizes)} bank transactions in the period and "
        f"{_span(recs)} records across three sources.",
        "",
        _row(["Step", "Median ms", "Max ms"]),
        _row(["---"] * 3),
        _row(["Ingest (3 CSV files)", str(int(statistics.median(ingest))), str(max(ingest))]),
        _row(["Reconcile (3 sources)", str(int(statistics.median(recon))), str(max(recon))]),
        "",
        "Times are wall-clock on the machine named above and vary between machines.",
        "",
        "## How to read this",
        "",
        "- Links: a predicted match is correct if the ground truth has the same bank ids "
        "and record ids. Items that cannot be told apart (same date, amount and vendor) "
        "are interchangeable.",
        f"- {', '.join(SET_TYPES)}: predicted is the set of unmatched items the engine "
        "reports (duplicates are those flagged `possible_duplicate`); actual is the set "
        "planted.",
        f"- {', '.join(LINK_TRAITS)}: recall is the share of planted links of that type "
        "found exactly; precision is the share of correct links among matches that show "
        "the trait (an amount difference, a date difference, vendor similarity below 100, "
        "a split, a batch).",
        "- The data is synthetic. Real exports are messier (memo conventions, partial "
        "refunds, multi-currency); these numbers measure the planted problem types only.",
        "- Hard difficulty shifts some dates by 8 days, beyond the default 7-day window, "
        "so those are expected misses.",
        "- Percentages are truncated to one decimal, never rounded up: 2/3 is shown as 66.6%.",
        "",
    ]
    return "\n".join(lines)


def to_json(result: BenchResult) -> str:
    body = {
        "schema_version": BENCH_SCHEMA_VERSION,
        "generated_at": result.generated_at,
        "command": result.command,
        "runs": [
            {
                "split": r.split,
                "seed": r.seed,
                "difficulty": r.difficulty,
                "ingest_ms": r.ingest_ms,
                "reconcile_ms": r.reconcile_ms,
                "links": {k: t.as_dict() for k, t in r.score.links.items()},
                "problems": {k: t.as_dict() for k, t in r.score.problems.items()},
                "extras": r.extras,
            }
            for r in result.runs
        ],
        "summary": {
            split: {
                diff: {
                    "links": result.combined(split, diff).overall_links().as_dict(),
                    "problems": {
                        k: t.as_dict() for k, t in result.combined(split, diff).problems.items()
                    },
                }
                for diff in result.difficulties()
            }
            for split in result.splits()
        },
    }
    return json.dumps(body, indent=2, sort_keys=True) + "\n"
