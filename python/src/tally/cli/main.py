"""The ``tally`` command line.

Every command prints plain text by default and a versioned JSON document with ``--json``.
Commands work on the workspace in the current directory (``--dir`` or ``TALLY_DIR`` to
change it). Bank data comes from the Rho sandbox unless ``--production`` is given.

Exit codes: 0 success; 1 the command ran but found a problem (totals that do not
balance, a failed audit verification); 2 bad input or configuration.
"""

from __future__ import annotations

import datetime as dt
import functools
import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import typer

from tally import __version__, routine
from tally.ai.brief import render_brief
from tally.ai.categorize import CategoryRuleError
from tally.ai.provider import LLMProvider, ProviderError, make_provider
from tally.ai.qa import ask
from tally.ai.qa_eval import render_markdown as render_eval_markdown
from tally.ai.qa_eval import run_eval
from tally.ai.qa_eval import to_json as eval_to_json
from tally.audit import AuditError, sha256_file
from tally.bench.alerts import AlertBench
from tally.bench.runner import SMALL, run_bench
from tally.bench.runner import render_markdown as render_bench_markdown
from tally.bench.runner import to_json as bench_to_json
from tally.cli import render
from tally.demo import create_demo
from tally.ingest.csvio import IngestError
from tally.ingest.mapping import MappingError
from tally.ingest.statement import import_statement
from tally.insights.alerts import Severity, detect_alerts
from tally.insights.metrics import compute_brief
from tally.insights.pinned import answer_pinned, with_pin, without_pin
from tally.reconcile.decisions import DecisionError, Verdict
from tally.reconcile.model import MatchStatus, Period, ReconReport
from tally.reconcile.report import ReconcileError, render_text
from tally.reconcile.report import to_json as report_to_json
from tally.reconcile.trust import TrustRuleError
from tally.rho.client import RhoClient, RhoEnvironment, RhoError
from tally.rho.redact import redact
from tally.service import workspace_data
from tally.settings import MAX_PINNED, SettingsError, load_settings, save_settings
from tally.snapshot import SnapshotError, fetch_snapshot, load_bundled_sandbox, save_snapshot
from tally.synth.generator import DIFFICULTIES, generate, write_output
from tally.workspace import Workspace, WorkspaceConfig, WorkspaceError, summarize_decisions

CLI_SCHEMA_VERSION = "1.0"
EXIT_PROBLEM = 1
EXIT_USAGE = 2
EXPECTED_ERRORS: tuple[type[Exception], ...] = (
    WorkspaceError, SnapshotError, RhoError, DecisionError, ReconcileError, TrustRuleError,
    IngestError, MappingError, CategoryRuleError, AuditError, ProviderError, FileExistsError,
    SettingsError, routine.RoutineError, ValueError, ZoneInfoNotFoundError,
)  # fmt: skip

app = typer.Typer(
    name="tally",
    help="Reconciliation and spend intelligence on the public Rho API. Read-only.",
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_enable=False,
)
review_app = typer.Typer(help="Matches waiting for a decision.", no_args_is_help=True)
eval_app = typer.Typer(help="Evaluation sets.", no_args_is_help=True)
audit_app = typer.Typer(help="The append-only audit log.", no_args_is_help=True)
pin_app = typer.Typer(help="Ask questions answered again on every visit.", no_args_is_help=True)
routine_app = typer.Typer(help="The morning summary and an always-on dashboard (macOS).",
                          no_args_is_help=True)  # fmt: skip
app.add_typer(review_app, name="review")
app.add_typer(pin_app, name="pin")
app.add_typer(routine_app, name="routine")
app.add_typer(eval_app, name="eval")
app.add_typer(audit_app, name="audit")

JsonOpt = Annotated[bool, typer.Option("--json", help="Print a versioned JSON document.")]
AiOpt = Annotated[
    str | None,
    typer.Option("--ai", help="auto, offline or claude (default: TALLY_AI, else auto)."),
]


@dataclass(frozen=True)
class State:
    root: Path


def friendly[**P, R](fn: Callable[P, R]) -> Callable[P, R]:
    """Turn expected errors into a one-line message and exit code 2, with secrets redacted."""

    @functools.wraps(fn)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return fn(*args, **kwargs)
        except EXPECTED_ERRORS as exc:
            typer.echo(f"error: {redact(str(exc))}", err=True)
            raise typer.Exit(EXIT_USAGE) from None

    return wrapper


