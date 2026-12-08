# ADR 0008: Stack

Status: accepted

## Context

Tally is a library first (reconciliation, alerts, metrics) with four surfaces over it: a
CLI, an MCP server, an HTTP API and a dashboard. It handles money, so correctness and
types matter more than raw speed, and it must be easy to install for a finance-minded
developer.

## Decision

- **Python 3.12+** for the core and every surface except the dashboard. The data sizes
  (thousands of transactions per year for a startup) do not need anything faster, and
  the ecosystem has what we need: pydantic for validated models, httpx for a client with
  pluggable transports (which makes record and replay simple), rapidfuzz for vendor
  similarity, the official Anthropic and MCP SDKs.
- **uv** for environments and a lock file, **hatchling** to build, a src layout, one
  distribution (`tally-recon`) with a `tally` console script.
- **Typer** for the CLI, **FastAPI** for the HTTP API (the OpenAPI schema is a
  by-product that the dashboard's types are generated from), **mcp** `MCPServer` for the
  MCP server.
- **ruff** and **mypy --strict** on all Python, **pytest** with Hypothesis for property
  tests and pytest-cov with per-package floors.
- **Next.js (App Router) with TypeScript strict** for the dashboard, **pnpm**, Vitest for
  unit tests, Playwright for end-to-end tests against the real API. No UI kit: a small
  stylesheet with a neutral palette keeps the bundle small and avoids borrowing any
  brand's look.
- No database. A workspace is a directory: a gzipped JSON snapshot of the bank data,
  YAML config and trust rules, a JSON decision store, a JSONL audit log and JSON reports.
  These are easy to inspect, diff and back up.

## Consequences

- Two toolchains (Python and Node) in one repository; CI runs both.
- File-based state means one writer per workspace. The API serializes decisions with a
  lock and is meant to run as one process per workspace.
- Dependencies are pinned exactly in `pyproject.toml` and locked in `uv.lock` and
  `pnpm-lock.yaml`; CI audits both.
