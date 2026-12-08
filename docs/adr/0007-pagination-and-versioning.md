# ADR 0007: Versioned envelopes and opaque, fingerprinted cursors

Status: accepted

## Context

The dashboard, scripts and other tools read Tally over HTTP (`tally serve`), the CLI
(`--json`) and MCP. Their consumers need to know which shape they are reading, and list
endpoints can be long (thousands of matches). The data under a list changes whenever a
reconciliation runs or a review decision is recorded.

## Decision

- HTTP routes live under `/v1`. Every response is an envelope:
  `{schema_version, data, next_cursor}`; list responses add `total`. Errors are
  `{schema_version, error: {code, message}}` with stable `code` values
  (`workspace_not_ready`, `no_report`, `invalid_cursor`, `stale_cursor`,
  `invalid_filter`, `match_not_found`, `read_only`). Request validation errors keep
  FastAPI's documented 422 shape.
- `schema_version` (currently `1.0`) changes minor for additive fields and major for
  anything that removes or changes a field; a major change gets a new `/v2` prefix.
  The CLI's `--json` documents, the reconciliation report, the brief and the benchmark
  each carry their own `schema_version` on the same rule.
- Cursors are opaque strings. Inside is the next offset, the first 16 hex characters of a
  fingerprint of the dataset (the report digest for reconciliation lists, the snapshot
  SHA-256 for transactions and alerts) and a hash of the filters. A cursor used with
  different filters is rejected with 400; a cursor for data that has changed is rejected
  with 409 `stale_cursor`, and the client starts again.
- The OpenAPI schema is exported to `web/openapi.json` by `scripts/export_openapi.py`;
  a test fails if the committed file is stale, and the dashboard's TypeScript types are
  generated from it.

## Alternatives considered

- Keyset pagination on IDs: stable under inserts, but the lists are sorted by severity,
  date or report order rather than ID, and the data only changes as a whole (a new run).
  Detecting the change and failing loudly is simpler and never silently skips items.
- Signed or encrypted cursors: nothing in a cursor is secret, and the server re-checks
  every field, so signing would add a key to manage for no gain.

## Consequences

- A client paging through review items while someone records a decision gets a 409 and
  must restart; for a local, single-user tool this is rare and the behaviour is explicit.
- Offsets cost O(n) per page; the lists are at most a few thousand items held in memory.
