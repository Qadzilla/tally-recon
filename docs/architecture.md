# Architecture

Tally is a Python library with four thin surfaces over it. Everything that computes a
number lives in the library; the surfaces only read, format and serve.

```mermaid
flowchart LR
    subgraph sources["Inputs"]
        rho["Rho API (GET only)"]
        files["Books: ledger, bills,<br/>receipts CSV + mapping"]
    end

    subgraph core["tally (Python library)"]
        client["rho.client<br/>allow-list, retries,<br/>redaction"]
        snapshot["snapshot<br/>gzipped JSON"]
        ingest["ingest<br/>adapters to SourceRecord"]
        recon["reconcile<br/>engine, scoring, trust rules,<br/>decisions, report"]
        audit["audit<br/>hash-chained JSONL"]
        insights["insights<br/>alerts, brief metrics"]
        ai["ai<br/>providers, validator,<br/>brief, Q&A tools, categorize"]
        service["service<br/>cached workspace reader"]
    end

    subgraph surfaces["Surfaces"]
        cli["CLI (tally)"]
        mcp["MCP server (stdio)"]
        api["HTTP API /v1"]
        web["Dashboard (Next.js)"]
    end

    llm["Claude (optional)"]

    rho --> client --> snapshot
    files --> ingest --> recon
    snapshot --> recon
    snapshot --> insights
    recon --> audit
    recon --> insights
    insights --> ai
    recon --> ai
    ai <-. "validated text only" .-> llm
    snapshot --> service
    recon --> service
    service --> mcp
    service --> api
    recon --> cli
    insights --> cli
    ai --> cli
    api --> web
```

## The workspace

A workspace is a directory with a `.tally/` folder. It is the only state.

| File | Written by | Contents |
| --- | --- | --- |
| `tally.yaml` | `tally init`, `tally demo` | Time zone, period, sources (path, adapter, mapping), matching options |
| `snapshot.json.gz` | `tally fetch`, `tally demo`, `tally import`, `POST /v1/import` | Business, accounts and transactions as read from Rho, or from bank statement exports (one source per workspace) |
| `settings.yaml` | Settings page (`POST /v1/settings/...`), `tally import`, `tally pin` | Profile (business or personal), your own categories, vendor names, pinned questions |
| `trust_rules.yaml` | the user | Which differences may be auto-accepted (ADR 0003) |
| `decisions.json` | `tally review accept/reject`, `POST /v1/review/...` | Reviewer decisions, re-applied on every run |
| `audit.jsonl` | every run, decision, import, and budget or settings change | Append-only, SHA-256 hash chain (ADR 0004) |
| `reports/latest.json`, `latest.txt` | `tally reconcile` | The versioned reconciliation report, and its text form |
| `cache/categories.json` | `tally ask` | Category per vendor from the model, so each vendor is asked once |
| `cache/notify.json` | `tally notify` | The watermark of the last morning summary |
| `logs/` | the launchd agents (`tally routine install`) | Output of the always-on API and of the morning summary |
| `budgets.yaml` | the user, `POST /v1/budgets`, `tally demo` | Monthly spending limits by category |
| `category_rules.yaml` | the user, Settings page (`POST /v1/settings/rules`) | Your categorization rules, applied before the built-in ones and the model |
| `demo_ground_truth.json` | `tally demo` | What was planted in the demo data (used by tests and the benchmark, never by the engine) |

## Packages

`python/src/tally/`:

- `models/`: `Money` (integer minor units, ADR 0001), `BankTransaction`, `SourceRecord`.
- `rho/`: the read-only client (`routes.py` is the allow-list, ADR 0009), pydantic models
  of API resources, record and replay transport for fixtures, redaction.
- `snapshot.py`: reads a full snapshot through the client; saves and loads it; the
  bundled sandbox snapshot used by the demo and the benchmark.
- `ingest/`: CSV reading (encodings, BOM, delimiters), amount and date parsing, adapters
  for general ledger, bills, receipts and a YAML-mapped generic CSV. Bad rows become
  row-level errors, never guesses. `statement.py` reads bank statement exports into a
  snapshot (ADR 0011).
- `settings.py`: the workspace's profile, own categories, vendor names and own rules;
  checks that a category in use is never removed (ADR 0011).
- `reconcile/`: the engine (passes, tiers, tie-breaks; ADR 0002), scoring, vendor
  normalization, trust rules (ADR 0003), the decision store and the report with its
  balancing totals and text and JSON renderers.
- `audit.py`, `workspace.py`: the audit log with verify and replay; the workspace
  (config, run, decide).
- `insights/`: alert detectors (spike, new vendor, duplicate charge, unusual timing,
  round number, subscription price change) and brief metrics (cash, burn, runway,
  flows, largest movements, reconciliation status), Today, subscriptions, budgets, and
  pinned questions (answered offline; ADR 0012).
- `routine.py`: the morning summary, the desktop notification and the launchd agents
  (ADR 0012).
- `ai/`: provider protocol with Claude and offline implementations (ADR 0006), prompt
  files, the output validator (ADR 0005), phrasing with one retry then template
  fallback, the brief, categorization (rules, then model, with a cache), Q&A tools, the
  offline answerer, the model tool loop and the evaluation harness.
- `synth/`, `bench/`: the synthetic data generator with ground truth, and the benchmark.
- `service.py`: a cached, read-only view of a workspace shared by the MCP server and the
  API (reloads when the snapshot, report, settings or rules change). Vendor names are
  applied to what readers see; categories are worked out from the bank's own names.
- `cli/`, `mcp/`, `api/`: the surfaces.
- `devtools/money_guard.py`: the static check that keeps floats away from money.

`web/`: the Next.js dashboard. `src/lib/api-types.ts` is generated from `web/openapi.json`,
which `scripts/export_openapi.py` writes from the FastAPI app. `pnpm build:local` builds
it as static files that `tally serve --dashboard` serves on the API's origin.

## A reconciliation run

1. Load the config, the snapshot and each source file through its adapter.
2. Select bank transactions in the period. Settled ones are reconciled; pending, failed
   and awaiting-approval ones are counted and listed apart.
3. For each source, keep the bank transactions it covers (bills: ACH, wire, check;
   receipts: card; ledger: all) and run the passes in ADR 0002: re-apply accepted links,
   equal-amount pairs (exact, strong, fuzzy), split payments, batched entries, possible
   duplicates, tolerance pairs, then unmatched items with reasons.
4. Apply trust rules: a match whose differences are all within a rule is
   auto-accepted; otherwise it goes to the review queue with the reasons.
5. Build the report: per source counts, a totals bridge (records, minus unmatched
   records, plus match differences, plus unmatched bank, equals bank covered) checked
   from independently summed parts, and a per-transaction status across sources.
6. Append a `run` event with the report digest to the audit log, and save the report.

Same inputs give the same report, byte for byte: candidates are ordered by documented
keys, IDs are content-derived, and nothing depends on dict or file order (property tests
shuffle inputs).

## Where the model is, and is not

The model never computes a figure. For the brief, code computes every number and the
model may only phrase them; the validator extracts every amount, number, percentage,
date and ID from the text and rejects any that is not in the facts it was given. One
retry with the errors, then the template. For Q&A, the model calls the same read-only
tools as the offline answerer and its answer is validated against the tool results.
Every output says which path produced it. See ADR 0005.

## Versioning

Every machine output (report JSON, CLI `--json`, API envelopes, MCP results) carries a
`schema_version`. Fields are only added within a major version. The API is under `/v1`
with opaque cursors that are bound to the filter and to the data they were issued for
(ADR 0007).
