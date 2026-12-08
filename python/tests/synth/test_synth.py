"""Synthetic data: determinism, ground-truth integrity and planted problems."""

from __future__ import annotations

import random
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from tally.ingest import load_source
from tally.snapshot import Snapshot, load_bundled_sandbox, load_snapshot
from tally.synth.generator import (
    ANOMALIES,
    RECON_PROBLEMS,
    SynthOutput,
    generate,
    write_output,
)
from tally.synth.variants import LEVELS, make_variant


@pytest.fixture(scope="module")
def sandbox() -> Snapshot:
    return load_bundled_sandbox()


@pytest.fixture(scope="module")
def medium(sandbox: Snapshot) -> SynthOutput:
    return generate(sandbox, seed=7, difficulty="medium")


def _write(out: SynthOutput, directory: Path) -> dict[str, bytes]:
    paths = write_output(out, directory)
    return {role: path.read_bytes() for role, path in paths.items()}


def test_same_seed_gives_byte_identical_files(sandbox: Snapshot, tmp_path: Path) -> None:
    first = _write(generate(sandbox, seed=3, difficulty="hard"), tmp_path / "a")
    second = _write(generate(sandbox, seed=3, difficulty="hard"), tmp_path / "b")
    assert first == second


def test_different_seeds_differ(sandbox: Snapshot, tmp_path: Path) -> None:
    a = _write(generate(sandbox, seed=1), tmp_path / "a")
    b = _write(generate(sandbox, seed=2), tmp_path / "b")
    assert a["gl"] != b["gl"]
    assert a["ground_truth"] != b["ground_truth"]


def test_bad_arguments_are_rejected(sandbox: Snapshot) -> None:
    with pytest.raises(ValueError, match="unknown difficulty"):
        generate(sandbox, seed=1, difficulty="impossible")
    with pytest.raises(ValueError, match="end must not be before start"):
        generate(sandbox, seed=1, start=date(2026, 2, 1), end=date(2026, 1, 1))


def test_ground_truth_references_only_existing_ids(medium: SynthOutput) -> None:
    truth = medium.ground_truth
    bank_ids = {t.id for t in medium.snapshot.transactions}
    record_ids = {
        "gl": {f"gl:{r.record_id}" for r in medium.gl},
        "bills": {f"bills:{r.record_id}" for r in medium.bills},
        "receipts": {f"receipts:{r.record_id}" for r in medium.receipts},
    }
    for problem in truth["problems"]:
        assert set(problem["bank_ids"]) <= bank_ids
        assert set(problem["record_ids"]) <= record_ids[problem["source"]]
    for anomaly in truth["anomalies"]:
        assert set(anomaly["transaction_ids"]) <= bank_ids
    for source, exp in truth["sources"].items():
        for link in exp["expected_links"]:
            assert set(link["bank_ids"]) <= bank_ids
            assert set(link["record_ids"]) <= record_ids[source]
        assert set(exp["expected_unmatched_bank"]) <= bank_ids
        assert set(exp["expected_unmatched_records"]) <= record_ids[source]


def test_every_record_and_covered_bank_item_is_accounted_for_once(medium: SynthOutput) -> None:
    truth = medium.ground_truth
    rows = {"gl": medium.gl, "bills": medium.bills, "receipts": medium.receipts}
    for source, exp in truth["sources"].items():
        linked_records = [r for link in exp["expected_links"] for r in link["record_ids"]]
        all_records = linked_records + exp["expected_unmatched_records"]
        assert Counter(all_records) == Counter(f"{source}:{r.record_id}" for r in rows[source])
        linked_bank = [b for link in exp["expected_links"] for b in link["bank_ids"]]
        all_bank = linked_bank + exp["expected_unmatched_bank"]
        assert len(all_bank) == len(set(all_bank)) == exp["covered_bank_count"]


def test_every_problem_type_is_planted(medium: SynthOutput) -> None:
    kinds = Counter(p["type"] for p in medium.ground_truth["problems"])
    for kind in RECON_PROBLEMS:
        assert kinds[kind] >= 2, kind
    anomaly_kinds = Counter(a["type"] for a in medium.ground_truth["anomalies"])
    for kind in ANOMALIES:
        assert anomaly_kinds[kind] >= 1, kind


def _problems(out: SynthOutput, kind: str, source: str = "gl") -> list[dict[str, Any]]:
    return [p for p in out.ground_truth["problems"] if p["type"] == kind and p["source"] == source]


def test_planted_problems_are_visible_in_the_files(medium: SynthOutput) -> None:
    bank = {t.id: t for t in medium.snapshot.transactions}
    gl = {f"gl:{r.record_id}": r for r in medium.gl}

    for p in _problems(medium, "amount_mismatch"):
        (rid,) = p["record_ids"]
        (bid,) = p["bank_ids"]
        assert gl[rid].amount == p["detail"]["book_cents"] != bank[bid].amount.amount

    for p in _problems(medium, "vendor_variant"):
        (rid,) = p["record_ids"]
        assert gl[rid].vendor == p["detail"]["variant"] != p["detail"]["original"]

    for p in _problems(medium, "split_payment"):
        (bid,) = p["bank_ids"]
        assert len(p["record_ids"]) == p["detail"]["parts"] >= 2
        assert sum(gl[r].amount for r in p["record_ids"]) == bank[bid].amount.amount

    for p in _problems(medium, "batched_entry"):
        (rid,) = p["record_ids"]
        assert len(p["bank_ids"]) == p["detail"]["parts"] >= 2
        assert gl[rid].amount == sum(bank[b].amount.amount for b in p["bank_ids"])

    for p in _problems(medium, "duplicate_entry"):
        (rid,) = p["record_ids"]
        original = gl[p["detail"]["duplicate_of"]]
        dup = gl[rid]
        assert (dup.date, dup.vendor, dup.amount) == (
            original.date,
            original.vendor,
            original.amount,
        )

    linked_bank = {b for r in medium.gl for b in r.bank_ids}
    for p in _problems(medium, "missing_in_books"):
        assert not set(p["bank_ids"]) & linked_bank
    for p in _problems(medium, "missing_in_bank"):
        (rid,) = p["record_ids"]
        assert gl[rid].bank_ids == []