def _version(value: bool) -> None:
    if value:
        typer.echo(f"tally {__version__}")
        raise typer.Exit


@app.callback()
def main(
    ctx: typer.Context,
    directory: Annotated[
        Path,
        typer.Option("--dir", "-C", envvar="TALLY_DIR", help="Project directory (holds .tally/)."),
    ] = Path("."),
    version: Annotated[
        bool, typer.Option("--version", callback=_version, is_eager=True, help="Show the version.")
    ] = False,
) -> None:
    del version
    ctx.obj = State(directory)


def _ws(ctx: typer.Context) -> Workspace:
    state: State = ctx.obj
    return Workspace(state.root)


def _emit(doc: dict[str, Any]) -> None:
    typer.echo(json.dumps({"schema_version": CLI_SCHEMA_VERSION, **doc}, indent=2,
                          sort_keys=True))  # fmt: skip


def _echo(text: str) -> None:
    typer.echo(text.rstrip("\n"))


def _tz(ws: Workspace) -> ZoneInfo:
    return ZoneInfo(ws.config().timezone)


def _latest_report(ws: Workspace) -> ReconReport | None:
    try:
        return ws.latest_report()
    except WorkspaceError:
        return None


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def rho_client(environment: RhoEnvironment) -> RhoClient:
    """The read-only Rho client used by `tally fetch` (tests replace this with a replay)."""
    return RhoClient.from_env(environment)


# -- data ----------------------------------------------------------------------------


@app.command()
@friendly
def fetch(
    ctx: typer.Context,
    sandbox: Annotated[
        bool,
        typer.Option(
            "--sandbox/--production",
            help="Read the Rho sandbox (default) or production (needs RHO_API_TOKEN).",
        ),
    ] = True,
    json_out: JsonOpt = False,
) -> None:
    """Read business, accounts and transactions from Rho into the workspace snapshot."""
    ws = _ws(ctx)
    if not ws.exists():
        ws.write_config(WorkspaceConfig())
    environment = RhoEnvironment.SANDBOX if sandbox else RhoEnvironment.PRODUCTION
    path = ws.resolve(ws.config().snapshot)
    with rho_client(environment) as client:
        snapshot = fetch_snapshot(client, source=f"rho-{environment.value}")
    save_snapshot(snapshot, path)
    facts = {
        "environment": environment.value,
        "path": str(path),
        "accounts": len(snapshot.accounts),
        "transactions": len(snapshot.transactions),
        "sha256": sha256_file(path),
    }
    ws.audit.append("snapshot_fetched", facts)
    if json_out:
        _emit({"command": "fetch", **facts})
        return
    _echo(f"Fetched {facts['transactions']} transactions and {facts['accounts']} accounts "
          f"from the Rho {environment.value} into {path}.")  # fmt: skip


@app.command("import")
@friendly
def import_command(  # noqa: PLR0917 - typer options
    ctx: typer.Context,
    files: Annotated[list[Path], typer.Argument(help="Statement CSV files from your bank.")],
    account: Annotated[str, typer.Option(help='A name for the account, e.g. "BofA checking".')],
    account_type: Annotated[
        str | None,
        typer.Option("--type", help="checking, savings or credit_card (default: from the file)."),
    ] = None,
    owner: Annotated[str, typer.Option(help="Whose accounts these are, shown on Today.")] = (
        "My accounts"
    ),
    timezone: Annotated[str, typer.Option(help="Time zone for a new workspace.")] = (
        "America/New_York"
    ),
    json_out: JsonOpt = False,
) -> None:
    """Add transactions from bank statement exports (CSV) to the workspace.

    Reads Bank of America checking, savings and credit card exports, and any CSV with
    date, description and amount columns. Importing the same rows again adds nothing.
    Keep the workspace outside any git repository: `tally --dir ~/Tally import ...`.
    """
    ws = _ws(ctx)
    results = []
    for path in files:
        raw = path.read_bytes()
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:  # spreadsheet tools on Windows save as cp1252
            text = raw.decode("cp1252", errors="replace")
        results.append(import_statement(ws, text, account_name=account, account_type=account_type,
                                        owner=owner, timezone=timezone))  # fmt: skip
    if json_out:
        _emit({"command": "import", "workspace": str(ws.dir), "imports": [
            {**r.__dict__, "first_date": str(r.first_date), "last_date": str(r.last_date)}
            for r in results]})  # fmt: skip
        return
    for path, r in zip(files, results, strict=True):
        span = f"{r.first_date} to {r.last_date}" if r.first_date else "no dates"
        _echo(f"{path.name}: {r.rows} rows ({span}) into {r.account_name} [{r.layout}]: "
              f"{r.added} new, {r.unchanged} already there.")  # fmt: skip
        for problem in r.skipped:
            _echo(f"  skipped {problem}")
    _echo(f"Workspace: {ws.dir}. Next: `tally --dir {ws.root} serve`, then open the dashboard.")


