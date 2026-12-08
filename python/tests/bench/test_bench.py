"""Benchmark scoring and rendering."""

from __future__ import annotations

import datetime as dt
import json
from typing import Any

import pytest

from tally.bench.runner import (
    SMALL,
    BenchResult,
    _span,
    pct,
    render_markdown,
    run_bench,
    to_json,
)
from tally.bench.scoring import Tally, score_report
from tally.reconcile.engine import SourceInput
from tally.reconcile.report import reconcile
from tests.reconcile.factories import PERIOD, bank, rec


def test_tally_math() -> None:
    t = Tally(correct=8, predicted=10, found=8, actual=16)
    assert (t.precision_bps(), t.recall_bps()) == (8000, 5000)
    assert t.f1_bps() == 6153  # 2PR/(P+R) = 0.6153...
    assert Tally().precision_bps() is None
    assert Tally().f1_bps() is None
    assert Tally(correct=0, predicted=3, found=0, actual=2).f1_bps() == 0


def test_tally_with_separate_numerators() -> None:
    t = Tally(correct=9, predicted=10, found=3, actual=4)
    p, r = 9 / 10, 3 / 4
    assert t.f1_bps() == int(2 * p * r / (p + r) * 10000)


def test_pct_formatting() -> None:
    assert pct(None) == "n/a"
    assert pct(9958) == "99.5%"
    assert pct(10000) == "100.0%"
    assert pct(7) == "0.0%"
    assert pct(6666) == "66.6%"  # truncated, as the report says


def test_span_collapses_equal_values() -> None:
    assert _span([2132, 2132]) == "2132"
    assert _span([3850, 3965, 3900]) == "3850-3965"


def _truth(links: list[tuple[list[str], list[str]]], problems: list[dict[str, Any]],
           unmatched_bank: list[str], unmatched_recs: list[str]) -> dict[str, Any]:  # fmt: skip
    return {
        "sources": {
            "gl": {
                "expected_links": [{"bank_ids": b, "record_ids": r} for b, r in links],
                "expected_unmatched_bank": unmatched_bank,
                "expected_unmatched_records": unmatched_recs,
            }
        },
        "problems": problems,
    }


def test_score_counts_links_sets_and_traits() -> None:
    banks = [
        bank("b1", -1000, 5),
        bank("b2", -2000, 6, "Northwind"),
        bank("b3", -777, 7, "Lonely"),
        bank("b4", -5000, 9, "Globex"),
    ]
    recs = [
        rec("r1", -1000, 5),
        rec("r2", -2000, 9, "Northwind"),  # date shift of 3 days
        rec("r3", -4000, 15, "Initech"),  # books only
        rec("r4", -4950, 9, "Globex"),  # amount mismatch
    ]
    report = reconcile(banks, [SourceInput("gl", "gl", recs)], period=PERIOD, timezone="UTC")
    truth = _truth(
        links=[(["b1"], ["gl:r1"]), (["b2"], ["gl:r2"]), (["b4"], ["gl:r4"])],
        problems=[
            {"type": "date_shift", "source": "gl", "bank_ids": ["b2"], "record_ids": ["gl:r2"]},
            {"type": "missing_in_books", "source": "gl", "bank_ids": ["b3"], "record_ids": []},
            {"type": "missing_in_bank", "source": "gl", "bank_ids": [], "record_ids": ["gl:r3"]},
            {
                "type": "amount_mismatch",
                "source": "gl",
                "bank_ids": ["b4"],
                "record_ids": ["gl:r4"],
            },
        ],
        unmatched_bank=["b3"],
        unmatched_recs=["gl:r3"],
    )
    score = score_report(report, truth, banks, {"gl": recs})
    links = score.links["gl"]
    assert (links.correct, links.predicted, links.actual) == (3, 3, 3)
    for kind in ("date_shift", "missing_in_books", "missing_in_bank", "amount_mismatch"):
        t = score.problems[kind]
        assert (t.precision_bps(), t.recall_bps()) == (10000, 10000), kind
    assert score.problems["split_payment"].actual == 0


def test_identical_items_are_interchangeable() -> None:
    banks = [bank("b1", -500, 5), bank("b2", -500, 5)]
    recs = [rec("r1", -500, 5)]
    report = reconcile(banks, [SourceInput("gl", "gl", recs)], period=PERIOD, timezone="UTC")
    assert report.sources[0].matches[0].bank_ids == ["b1"]
    # The ground truth says r1 belongs to b2; b1 and b2 are indistinguishable.
    truth = _truth([(["b2"], ["gl:r1"])], [], ["b1"], [])
    score = score_report(report, truth, banks, {"gl": recs})
    assert score.links["gl"].correct == 1


def test_wrong_link_is_not_counted() -> None:
    banks = [bank("b1", -500, 5), bank("b2", -500, 6)]
    recs = [rec("r1", -500, 5)]
    report = reconcile(banks, [SourceInput("gl", "gl", recs)], period=PERIOD, timezone="UTC")
    truth = _truth([(["b2"], ["gl:r1"])], [], ["b1"], [])
    score = score_report(report, truth, banks, {"gl": recs})
    assert score.links["gl"].correct == 0


@pytest.fixture(scope="module")
def small() -> BenchResult:
    return run_bench(splits=SMALL, difficulties=("easy",), command="tally bench --small",
                     now=dt.datetime(2026, 12, 1, tzinfo=dt.UTC))  # fmt: skip


def test_small_bench_runs_and_scores_well(small: BenchResult) -> None:
    assert [(r.split, r.seed) for r in small.runs] == [("tuning", 1), ("held-out", 101)]
    for split in ("tuning", "held-out"):
        f1 = small.combined(split).overall_links().f1_bps()
        assert f1 is not None
        assert f1 >= 9500


def test_markdown_has_every_section(small: BenchResult) -> None:
    text = render_markdown(small, sections=[lambda _r: ["", "## Extra", ""]])
    assert text.startswith("# Benchmark\n")
    assert "Generated by `tally bench --small` on 2026-12-01 00:00 UTC" in text
    for heading in ("## Matched links", "## Problem types (tuning seeds)",
                    "## Problem types (held-out seeds)", "## Runtime", "## Extra",
                    "## How to read this"):  # fmt: skip
        assert heading in text
    assert "| missing_in_books | easy |" in text


def test_json_summary(small: BenchResult) -> None:
    data = json.loads(to_json(small))
    assert data["schema_version"] == "1.0"
    assert set(data["summary"]) == {"tuning", "held-out"}
    links = data["summary"]["held-out"]["easy"]["links"]
    assert links["actual"] > 0
    assert len(data["runs"]) == 2
