"""Golden reports on a fixed synthetic data set.

The expected files live in fixtures/golden/. To regenerate them after an intended change,
run ``TALLY_UPDATE_GOLDEN=1 uv run pytest tests/reconcile/test_golden.py`` and review the
diff before committing.
"""

from __future__ import annotations

import datetime as dt
import os
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from tally.ingest import load_source
from tally.reconcile.engine import SourceInput
from tally.reconcile.model import Period, ReconReport
from tally.reconcile.report import reconcile, render_text, to_json
from tally.snapshot import load_bundled_sandbox
from tally.synth.generator import generate, write_output

from ..conftest import FIXTURES

GOLDEN = FIXTURES / "golden"
KINDS = {"gl": "gl", "bills": "bill", "receipts": "receipt"}


@pytest.fixture(scope="module")
def report(tmp_path_factory: pytest.TempPathFactory) -> ReconReport:
    out = generate(load_bundled_sandbox(), seed=1, difficulty="medium",
                   start=dt.date(2026, 3, 1), end=dt.date(2026, 3, 31))  # fmt: skip
    paths = write_output(out, tmp_path_factory.mktemp("golden"))
    loaded = {name: load_source(name, paths[name], name) for name in KINDS}
    sources = [
        SourceInput(name, kind, loaded[name].records, fingerprint=loaded[name].fingerprint)
        for name, kind in KINDS.items()
    ]
    bank = out.snapshot.bank_transactions(ZoneInfo("America/New_York"))
    period = Period(start=dt.date(2026, 3, 1), end=dt.date(2026, 3, 31))
    return reconcile(bank, sources, period=period, timezone="America/New_York")


def _check(name: str, actual: str) -> None:
    path: Path = GOLDEN / name
    if os.environ.get("TALLY_UPDATE_GOLDEN") == "1":
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(actual, encoding="utf-8")
    expected = path.read_text(encoding="utf-8")
    assert actual == expected, f"{name} changed; see the module docstring to regenerate"


def test_golden_text_report(report: ReconReport) -> None:
    _check("recon_seed1_medium_2026-03.txt", render_text(report, limit=10))


def test_golden_json_report(report: ReconReport) -> None:
    _check("recon_seed1_medium_2026-03.json", to_json(report))