@app.command()
@friendly
def demo(
    ctx: typer.Context,
    seed: Annotated[int, typer.Option(help="Seed for the synthetic books.")] = 1,
    difficulty: Annotated[str, typer.Option(help="easy, medium or hard.")] = "medium",
    force: Annotated[bool, typer.Option(help="Replace an existing .tally/ workspace.")] = False,
    json_out: JsonOpt = False,
) -> None:
    """Create a workspace on the bundled sandbox data with synthetic books, and reconcile it."""
    state: State = ctx.obj
    ws = create_demo(state.root, seed=seed, difficulty=difficulty, force=force)
    report = ws.run()
    if json_out:
        _emit({"command": "demo", "workspace": str(ws.dir), "seed": seed,
               "difficulty": difficulty, "summary": render.report_summary(report)})  # fmt: skip
        return
    _echo(
        f"Created a demo workspace in {ws.dir} (seed {seed}, {difficulty}).\n"
        "Bank data: the recorded Rho sandbox. Books: synthetic, with planted problems.\n\n"
        + render.summary_text(report)
        + "\n\nNext: `tally reconcile`, `tally review list`, `tally alerts`, `tally brief`, "
        '`tally ask "How much did we spend on AWS last month?"`'
    )
    if not report.balanced:
        raise typer.Exit(EXIT_PROBLEM)


@app.command()
@friendly
def synth(
    out: Annotated[Path, typer.Option(help="Directory to write into.")],
    seed: Annotated[int, typer.Option(help="Random seed.")] = 1,
    difficulty: Annotated[str, typer.Option(help="easy, medium or hard.")] = "medium",
    json_out: JsonOpt = False,
) -> None:
    """Write a synthetic dataset (snapshot, ledger, bills, receipts, ground truth)."""
    if difficulty not in DIFFICULTIES:
        raise ValueError(f"unknown difficulty {difficulty!r}; choose easy, medium or hard")
    output = generate(load_bundled_sandbox(), seed=seed, difficulty=difficulty)
    paths = write_output(output, out)
    truth = output.ground_truth
    facts = {"paths": {k: str(v) for k, v in paths.items()}, "seed": seed,
             "difficulty": difficulty, "problems": len(truth["problems"]),
             "anomalies": len(truth["anomalies"])}  # fmt: skip
    if json_out:
        _emit({"command": "synth", **facts})
        return
    _echo(f"Wrote seed {seed} ({difficulty}) to {out}: {facts['problems']} planted book "
          f"problems, {facts['anomalies']} planted spend anomalies.")  # fmt: skip


INIT_HELP = """\
# Add your books as sources, for example:
#
# sources:
#   - name: gl
#     adapter: gl            # gl, bills, receipts or generic
#     path: books/gl.csv
#   - name: expenses
#     adapter: generic
#     path: books/expenses.csv
#     mapping: books/expenses.mapping.yaml
#
# period: {start: 2026-01-01, end: 2026-03-31}   # optional; defaults to the records' span
"""


