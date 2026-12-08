"""The stored expected answers for the Q&A evaluation match the independent oracle."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType

from tests.conftest import REPO_ROOT


def _oracle() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "qa_oracle", REPO_ROOT / "scripts" / "qa_oracle.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_expected_answers_are_current(tmp_path: Path) -> None:
    oracle = _oracle()
    result = oracle.compute(oracle.build_workspace(tmp_path / "demo"))
    stored = json.loads(oracle.EXPECTED.read_text())
    assert result == stored, "run: uv --project python run python scripts/qa_oracle.py --write"


def test_oracle_period_rules(tmp_path: Path) -> None:
    oracle = _oracle()
    o = oracle.Oracle(oracle.build_workspace(tmp_path / "demo"))
    assert str(o.as_of) == "2026-11-30"
    assert [str(d) for d in o.period({"period": "last_month"})] == ["2026-10-01", "2026-10-31"]
    assert [str(d) for d in o.period({"period": "last_30_days"})] == ["2026-11-01", "2026-11-30"]
    assert [str(d) for d in o.period({"period": "2026-02"})] == ["2026-02-01", "2026-02-28"]
    assert [str(d) for d in o.period({"period": "2026"})] == ["2026-01-01", "2026-11-30"]
    assert o.vendor_ok("OpenAI ChatGPT Team", "OpenAI")
    assert not o.vendor_ok("OpenAIX", "OpenAI")
