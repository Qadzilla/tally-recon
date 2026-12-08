"""The read-only MCP server: in-process for each tool's behaviour, and over stdio as a
separate process the way an MCP client starts it."""

from __future__ import annotations

import hashlib
import json
import os
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import anyio
import pytest
from mcp import Client
from mcp.client.stdio import StdioServerParameters

from tally.ai.provider import OfflineProvider
from tally.demo import create_demo
from tally.mcp.server import MAX_LIMIT, MCP_SCHEMA_VERSION, build_server

TOOLS = {"reconciliation_summary", "review_queue", "unmatched", "alerts", "brief",
         "search_transactions", "aggregate", "ask"}  # fmt: skip


@pytest.fixture(scope="module")
def root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("mcp")
    create_demo(path).run()
    return path


def fingerprint(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}  # fmt: skip


def run_client(target: Any, body: Callable[[Client], Awaitable[None]]) -> None:
    async def main() -> None:
        async with Client(target) as client:
            await body(client)

    anyio.run(main)


async def call(client: Client, name: str, **args: Any) -> dict[str, Any]:
    result = await client.call_tool(name, args)
    assert not result.is_error, result.content
    doc: dict[str, Any] = result.structured_content
    assert doc["schema_version"] == MCP_SCHEMA_VERSION
    return doc


def test_tools_are_listed_and_annotated_read_only(root: Path) -> None:
    async def body(client: Client) -> None:
        listed = await client.list_tools()
        assert {t.name for t in listed.tools} == TOOLS
        for tool in listed.tools:
            assert tool.annotations is not None
            assert tool.annotations.read_only_hint is True
            assert tool.annotations.destructive_hint is False
            assert tool.description

    run_client(build_server(root, OfflineProvider()), body)


def test_each_tool_returns_supported_figures(root: Path) -> None:
    before = fingerprint(root)

    async def body(client: Client) -> None:
        summary = await call(client, "reconciliation_summary")
        assert summary["available"] is True
        assert summary["balanced"] is True
        queue = await call(client, "review_queue", source="gl", limit=3)
        assert queue["count"] == summary["sources"]["gl"]["needs_review"]
        assert len(queue["matches"]) == 3
        assert {m["source"] for m in queue["matches"]} == {"gl"}
        bank = await call(client, "unmatched", side="bank", limit=MAX_LIMIT + 50)
        assert bank["count"] == sum(s["unmatched_bank"] for s in summary["sources"].values())
        assert len(bank["items"]) == min(bank["count"], MAX_LIMIT)
        records = await call(client, "unmatched", side="records", source="gl")
        assert records["count"] == summary["sources"]["gl"]["unmatched_records"]
        bad_side = await call(client, "unmatched", side="both")
        assert "side must be" in bad_side["error"]
        dupes = await call(client, "alerts", type="duplicate_charge")
        assert dupes["count"] > 0
        assert all(a["type"] == "duplicate_charge" for a in dupes["alerts"])
        brief = await call(client, "brief")
        assert brief["facts"]["cash_total_cents"] > 0
        assert brief["summary_meta"]["source"] == "template"
        assert brief["markdown"].startswith("# Weekly brief")
        found = await call(client, "search_transactions", vendor="Notion", direction="out",
                           start="2026-10-01", end="2026-10-31")  # fmt: skip
        total = await call(client, "aggregate", vendor="Notion", start="2026-10-01",
                           end="2026-10-31", group_by="month")  # fmt: skip
        assert found["total_cents"] == total["total_cents"] < 0
        bad = await call(client, "aggregate", category="Snacks")
        assert "category must be one of" in bad["error"]
        answer = await call(
            client, "ask", question="How much did we spend on Notion in October 2026?"
        )
        assert answer["refused"] is False
        assert answer["citations"]
        refused = await call(client, "ask", question="What is our gross margin?")
        assert refused["refused"] is True

    run_client(build_server(root, OfflineProvider()), body)
    assert fingerprint(root) == before, "an MCP tool changed the workspace"


def test_without_a_report(tmp_path: Path) -> None:
    create_demo(tmp_path)  # no reconciliation run yet

    async def body(client: Client) -> None:
        for name in ("reconciliation_summary", "review_queue", "unmatched"):
            doc = await call(client, name)
            assert doc["available"] is False
        alerts = await call(client, "alerts", severity="high")
        assert all(a["severity"] == "high" for a in alerts["alerts"])

    run_client(build_server(tmp_path, OfflineProvider()), body)


def test_data_reloads_when_the_report_changes(tmp_path: Path) -> None:
    ws = create_demo(tmp_path)

    async def body(client: Client) -> None:
        assert (await call(client, "reconciliation_summary"))["available"] is False
        ws.run()
        assert (await call(client, "reconciliation_summary"))["available"] is True
        answer = await call(client, "ask", question="How many matches need review?")
        assert "waiting for review" in answer["answer"]

    run_client(build_server(tmp_path, OfflineProvider()), body)


def test_stdio_server_process(root: Path) -> None:
    """Integration: start `python -m tally mcp` and talk to it over stdin/stdout."""
    before = fingerprint(root)
    env = {k: v for k, v in os.environ.items() if not k.startswith("ANTHROPIC_")}
    env.update({"TALLY_AI": "offline", "TALLY_DIR": str(root)})
    params = StdioServerParameters(command=sys.executable, args=["-m", "tally", "mcp"], env=env)

    async def body(client: Client) -> None:
        listed = await client.list_tools()
        assert {t.name for t in listed.tools} == TOOLS
        for name, args in (("reconciliation_summary", {}), ("review_queue", {"limit": 1}),
                           ("unmatched", {"limit": 1}), ("alerts", {"limit": 1}),
                           ("brief", {}), ("search_transactions", {"vendor": "Notion"}),
                           ("aggregate", {"group_by": "category"}),
                           ("ask", {"question": "How much cash do we have?"})):  # fmt: skip
            doc = await call(client, name, **args)
            assert json.dumps(doc)  # JSON-ready
        answer = await call(client, "ask", question="How much cash do we have?")
        assert answer["answer"].startswith("Cash on hand is $")

    run_client(params, body)
    assert fingerprint(root) == before, "the MCP server process changed the workspace"