@app.command()
@friendly
def init(
    ctx: typer.Context,
    timezone: Annotated[str, typer.Option(help="Business time zone (IANA name).")] = (
        "America/New_York"
    ),
    force: Annotated[bool, typer.Option(help="Overwrite an existing configuration.")] = False,
    json_out: JsonOpt = False,
) -> None:
    """Start an empty workspace: a .tally/tally.yaml to fill in with your sources."""
    ws = _ws(ctx)
    if ws.exists() and not force:
        raise FileExistsError(f"{ws.config_path} already exists; pass --force to replace it")
    ZoneInfo(timezone)  # fail early on an unknown zone
    ws.write_config(WorkspaceConfig(timezone=timezone))
    with ws.config_path.open("a", encoding="utf-8") as fh:
        fh.write("\n" + INIT_HELP)
    if json_out:
        _emit({"command": "init", "config": str(ws.config_path)})
        return
    _echo(f"Wrote {ws.config_path}.\nNext: `tally fetch` for sandbox bank data, add your "
          "sources to the configuration, then `tally reconcile`.")  # fmt: skip


# -- reconciliation --------------------------------------------------------------------


@app.command("reconcile")
@friendly
def reconcile_command(
    ctx: typer.Context,
    start: Annotated[str | None, typer.Option(help="Period start, YYYY-MM-DD.")] = None,
    end: Annotated[str | None, typer.Option(help="Period end, YYYY-MM-DD.")] = None,
    limit: Annotated[int, typer.Option(help="Unmatched items listed per source.")] = 15,
    json_out: JsonOpt = False,
) -> None:
    """Match bank transactions against the configured books and save the report."""
    ws = _ws(ctx)
    period = None
    if start or end:
        if not (start and end):
            raise ValueError("give both --start and --end, or neither")
        period = Period(start=dt.date.fromisoformat(start), end=dt.date.fromisoformat(end))
    report = ws.run(period=period)
    _echo(report_to_json(report) if json_out else render_text(report, limit=limit))
    if not report.balanced:
        typer.echo("error: report totals do not balance", err=True)
        raise typer.Exit(EXIT_PROBLEM)


@review_app.command("list")
@friendly
def review_list(
    ctx: typer.Context,
    source: Annotated[str | None, typer.Option(help="Only this source.")] = None,
    json_out: JsonOpt = False,
) -> None:
    """Matches from the latest report that need a decision."""
    ws = _ws(ctx)
    report = ws.latest_report()
    matches = [m for s in report.sources for m in s.matches
               if m.status is MatchStatus.REVIEW and source in (None, s.name)]  # fmt: skip
    decided = summarize_decisions(ws.decisions.load())
    if json_out:
        _emit({"command": "review list", "report_digest": report.digest, "count": len(matches),
               "matches": [m.model_dump(mode="json") for m in matches],
               "decisions": decided})  # fmt: skip
        return
    _echo(render.review_text(matches, decided))


def _decide(ctx: typer.Context, match_id: str, verdict: Verdict, *, note: str,
            rerun: bool, json_out: bool) -> None:  # fmt: skip
    ws = _ws(ctx)
    decision = ws.decide(match_id, verdict, note)
    report = ws.run() if rerun else None
    if json_out:
        _emit({"command": f"review {verdict.value}", "decision": decision.model_dump(mode="json"),
               "summary": render.report_summary(report) if report else None})  # fmt: skip
        return
    word = "Accepted" if verdict is Verdict.ACCEPT else "Rejected"
    lines = [f"{word} {decision.match_id} ({decision.source}); recorded in the audit log."]
    if report:
        waiting = sum(1 for s in report.sources for m in s.matches
                      if m.status is MatchStatus.REVIEW)  # fmt: skip
        lines.append(f"Reconciliation re-run: {waiting} match(es) still need review.")
    else:
        lines.append("It applies from the next `tally reconcile`.")
    _echo("\n".join(lines))


MatchIdArg = Annotated[str, typer.Argument(help="Match id from `tally review list`.")]
NoteOpt = Annotated[str, typer.Option(help="Why; saved with the decision.")]
RerunOpt = Annotated[bool, typer.Option(help="Re-run the reconciliation afterwards.")]


@review_app.command("accept")
@friendly
def review_accept(ctx: typer.Context, match_id: MatchIdArg, note: NoteOpt = "",
                  rerun: RerunOpt = True, json_out: JsonOpt = False) -> None:  # fmt: skip
    """Accept a match. Accepted matches are kept on every later run."""
    _decide(ctx, match_id, Verdict.ACCEPT, note=note, rerun=rerun, json_out=json_out)


