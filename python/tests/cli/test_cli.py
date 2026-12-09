"""The `tally` command line, run in-process on real workspaces. Only Rho HTTP is replayed."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner, Result

from tally import __version__, routine
from tally.cli import main as cli
from tally.rho.client import BASE_URLS, RhoClient, RhoEnvironment, RhoError
from tally.rho.recording import ReplayTransport
from tally.rho.redact import Token
from tests.conftest import CASSETTES, fake_secret

runner = CliRunner()


@pytest.fixture(autouse=True)
def _offline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TALLY_AI", "offline")
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "RHO_API_TOKEN", "TALLY_DIR"):
        monkeypatch.delenv(name, raising=False)


def tally(root: Path, *args: str) -> Result:
    return runner.invoke(cli.app, ["--dir", str(root), *args])


def ok_json(root: Path, *args: str) -> dict[str, Any]:
    result = tally(root, *args, "--json")
    assert result.exit_code == 0, result.output
    doc: dict[str, Any] = json.loads(result.stdout)
    return doc


@pytest.fixture(scope="module")
def demo_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("cli-demo")
    result = runner.invoke(cli.app, ["--dir", str(root), "demo"], env={"TALLY_AI": "offline"})
    assert result.exit_code == 0, result.output
    return root


@pytest.fixture
def fresh_demo(demo_root: Path, tmp_path: Path) -> Path:
    """A private copy of the demo workspace for tests that change it."""
    root = tmp_path / "demo"
    shutil.copytree(demo_root, root)
    return root


def test_version() -> None:
    result = runner.invoke(cli.app, ["--version"])
    assert result.exit_code == 0
    assert result.stdout.strip() == f"tally {__version__}"


def test_demo_text_and_refuses_to_overwrite(demo_root: Path, tmp_path: Path) -> None:
    result = tally(tmp_path, "demo", "--seed", "2", "--difficulty", "easy")
    assert result.exit_code == 0, result.output
    assert "Created a demo workspace" in result.stdout
    assert "totals balance" in result.stdout
    again = tally(tmp_path, "demo")
    assert again.exit_code == cli.EXIT_USAGE
    assert "already exists; pass --force" in again.stderr
    assert tally(tmp_path, "demo", "--force").exit_code == 0


def test_demo_json(tmp_path: Path) -> None:
    doc = ok_json(tmp_path, "demo", "--difficulty", "hard")
    assert doc["schema_version"] == cli.CLI_SCHEMA_VERSION
    assert doc["summary"]["balanced"] is True
    assert set(doc["summary"]["sources"]) == {"gl", "bills", "receipts"}


def test_reconcile_text_json_and_period(fresh_demo: Path) -> None:
    text = tally(fresh_demo, "reconcile", "--limit", "2")
    assert text.exit_code == 0, text.output
    assert "Reconciliation 2025-12-01 to 2026-11-30" in text.stdout
    assert "more (use --json)" in text.stdout
    report = ok_json(fresh_demo, "reconcile", "--start", "2026-01-01", "--end", "2026-03-31")
    assert report["period"] == {"start": "2026-01-01", "end": "2026-03-31"}
    assert report["balanced"] is True
    half = tally(fresh_demo, "reconcile", "--start", "2026-01-01")
    assert half.exit_code == cli.EXIT_USAGE
    assert "give both --start and --end" in half.stderr


def test_review_accept_and_reject_persist(fresh_demo: Path) -> None:
    queue = ok_json(fresh_demo, "review", "list")
    first, second = queue["matches"][0]["id"], queue["matches"][1]["id"]
    accepted = ok_json(fresh_demo, "review", "accept", first, "--note", "invoice checked")
    assert accepted["decision"]["verdict"] == "accept"
    assert accepted["decision"]["note"] == "invoice checked"
    rejected = tally(fresh_demo, "review", "reject", second, "--no-rerun")
    assert rejected.exit_code == 0, rejected.output
    assert "applies from the next `tally reconcile`" in rejected.stdout
    tally(fresh_demo, "reconcile")
    after = ok_json(fresh_demo, "review", "list")
    ids = {m["id"] for m in after["matches"]}
    assert first not in ids
    assert second not in ids
    assert after["decisions"] == {"accept": 1, "reject": 1}
    report = ok_json(fresh_demo, "reconcile")
    statuses = {m["id"]: m["status"] for s in report["sources"] for m in s["matches"]}
    assert statuses[first] == "accepted"
    assert second not in statuses
    text = tally(fresh_demo, "review", "list", "--source", "bills")
    assert "Decisions recorded so far: 1 accepted, 1 rejected." in text.stdout


def test_review_unknown_match(fresh_demo: Path) -> None:
    result = tally(fresh_demo, "review", "accept", "m_0000000000000000")
    assert result.exit_code == cli.EXIT_USAGE
    assert "no match 'm_0000000000000000'" in result.stderr


def test_audit_verify_and_tampering(fresh_demo: Path) -> None:
    ok = tally(fresh_demo, "audit", "verify")
    assert ok.exit_code == 0, ok.output
    assert ok.stdout.strip().endswith("verified")
    log = fresh_demo / ".tally" / "audit.jsonl"
    lines = log.read_text().splitlines()
    lines[0] = lines[0].replace('"run_started"', '"run_startex"')
    log.write_text("\n".join(lines) + "\n")
    bad = tally(fresh_demo, "audit", "verify", "--json")
    assert bad.exit_code == cli.EXIT_PROBLEM
    doc = json.loads(bad.stdout)
    assert doc["ok"] is False
    assert any(c.startswith("FAIL audit chain") for c in doc["checks"])


def test_alerts(demo_root: Path) -> None:
    every = ok_json(demo_root, "alerts")
    assert every["count"] == len(every["alerts"]) > 0
    dupes = ok_json(demo_root, "alerts", "--type", "duplicate_charge")
    assert dupes["count"] > 0
    assert {a["type"] for a in dupes["alerts"]} == {"duplicate_charge"}
    high = ok_json(demo_root, "alerts", "--severity", "high")
    assert {a["severity"] for a in high["alerts"]} == {"high"}
    text = tally(demo_root, "alerts", "--limit", "2")
    assert f"{every['count']} alert(s), showing 2" in text.stdout
    none = tally(demo_root, "alerts", "--type", "no_such_type")
    assert none.stdout.strip() == "No alerts."
    bad = tally(demo_root, "alerts", "--severity", "urgent")
    assert bad.exit_code == cli.EXIT_USAGE


def test_brief_markdown_json_and_file(demo_root: Path, tmp_path: Path) -> None:
    out = tmp_path / "brief.md"
    md = tally(demo_root, "brief", "--out", str(out))
    assert md.exit_code == 0, md.output
    assert md.stdout.startswith("# Weekly brief")
    assert out.read_text() == md.stdout
    doc = ok_json(demo_root, "brief", "--as-of", "2026-11-23")
    assert doc["facts"]["as_of"] == "2026-11-23"
    assert doc["summary_meta"]["source"] == "template"


def test_ask_answers_and_refuses(demo_root: Path) -> None:
    answer = tally(demo_root, "ask", "How much did we spend on Notion in October 2026?")
    assert answer.exit_code == 0, answer.output
    assert "on Notion from 2026-10-01 to 2026-10-31" in answer.stdout
    assert "Answered by: offline answerer" in answer.stdout
    refused = ok_json(demo_root, "ask", "Should we cut our ad spend?")
    assert refused["refused"] is True
    assert refused["citations"] == []
    assert refused["source"] == "offline"


def test_synth(tmp_path: Path) -> None:
    doc = ok_json(tmp_path, "synth", "--out", str(tmp_path / "s"), "--seed", "7")
    assert doc["problems"] > 0
    assert doc["anomalies"] > 0
    for path in doc["paths"].values():
        assert Path(path).exists()
    bad = tally(tmp_path, "synth", "--out", str(tmp_path / "x"), "--difficulty", "brutal")
    assert bad.exit_code == cli.EXIT_USAGE
    assert "unknown difficulty" in bad.stderr


def test_init_then_guidance(tmp_path: Path) -> None:
    result = tally(tmp_path, "init", "--timezone", "Europe/London")
    assert result.exit_code == 0, result.output
    config = (tmp_path / ".tally" / "tally.yaml").read_text()
    assert "timezone: Europe/London" in config
    assert "# sources:" in config
    assert tally(tmp_path, "init").exit_code == cli.EXIT_USAGE
    missing = tally(tmp_path, "reconcile")
    assert missing.exit_code == cli.EXIT_USAGE
    assert "lists no sources" in missing.stderr
    zone = tally(tmp_path / "other", "init", "--timezone", "Mars/Olympus")
    assert zone.exit_code == cli.EXIT_USAGE


def test_commands_need_a_workspace(tmp_path: Path) -> None:
    for args in (("reconcile",), ("review", "list"), ("alerts",), ("brief",), ("ask", "cash?"),
                 ("mcp",)):  # fmt: skip
        result = tally(tmp_path, *args)
        assert result.exit_code == cli.EXIT_USAGE, args
        assert "no workspace" in result.stderr


def test_fetch_from_recorded_sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    base = httpx.URL(BASE_URLS[RhoEnvironment.SANDBOX]).path
    transport = ReplayTransport.from_files(
        [CASSETTES / f"{n}.json" for n in ("business", "accounts", "transactions")], base
    )
    seen: list[RhoEnvironment] = []

    def replay(environment: RhoEnvironment) -> RhoClient:
        seen.append(environment)
        return RhoClient(Token("sandbox"), transport=transport, requests_per_minute=10_000)

    monkeypatch.setattr(cli, "rho_client", replay)
    doc = ok_json(tmp_path, "fetch")
    assert seen == [RhoEnvironment.SANDBOX]
    assert doc["transactions"] == 2140
    assert all(r.method == "GET" for r in transport.requests)
    assert (tmp_path / ".tally" / "snapshot.json.gz").exists()
    events = (tmp_path / ".tally" / "audit.jsonl").read_text()
    assert '"snapshot_fetched"' in events
    alerts = ok_json(tmp_path, "alerts")
    assert alerts["count"] > 0


def test_production_needs_a_token(tmp_path: Path) -> None:
    result = tally(tmp_path, "fetch", "--production")
    assert result.exit_code == cli.EXIT_USAGE
    assert "RHO_API_TOKEN is not set" in result.stderr


def test_errors_are_redacted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    secret = fake_secret("rho_live_", "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6")

    def failing(environment: RhoEnvironment) -> RhoClient:
        raise RhoError(f"request failed with Authorization: Bearer {secret}")

    monkeypatch.setattr(cli, "rho_client", failing)
    result = tally(tmp_path, "fetch")
    assert result.exit_code == cli.EXIT_USAGE
    assert secret not in result.output
    assert "request failed" in result.stderr


def test_bench_small_writes_the_report(tmp_path: Path) -> None:
    out = tmp_path / "benchmark.md"
    result = runner.invoke(cli.app, ["bench", "--small", "--write", str(out)])
    assert result.exit_code == 0, result.output
    text = out.read_text()
    assert text.startswith("# Benchmark")
    assert f"`tally bench --small --write {out}`" in text
    assert "## Alerts" in text
    assert "tuning seed 1 easy" in result.stderr


def test_eval_qa_writes_the_report(tmp_path: Path) -> None:
    out = tmp_path / "qa-eval.md"
    result = runner.invoke(cli.app, ["eval", "qa", "--ai", "offline", "--write", str(out)])
    assert result.exit_code == 0, result.output
    text = out.read_text()
    assert "| blind |" in text
    assert f"`tally eval qa --ai offline --write {out}`" in text
    assert "with the `offline` provider" in text


def test_serve_builds_the_api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import uvicorn  # noqa: PLC0415 - patched only in this test

    started: list[tuple[Any, str, int]] = []

    def fake_run(app: Any, *, host: str, port: int, log_level: str) -> None:
        assert log_level == "warning"
        started.append((app, host, port))

    monkeypatch.setattr(uvicorn, "run", fake_run)
    result = tally(tmp_path, "serve", "--demo", "--port", "8123", "--read-only")
    assert result.exit_code == 0, result.output
    ((api, host, port),) = started
    assert (host, port) == ("127.0.0.1", 8123)
    assert api.title == "Tally API"
    assert (tmp_path / ".tally" / "reports" / "latest.json").exists()


STATEMENT = """Posted Date,Reference Number,Payee,Address,Amount
10/04/2026,24492150000000000001,"CAF\xc9 LUMI\xc8RE BROOKLYN NY","BROOKLYN NY",-23.10
10/20/2026,24492150000000000002,"PAYMENT - THANK YOU","",400.00
"""


def test_import_reads_exports_and_reports_what_it_added(tmp_path: Path) -> None:
    statement = tmp_path / "card.csv"
    statement.write_bytes(STATEMENT.encode("cp1252"))  # not UTF-8, as some tools save
    ws = tmp_path / "money"
    doc = ok_json(ws, "import", str(statement), "--account", "BofA card")
    (first,) = doc["imports"]
    assert (first["layout"], first["account_type"], first["added"]) == (
        "bofa_card",
        "credit_card",
        2,
    )
    again = tally(ws, "import", str(statement), "--account", "BofA card")
    assert again.exit_code == 0, again.output
    assert "0 new, 2 already there" in again.output
    # Decoded as cp1252, cleaned of the city, and spending only: the card payment is not.
    answer = ok_json(ws, "ask", "top vendors")["answer"]
    assert "Café Lumière ($23.10)" in answer
    assert "Payment" not in answer


def test_import_explains_what_it_cannot_read(tmp_path: Path) -> None:
    bad = tmp_path / "notes.csv"
    bad.write_text("hello,world\n")
    result = tally(tmp_path / "money", "import", str(bad), "--account", "X")
    assert result.exit_code == 2
    assert "no header row" in result.output
    missing = tally(tmp_path / "empty", "serve")
    assert missing.exit_code == 2
    assert "tally import" in missing.output


def test_pin_add_list_remove(fresh_demo: Path) -> None:
    pinned = ok_json(fresh_demo, "pin", "list")["questions"]
    assert len(pinned) == 3
    question = "How much did we spend on AWS last month?"
    added = tally(fresh_demo, "pin", "add", question)
    assert added.exit_code == 0, added.output
    assert "Pinned (4 of 8)" in added.output
    text = tally(fresh_demo, "pin", "list").output
    assert question in text
    assert "Amazon Web Services" in text
    refused = tally(fresh_demo, "pin", "add", "Should we cut ad spend?")
    assert refused.exit_code == 2
    assert "advice" in refused.output
    assert tally(fresh_demo, "pin", "remove", question.lower()).exit_code == 0
    for q in [p["question"] for p in pinned]:
        assert tally(fresh_demo, "pin", "remove", q).exit_code == 0
    assert "No pinned questions" in tally(fresh_demo, "pin", "list").output
    assert tally(fresh_demo, "pin", "remove", question).exit_code == 2


def test_notify(fresh_demo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    doc = ok_json(fresh_demo, "notify")
    assert doc["title"] == "Tally"
    assert doc["lines"][0].startswith("Cash ")
    assert len(doc["pinned"]) == 3
    printed = tally(fresh_demo, "notify", "--print")
    assert printed.exit_code == 0, printed.output
    assert "Pinned questions:" in printed.stdout
    assert not (fresh_demo / ".tally" / "cache" / "notify.json").exists()  # print saves nothing

    shown: list[routine.Morning] = []

    def show(morning: routine.Morning) -> bool:
        shown.append(morning)
        return True

    monkeypatch.setattr("tally.routine.show", show)
    assert tally(fresh_demo, "notify").exit_code == 0
    assert len(shown) == 1
    assert (fresh_demo / ".tally" / "cache" / "notify.json").exists()
    assert "Nothing new since the last summary" in tally(fresh_demo, "notify", "--print").stdout

    monkeypatch.setattr("tally.routine.show", lambda _morning: False)
    result = tally(fresh_demo, "notify")
    assert result.exit_code == 0
    assert "no desktop notifier" in result.output


def test_routine_commands(fresh_demo: Path, tmp_path: Path,
                          monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    dry = tally(fresh_demo, "routine", "install", "--at", "7:30", "--dry-run")
    assert dry.exit_code == 0, dry.output
    assert "# local.tally.serve.plist" in dry.stdout
    assert "<key>Hour</key>" in dry.stdout
    bad = tally(fresh_demo, "routine", "install", "--dashboard", str(tmp_path), "--dry-run")
    assert bad.exit_code == 2
    assert "pnpm build:local" in bad.output

    agents = tmp_path / "LaunchAgents"
    monkeypatch.setattr("sys.platform", "linux")
    elsewhere = tally(fresh_demo, "routine", "install", "--agents-dir", str(agents))
    assert elsewhere.exit_code == 2
    assert "cron" in elsewhere.output

    calls: list[list[str]] = []

    def fake_run(args: list[str]) -> Any:
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr("sys.platform", "darwin")
    for name in ("install", "remove", "status"):
        monkeypatch.setattr(f"tally.routine.{name}", _with_runner(getattr(routine, name), fake_run))
    done = tally(fresh_demo, "routine", "install", "--no-serve", "--agents-dir", str(agents))
    assert done.exit_code == 0, done.output
    assert "daily at 08:00" in done.output
    assert [p.name for p in agents.iterdir()] == ["local.tally.morning.plist"]
    status = tally(fresh_demo, "routine", "status", "--agents-dir", str(agents)).output
    assert "local.tally.morning: loaded" in status
    assert "local.tally.serve: not installed" in status
    assert "Removed" in tally(fresh_demo, "routine", "remove", "--agents-dir", str(agents)).output
    assert "No Tally agents" in tally(fresh_demo, "routine", "remove", "--agents-dir",
                                      str(agents)).output  # fmt: skip
    assert calls


def _with_runner(fn: Any, run: Any) -> Any:
    def call(*args: Any, **kwargs: Any) -> Any:
        return fn(*args, **{**kwargs, "run": run})

    return call


def test_serve_needs_a_built_dashboard(fresh_demo: Path, tmp_path: Path) -> None:
    result = tally(fresh_demo, "serve", "--dashboard", str(tmp_path))
    assert result.exit_code == 2
    assert "pnpm build:local" in result.output
