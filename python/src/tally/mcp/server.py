"""Read-only MCP server over a Tally workspace.

Started by ``tally mcp`` (stdio). Every tool reads the workspace; none writes to it, runs
a reconciliation, records a decision or calls Rho. Tools are annotated read-only and
idempotent. Money is in integer cents (keys ending ``_cents``); every figure comes with
the transaction, alert or match IDs that support it.

The model provider for ``brief`` and ``ask`` follows ``TALLY_AI`` (offline unless an
Anthropic key is set). Categories are computed in memory; the server keeps no cache file.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from mcp.server.mcpserver import MCPServer
from mcp_types import ToolAnnotations

from tally import __version__
from tally.ai.brief import render_brief
from tally.ai.categorize import Categorizer, load_rules
from tally.ai.provider import LLMProvider, make_provider
from tally.ai.qa import ask as ask_question
from tally.ai.tools import QAData, ToolError, run_tool
from tally.cli.render import report_summary
from tally.insights.alerts import detect_alerts
from tally.insights.metrics import compute_brief
from tally.reconcile.model import MatchStatus, ReconReport
from tally.workspace import Workspace, WorkspaceError

MCP_SCHEMA_VERSION = "1.0"
DEFAULT_LIMIT = 20
MAX_LIMIT = 200
READ_ONLY = ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)
INSTRUCTIONS = (
    "Tally reconciles bank transactions (from the public Rho API) against a company's "
    "books and flags unusual spend. These tools are read-only. Amounts are integer cents. "
    "Cite the IDs the tools return when you state a figure."
)


@dataclass
class _Cache:
    key: tuple[float, float]
    data: QAData


class WorkspaceReader:
    """Loads the workspace once and reloads when the snapshot or report changes on disk."""

    def __init__(self, root: Path) -> None:
        self.ws = Workspace(root)
        self._cache: _Cache | None = None

    def report(self) -> ReconReport | None:
        try:
            return self.ws.latest_report()
        except WorkspaceError:
            if not self.ws.exists():
                raise
            return None

    def _key(self) -> tuple[float, float]:
        snapshot = self.ws.resolve(self.ws.config().snapshot)
        report = self.ws.reports_dir / "latest.json"
        return (
            snapshot.stat().st_mtime if snapshot.exists() else 0.0,
            report.stat().st_mtime if report.exists() else 0.0,
        )

    def data(self) -> QAData:
        key = self._key()
        if self._cache is None or self._cache.key != key:
            categorizer = Categorizer(rules=load_rules(self.ws.dir / "category_rules.yaml"))
            data = QAData(self.ws.snapshot(), ZoneInfo(self.ws.config().timezone),
                          report=self.report(), categorizer=categorizer)  # fmt: skip
            self._cache = _Cache(key, data)
        return self._cache.data


def _limit(value: int) -> int:
    return max(1, min(value, MAX_LIMIT))


def _doc(**fields: Any) -> dict[str, Any]:
    return {"schema_version": MCP_SCHEMA_VERSION, **fields}


def _tool(data: QAData, name: str, args: dict[str, Any]) -> dict[str, Any]:
    clean = {k: v for k, v in args.items() if v not in (None, "")}
    try:
        return _doc(**run_tool(data, name, clean))
    except ToolError as exc:
        return _doc(error=str(exc))


def build_server(root: Path, provider: LLMProvider | None = None) -> MCPServer:
    """An MCP server exposing read-only tools over the workspace at ``root``."""
    reader = WorkspaceReader(root)
    server: MCPServer = MCPServer(name="tally", version=__version__, instructions=INSTRUCTIONS)

    def llm() -> LLMProvider:
        return provider or make_provider()

    @server.tool(annotations=READ_ONLY)
    def reconciliation_summary() -> dict[str, Any]:
        """Headline numbers of the latest reconciliation: period, bank coverage, and per
        source the matches, matches needing review and unmatched items. Totals balance."""
        report = reader.report()
        if report is None:
            return _doc(available=False, reason="no reconciliation has been run")
        return _doc(available=True, **report_summary(report))

    @server.tool(annotations=READ_ONLY)
    def review_queue(source: str | None = None, limit: int = DEFAULT_LIMIT) -> dict[str, Any]:
        """Matches waiting for a human decision, with why each needs review."""
        report = reader.report()
        if report is None:
            return _doc(available=False, reason="no reconciliation has been run")
        matches = [m for s in report.sources for m in s.matches
                   if m.status is MatchStatus.REVIEW and source in (None, s.name)]  # fmt: skip
        shown = [m.model_dump(mode="json") for m in matches[: _limit(limit)]]
        return _doc(available=True, count=len(matches), matches=shown)

    @server.tool(annotations=READ_ONLY)
    def unmatched(side: str = "bank", source: str | None = None,
                  limit: int = DEFAULT_LIMIT) -> dict[str, Any]:  # fmt: skip
        """Unmatched items from the latest reconciliation. side: "bank" for bank
        transactions with no book record, "records" for book records with no bank match."""
        if side not in ("bank", "records"):
            return _doc(error='side must be "bank" or "records"')
        report = reader.report()
        if report is None:
            return _doc(available=False, reason="no reconciliation has been run")
        items = [
            u.model_dump(mode="json")
            for s in report.sources if source in (None, s.name)
            for u in (s.unmatched_bank if side == "bank" else s.unmatched_records)
        ]  # fmt: skip
        return _doc(available=True, side=side, count=len(items), items=items[: _limit(limit)])

    @server.tool(annotations=READ_ONLY)
    def alerts(type: str | None = None, severity: str | None = None,
               limit: int = DEFAULT_LIMIT) -> dict[str, Any]:  # fmt: skip
        """Unusual-spend alerts over the last 90 days of data: spikes, new vendors,
        duplicates, unusual timing, round numbers and subscription price changes. Each has
        a severity, the transaction IDs and an explanation computed from the data."""
        data = reader.data()
        found = detect_alerts(data.bank, as_of=data.as_of, tz=data.tz)
        found = [a for a in found
                 if type in (None, a.type) and severity in (None, a.severity.value)]  # fmt: skip
        return _doc(as_of=data.as_of.isoformat(), count=len(found),
                    alerts=[a.model_dump(mode="json") for a in found[: _limit(limit)]])  # fmt: skip

    @server.tool(annotations=READ_ONLY)
    def brief() -> dict[str, Any]:
        """The weekly founder brief: cash, burn, runway (with the method), this week's
        flows, largest payments, new vendors, alerts and reconciliation status. Figures
        are computed in code; only the summary wording may come from a model."""
        data = reader.data()
        facts = compute_brief(data.snapshot, tz=data.tz, report=data.report)
        result = render_brief(facts, llm())
        return _doc(facts=facts.model_dump(mode="json"), summary=result.summary.text,
                    summary_meta=result.summary.meta(), markdown=result.markdown)  # fmt: skip

    @server.tool(annotations=READ_ONLY)
    def search_transactions(
        *, start: str | None = None, end: str | None = None, direction: str = "any",
        vendor: str | None = None, category: str | None = None,
        transaction_type: str | None = None, status: str = "settled", order: str = "newest",
    ) -> dict[str, Any]:  # fmt: skip
        """List bank transactions matching filters (dates YYYY-MM-DD; direction out, in
        or any; status settled, pending or any; order newest or largest), with the count
        and total. At most 20 are listed."""
        return _tool(reader.data(), "search_transactions", locals())

    @server.tool(annotations=READ_ONLY)
    def aggregate(
        *, start: str | None = None, end: str | None = None, direction: str = "out",
        vendor: str | None = None, category: str | None = None,
        transaction_type: str | None = None, group_by: str = "none",
    ) -> dict[str, Any]:  # fmt: skip
        """Sum and count transactions matching filters, optionally grouped by vendor,
        category, month or type. Each group lists its largest transaction IDs."""
        return _tool(reader.data(), "aggregate", locals())

    @server.tool(annotations=READ_ONLY)
    def ask(question: str) -> dict[str, Any]:
        """Answer a question about the bank data in plain English, citing transaction IDs,
        or refuse when the data cannot support an answer."""
        answer = ask_question(reader.data(), question, llm())
        return _doc(**answer.to_dict())

    return server


def serve(root: Path) -> None:  # pragma: no cover - exercised by the stdio integration test
    build_server(root).run("stdio")