@review_app.command("reject")
@friendly
def review_reject(ctx: typer.Context, match_id: MatchIdArg, note: NoteOpt = "",
                  rerun: RerunOpt = True, json_out: JsonOpt = False) -> None:  # fmt: skip
    """Reject a match. Rejected pairings are never proposed again."""
    _decide(ctx, match_id, Verdict.REJECT, note=note, rerun=rerun, json_out=json_out)


@audit_app.command("verify")
@friendly
def audit_verify(ctx: typer.Context, json_out: JsonOpt = False) -> None:
    """Check the audit chain and decisions, and replay the last reconciliation."""
    result = _ws(ctx).verify()
    if json_out:
        _emit({"command": "audit verify", "ok": result.ok, "checks": result.lines})
    else:
        _echo("\n".join(result.lines) + ("\nverified" if result.ok else "\nverification FAILED"))
    if not result.ok:
        raise typer.Exit(EXIT_PROBLEM)


# -- insights ------------------------------------------------------------------------


@app.command()
@friendly
def alerts(
    ctx: typer.Context,
    kind: Annotated[str | None, typer.Option("--type", help="Only this alert type.")] = None,
    severity: Annotated[str | None, typer.Option(help="high, medium or low.")] = None,
    limit: Annotated[int, typer.Option(help="Alerts shown in text output.")] = 20,
    json_out: JsonOpt = False,
) -> None:
    """Unusual spend over the last 90 days: spikes, new vendors, duplicates and more."""
    ws = _ws(ctx)
    if severity is not None:
        Severity(severity)
    found = detect_alerts(ws.bank(), tz=_tz(ws))
    found = [a for a in found if kind in (None, a.type) and severity in (None, a.severity.value)]
    if json_out:
        _emit({"command": "alerts", "count": len(found),
               "alerts": [a.model_dump(mode="json") for a in found]})  # fmt: skip
        return
    _echo(render.alerts_text(found[:limit], len(found)))


def _provider(ai: str | None) -> LLMProvider:
    return make_provider(ai)


@app.command()
@friendly
def brief(
    ctx: typer.Context,
    ai: AiOpt = None,
    out: Annotated[Path | None, typer.Option(help="Also write the brief to this file.")] = None,
    as_of: Annotated[str | None, typer.Option(help="Last day of the week, YYYY-MM-DD.")] = None,
    json_out: JsonOpt = False,
) -> None:
    """Weekly founder brief. Figures are computed; a model (or a template) only phrases them."""
    ws = _ws(ctx)
    day = dt.date.fromisoformat(as_of) if as_of else None
    facts = compute_brief(ws.snapshot(), tz=_tz(ws), as_of=day, report=_latest_report(ws))
    result = render_brief(facts, _provider(ai))
    text = result.to_json() if json_out else result.markdown
    if out is not None:
        _write(out, text)
    _echo(text)


@app.command("ask")
@friendly
def ask_command(
    ctx: typer.Context,
    question: Annotated[str, typer.Argument(help="A question about the bank data.")],
    ai: AiOpt = None,
    json_out: JsonOpt = False,
) -> None:
    """Answer a question from the bank data, citing transaction IDs, or refuse."""
    ws = _ws(ctx)
    provider = _provider(ai)
    data = workspace_data(ws, _latest_report(ws), provider=provider)
    answer = ask(data, question, provider)
    if json_out:
        _emit({"command": "ask", **answer.to_dict()})
        return
    _echo(render.answer_text(answer))


QuestionArg = Annotated[str, typer.Argument(help="The question, as you would ask it.")]


@pin_app.command("list")
@friendly
def pin_list(ctx: typer.Context, json_out: JsonOpt = False) -> None:
    """Answer every pinned question (offline, no model)."""
    ws = _ws(ctx)
    facts = answer_pinned(workspace_data(ws, _latest_report(ws)), load_settings(ws).pinned)
    if json_out:
        _emit({"command": "pin list", **facts.model_dump(mode="json")})
        return
    if not facts.questions:
        _echo('No pinned questions. Pin one with: tally pin add "How much cash do I have?"')
        return
    _echo("\n\n".join(f"{p.question}\n  {p.answer}" for p in facts.questions))