def test_date_shift_moves_the_book_date(medium: SynthOutput) -> None:
    gl = {f"gl:{r.record_id}": r for r in medium.gl}
    tz = ZoneInfo(medium.ground_truth["timezone"])
    bank = {t.id: t for t in medium.snapshot.bank_transactions(tz)}
    shifts = _problems(medium, "date_shift")
    assert shifts
    for p in shifts:
        (rid,) = p["record_ids"]
        (bid,) = p["bank_ids"]
        days = p["detail"]["days"]
        assert days != 0
        # The unshifted book date is the bank date, or the posting date for some ACH rows.
        bases = {bank[bid].date, bank[bid].posted_date}
        assert any(base is not None and (gl[rid].date - base).days == days for base in bases)


def test_anomalies_are_in_the_bank_data(medium: SynthOutput, sandbox: Snapshot) -> None:
    original_ids = {t.id for t in sandbox.transactions}
    bank = {t.id: t for t in medium.snapshot.transactions}
    for a in medium.ground_truth["anomalies"]:
        if a["type"] == "subscription_price_change":
            (tid,) = a["transaction_ids"]
            assert tid in original_ids
            assert bank[tid].amount.amount == a["detail"]["new_cents"]
            assert a["detail"]["new_cents"] != a["detail"]["previous_cents"]
        elif a["type"] == "duplicate_charge":
            first, second = (bank[t] for t in a["transaction_ids"])
            assert first.amount == second.amount
            assert first.counterparty_name == second.counterparty_name
        else:
            (tid,) = a["transaction_ids"]
            assert tid not in original_ids
    new_vendors = {a["detail"]["vendor"] for a in medium.ground_truth["anomalies"]
                   if a["type"] == "new_vendor"}  # fmt: skip
    assert not new_vendors & {t.counterparty_name for t in sandbox.transactions}


def test_round_number_and_spike_amounts(medium: SynthOutput) -> None:
    bank = {t.id: t for t in medium.snapshot.transactions}
    for a in medium.ground_truth["anomalies"]:
        (tid, *_) = a["transaction_ids"]
        if a["type"] == "round_number":
            assert bank[tid].amount.amount % 500000 == 0
        if a["type"] == "amount_spike":
            assert abs(bank[tid].amount.amount) > 2 * a["detail"]["median_cents"]


def test_harder_difficulty_plants_more_problems(sandbox: Snapshot) -> None:
    counts = {
        level: Counter(p["type"] for p in generate(sandbox, seed=5, difficulty=level)
                       .ground_truth["problems"])
        for level in ("easy", "medium", "hard")
    }  # fmt: skip
    for kind in ("missing_in_books", "amount_mismatch", "date_shift", "vendor_variant"):
        assert counts["easy"][kind] < counts["medium"][kind] < counts["hard"][kind], kind


def test_generated_files_parse_through_the_adapters(medium: SynthOutput, tmp_path: Path) -> None:
    paths = write_output(medium, tmp_path)
    for source, rows in (("gl", medium.gl), ("bills", medium.bills),
                         ("receipts", medium.receipts)):  # fmt: skip
        result = load_source(source, paths[source], source)
        assert result.errors == []
        assert len(result.records) == len(rows)
        by_id = {r.record_id: r for r in result.records}
        for row in rows:
            rec = by_id[f"{source}:{row.record_id}"]
            assert rec.amount.amount == row.amount
            assert rec.vendor == row.vendor
    snap = load_snapshot(paths["snapshot"])
    assert len(snap.transactions) == len(medium.snapshot.transactions)


def test_period_bounds_are_respected(sandbox: Snapshot) -> None:
    out = generate(sandbox, seed=9, start=date(2026, 6, 1), end=date(2026, 8, 31))
    assert out.ground_truth["period"] == {"start": "2026-06-01", "end": "2026-08-31"}
    for row in out.gl:
        if not row.bank_ids:
            assert date(2026, 6, 1) <= row.date <= date(2026, 8, 31)


@pytest.mark.parametrize("level", sorted(LEVELS))
def test_variants_differ_from_the_original(level: int) -> None:
    rng = random.Random(level)
    for name in ("Amazon Web Services", "Notion", "WeWork Hudson Yards", "Figma, Inc."):
        for _ in range(20):
            assert make_variant(name, level, rng) != name


def test_variants_are_deterministic() -> None:
    a = [make_variant("Google Cloud Platform", 3, random.Random(11)) for _ in range(5)]
    b = [make_variant("Google Cloud Platform", 3, random.Random(11)) for _ in range(5)]
    assert a == b
