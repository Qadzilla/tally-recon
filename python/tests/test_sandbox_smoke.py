"""The one test that touches the network: `tally fetch` against the live Rho sandbox.

Opt-in and excluded by default (and in CI): run with ``uv run pytest -m sandbox``.
The sandbox accepts any non-empty token, so none is needed.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tally.cli.main import app


@pytest.mark.sandbox
def test_fetch_and_reconcile_flow_on_the_live_sandbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("RHO_API_TOKEN", raising=False)
    monkeypatch.setenv("TALLY_AI", "offline")
    runner = CliRunner()
    fetched = runner.invoke(app, ["--dir", str(tmp_path), "fetch", "--json"])
    assert fetched.exit_code == 0, fetched.output
    doc = json.loads(fetched.stdout)
    assert doc["environment"] == "sandbox"
    assert doc["transactions"] > 0
    assert doc["accounts"] > 0
    alerts = runner.invoke(app, ["--dir", str(tmp_path), "alerts", "--json"])
    assert alerts.exit_code == 0, alerts.output
    asked = runner.invoke(app, ["--dir", str(tmp_path), "ask", "How much cash do we have?"])
    assert asked.exit_code == 0, asked.output
    assert "Cash on hand is $" in asked.stdout