@pin_app.command("add")
@friendly
def pin_add(ctx: typer.Context, question: QuestionArg) -> None:
    """Pin a question. Only questions the offline answerer can answer can be pinned."""
    ws = _ws(ctx)
    settings = with_pin(load_settings(ws), workspace_data(ws, _latest_report(ws)), question)
    save_settings(ws, settings, change=f"pin {settings.pinned[-1]}")
    _echo(f"Pinned ({len(settings.pinned)} of {MAX_PINNED}).")


@pin_app.command("remove")
@friendly
def pin_remove(ctx: typer.Context, question: QuestionArg) -> None:
    """Unpin a question."""
    ws = _ws(ctx)
    settings = without_pin(load_settings(ws), question)
    save_settings(ws, settings, change=f"unpin {' '.join(question.split())}")
    _echo(f"Unpinned ({len(settings.pinned)} left).")


# -- the daily routine -------------------------------------------------------------------


@app.command()
@friendly
def notify(
    ctx: typer.Context,
    print_only: Annotated[
        bool, typer.Option("--print", help="Print the summary; show no notification.")
    ] = False,
    json_out: JsonOpt = False,
) -> None:
    """The morning summary: cash, what is new, alerts, budgets and pinned answers."""
    ws = _ws(ctx)
    data = workspace_data(ws, _latest_report(ws))
    morning = routine.morning_summary(ws, data, load_settings(ws), routine.last_watermark(ws))
    if json_out:
        _emit({"command": "notify", "title": morning.title, "subtitle": morning.subtitle,
               "lines": morning.lines,
               "pinned": [{"question": q, "answer": a} for q, a in morning.pinned]})  # fmt: skip
    else:
        _echo(morning.text())
    if print_only or json_out:
        return
    if not routine.show(morning):
        typer.echo("note: no desktop notifier found; printed the summary only", err=True)
    if morning.watermark is not None:
        routine.save_watermark(ws, morning.watermark)


AgentsDir = Annotated[Path | None, typer.Option(hidden=True, help="Where agents are written.")]


def _agents_dir(agents_dir: Path | None) -> Path:
    return agents_dir or routine.default_agents_dir()


@routine_app.command("install")
@friendly
def routine_install(  # noqa: PLR0917 - typer options
    ctx: typer.Context,
    at: Annotated[str, typer.Option(help="When to send the morning summary, HH:MM.")] = "08:00",
    port: Annotated[int, typer.Option(help="Port for the always-on API.")] = 8000,
    dashboard: Annotated[
        Path | None,
        typer.Option(help="The dashboard built with `pnpm build:local` (web/out), to serve too."),
    ] = None,
    serve: Annotated[bool, typer.Option(help="Also keep the API (and dashboard) running.")] = True,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Print the agents; install nothing.")
    ] = False,
    agents_dir: AgentsDir = None,
) -> None:
    """Install launchd agents: the API kept running, and the summary sent daily."""
    ws = _ws(ctx)
    ws.config()  # fail before writing anything if there is no workspace
    if dashboard is not None and not (dashboard / "index.html").exists():
        raise routine.RoutineError(f"{dashboard} has no index.html; run `pnpm build:local` in web/")
    plists = routine.agents(ws.root, at=routine.parse_time(at), port=port, dashboard=dashboard,
                            serve=serve)  # fmt: skip
    if dry_run:
        for name, body in plists.items():
            _echo(f"# {name}\n{body.decode()}")
        return
    platform: str = sys.platform  # a plain str, so mypy on Linux doesn't drop the rest
    if platform != "darwin":
        raise routine.RoutineError(
            "launchd agents are macOS only. Elsewhere, run "
            f"`{sys.executable} -m tally --dir {ws.root.resolve()} notify` from cron"
        )
    for path in routine.install(plists, _agents_dir(agents_dir), ws.root):
        _echo(f"Installed {path}")
    if serve:
        base = f"http://127.0.0.1:{port}"
        _echo(f"The API is on {base}/v1" + (f" and the dashboard on {base}/" if dashboard else ""))
    _echo(f"The morning summary arrives daily at {at}. Remove with: tally routine remove")


@routine_app.command("remove")
@friendly
def routine_remove(agents_dir: AgentsDir = None) -> None:
    """Unload and delete Tally's launchd agents."""
    removed = routine.remove(_agents_dir(agents_dir))
    _echo("\n".join(f"Removed {p}" for p in removed) or "No Tally agents were installed.")


@routine_app.command("status")
@friendly
def routine_status(agents_dir: AgentsDir = None) -> None:
    """Whether each agent is installed and loaded."""
    for label, state in routine.status(_agents_dir(agents_dir)).items():
        _echo(f"{label}: {state}")


# -- measurement -----------------------------------------------------------------------


@app.command()
@friendly
def bench(
    small: Annotated[bool, typer.Option(help="One tuning and one held-out seed (for CI).")] = False,
    write: Annotated[Path | None, typer.Option(help="Write the Markdown report here.")] = None,
    json_out: JsonOpt = False,
) -> None:
    """Score reconciliation and alerts on synthetic data with known answers."""
    command = "tally bench" + (" --small" if small else "") + (f" --write {write}" if write else "")
    alert_bench = AlertBench()
    result = run_bench(splits=SMALL if small else None, command=command,
                       hooks=(alert_bench.hook,),
                       progress=lambda line: typer.echo(line, err=True))  # fmt: skip
    markdown = render_bench_markdown(result, sections=(AlertBench.section,))
    if write is not None:
        _write(write, markdown)
    _echo(bench_to_json(result) if json_out else markdown)


@eval_app.command("qa")
@friendly
def eval_qa(
    ai: AiOpt = None,
    write: Annotated[Path | None, typer.Option(help="Write the Markdown report here.")] = None,
    json_out: JsonOpt = False,
) -> None:
    """Run the Q&A evaluation set and grade every answer."""
    command = (
        "tally eval qa" + (f" --ai {ai}" if ai else "") + (f" --write {write}" if write else "")
    )
    result = run_eval(_provider(ai), command=command)
    markdown = render_eval_markdown(result)
    if write is not None:
        _write(write, markdown)
    _echo(eval_to_json(result) if json_out else markdown)


# -- servers ---------------------------------------------------------------------------


@app.command("mcp")
@friendly
def mcp_command(ctx: typer.Context) -> None:
    """Run the read-only MCP server on stdio (for MCP clients such as Claude)."""
    from tally.mcp.server import serve  # noqa: PLC0415 - load the MCP SDK only when used

    ws = _ws(ctx)
    ws.config()  # fail before starting the server if there is no workspace
    serve(ws.root)


@app.command("serve")
@friendly
def serve_command(
    ctx: typer.Context,
    *,
    host: Annotated[str, typer.Option(help="Interface to listen on.")] = "127.0.0.1",
    port: Annotated[int, typer.Option(help="Port.")] = 8000,
    read_only: Annotated[bool, typer.Option(help="Refuse review decisions.")] = False,
    demo_data: Annotated[
        bool, typer.Option("--demo", help="Create a demo workspace first if there is none.")
    ] = False,
    cors: Annotated[
        str, typer.Option(help="Comma-separated origins allowed to call the API.")
    ] = "http://localhost:3000,http://127.0.0.1:3000",
    dashboard: Annotated[
        Path | None,
        typer.Option(help="Also serve the dashboard built with `pnpm build:local` (web/out)."),
    ] = None,
) -> None:
    """Run the local HTTP API (/v1) that the dashboard reads."""
    import uvicorn  # noqa: PLC0415 - load the server stack only when used

    from tally.api.app import create_app  # noqa: PLC0415 - as above

    ws = _ws(ctx)
    if demo_data and not ws.exists():
        create_demo(ws.root).run()
    ws.config()  # fail before starting the server if there is no workspace
    if dashboard is not None and not (dashboard / "index.html").exists():
        raise ValueError(f"{dashboard} has no index.html; run `pnpm build:local` in web/")
    origins = [o.strip() for o in cors.split(",") if o.strip()]
    api = create_app(ws.root, read_only=read_only, cors_origins=origins, dashboard=dashboard)
    typer.echo(f"Tally API on http://{host}:{port}/v1 (docs at /docs)", err=True)
    if dashboard is not None:
        typer.echo(f"Dashboard on http://{host}:{port}/", err=True)
    uvicorn.run(api, host=host, port=port, log_level="warning")
