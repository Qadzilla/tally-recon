# Tally build plan

This file is the working plan. Each phase has a goal, a design, a test plan, acceptance
criteria and review notes. Review notes record what a self-review found and what was
changed in response.

Names: product "Tally", distribution and repository `tally-recon`, import package `tally`,
console script `tally` (see `docs/adr/0010-naming.md`).

## Global conventions

- Money is `int` minor units plus an ISO 4217 code everywhere (ADR 0001).
- All machine outputs carry `schema_version` and change additively within a version
  (ADR 0007).
- The LLM never produces a number the user sees without validation against computed
  facts (ADR 0005).
- No test touches the network. One opt-in smoke test (`-m sandbox`) calls the sandbox.
- Every number in the README and docs comes from a command listed in
  `docs/VERIFICATION.md`.

---

## Phase 0: Reconnaissance

Goal: understand the Rho API from its docs, spec and sandbox before writing a client.

Design: read the guides and spec; call every `GET` list endpoint on the sandbox; record
responses; note types, enums, pagination, rate limits and error shapes.

Acceptance:
- `docs/rho-api-notes.md` written from the spec and sandbox calls.
- Name availability checked: `tally` is taken on PyPI; `tally-recon` is free on PyPI and
  GitHub.
- This plan written.

Review notes:
- Found `bank_description` in sandbox transactions that the spec lacks; recorded as drift.
- Found signed URLs in statement `pdf_url`; the recorder must scrub them (Phase 2).
- Corrected the operation count in the notes after re-counting (55 operations, 42 `GET`).

## Phase 1: Scaffold

Goal: a monorepo that lints, type-checks, tests and builds from day one.

Design: `python/` (uv, hatchling, src layout), `web/` (Next.js, pnpm), `docs/`,
`fixtures/`, `.github/workflows/ci.yml`, MIT license, `.env.example`, `CONTRIBUTING.md`,
pre-commit with ruff, mypy and a secret scan.

Test plan: a smoke test imports `tally` and checks `__version__`.

Acceptance: `uv run ruff check`, `uv run mypy`, `uv run pytest` pass; CI workflow defined.

## Phase 2: Rho client

Goal: a read-only, typed, polite client.

Design:
- `rho/routes.py`: allow-list of `(GET, path template)` pairs. Any other method or path
  raises `ForbiddenRouteError` before I/O.
- `rho/client.py`: `httpx` transport, token from env only, pacing (token bucket),
  retries with capped exponential backoff and jitter, `Retry-After` handling, cursor
  iteration, problem-details errors with token redaction.
- `rho/models.py`: pydantic models for the resources Tally reads, `extra="allow"`.
- `rho/recording.py`: record and replay transport. Recording scrubs tokens, signed URL
  query strings and `Authorization` headers, and refuses to write anything token-like.
- `rho/redact.py`: redaction helpers used by errors, logs and the recorder.

Test plan: allow-list tests (every spec write route rejected, every non-allow-listed GET
rejected); retry and backoff with a fake clock; `Retry-After` positive and zero;
pagination across replayed fixtures; problem-details parsing including text bodies;
redaction in exception messages, `repr`, logs and recorded files; model drift test
against `fixtures/rho/openapi.yaml`; fixture secret scan.

Acceptance: coverage of `tally.rho` at least 90%; no network in tests.

Review notes:
- `parse_minor_units` accepted `"--5"` as 5 (two sign markers cancelled). Fixed: at most
  one sign marker; `"--5"`, `"(-5)"` and `"-5-"` are rejected. Tests added.
- `"1,5"` would have been read as 15 dollars. Fixed: commas must group thousands.
- The secret scanner flagged fake tokens in our own tests. Tests now build fake tokens at
  runtime; the scanner was not weakened.
- Two `float()` calls in the client (seconds, request counts) are not money; they carry
  the guard's opt-out comment with a reason.
- Coverage: rho 99%, models 99%.

## Phase 3: Domain models and ingest

Goal: one normalized record shape from any source file.

Design: `Money` (strict int, currency validated, decimal-string parser using the ISO
minor-unit table, no floats), `BankTransaction` (from Rho), `SourceRecord` (from files).
Adapters: `gl` (QuickBooks/Xero-style general ledger with debit/credit columns), `bills`
(AP), `receipts` (expense report / card receipts), `generic` (YAML column mapping).
Adapters return records plus row-level errors; they never guess silently.

Test plan: parsing of amounts (commas, parentheses, minus signs, currency symbols,
`1.005` rejected for USD, JPY zero decimals); dates in several formats; malformed CSVs
(missing columns, bad encodings, empty file, BOM); unicode vendor names; mapping file
validation with clear messages; property tests that parse(format(x)) == x.

Acceptance: coverage of `tally.ingest` and `tally.models` at least 90%.

Review notes:
- QuickBooks "Total for ..." footers sit in the Date column; the first total-row check
  missed them. Fixed: a row whose first cell starts with "Total" and whose date does not
  parse is skipped and reported as skipped.
- `BankTransaction.date` shadowed the `date` type for mypy; switched to `dt.date`.
- European exports ("1.234,56", `;` delimiter) are supported only through an explicit
  `decimal_separator` and `delimiter` in the mapping file, never guessed.
- Unpaid bills fall back from paid date to due date per row, not per file.
- One test expectation was wrong (a vendor cell "2" is valid); corrected.
- Coverage: ingest 98%.

## Phase 4: Synthetic data

Goal: measurable ground truth before writing the matcher.

Design: `synth.generate(transactions, seed, difficulty)` produces a GL CSV, a bills CSV,
a receipts CSV and `ground_truth.json`. Planted reconciliation problems: missing in books,
missing in bank, amount mismatch, date shift, vendor variant, duplicate entry, split
payment (one bank, many records), batched entry (many bank, one record). Planted
anomalies: spike, new vendor, duplicate charge, unusual timing, round number,
subscription price change. Vendor variants come from generic transformations (case,
legal suffixes, processor prefixes, store numbers, truncation, typos), never from the
matcher's alias dictionary.

Test plan: same seed gives byte-identical files; ground truth references only IDs that
exist; every planted problem is present in the files; difficulty changes rates.

Review notes:
- The first draft copied the bank description into every GL memo, which would let a
  matcher score vendor variants by reading the memo. Now only about half the GL rows
  carry it (as a bank-feed import would); the rest have the note or nothing.
- The bundled sandbox snapshot is rebuilt from the cassettes by
  `scripts/build_snapshot.py`; a test rebuilds it and compares bytes, so the shipped
  file cannot drift from the fixtures.
- Planted anomalies use fictional vendor names that a test checks are absent from the
  sandbox data.
- Generation for one seed at all three difficulties runs in about 1.3 seconds.

## Phase 5: Reconciliation engine

Goal: deterministic, explainable matching.

Design: per source, candidate generation with date and amount blocking; scoring;
tiers exact, strong, fuzzy; deterministic greedy assignment with documented tie-breaks;
bounded subset search for one-to-many and many-to-one; unmatched items with reasons;
multi-source join per bank transaction; report with balancing totals.

Test plan: unit tests per tier; tie-break tests; golden report on a fixed synthetic set;
Hypothesis properties: every input accounted for exactly once per source, amounts
conserved, output identical under input shuffling, confidence in [0, 1].

Review notes:
- First tolerance rule (5% or $50) would let a duplicate ledger entry pair with an
  unrelated same-vendor charge. Records that repeat a matched record are now set aside
  as possible duplicates before the tolerance pass.
- Pass order matters: equal-amount pairs, then exact-sum groups, then tolerance pairs.
  The ADR explains why each comes before the next.
- Confidence is integer basis points so it sorts and serializes exactly.
- The totals identity is checked from independently summed parts; an imbalance raises.
- One test expectation was wrong (a 20% gap is reported as a near miss, which is the
  intended behavior); corrected and a separate no-candidate case added.
- Tuning seeds, hard difficulty: ledger link F1 about 0.995. Date shifts of 8 days are
  not matched because the default window is 7 days; recorded as a known limitation.
- Coverage: reconcile 97%.

## Phase 6: Trust rules, review queue, audit trail

Design: YAML trust rules per field with optional vendor or category scope; specificity
ordering (vendor > category > default) with same-specificity duplicates rejected, so file
order never matters. Review items get content-derived IDs; decisions persist in
`.tally/decisions.json` and are re-applied (rejections become pairing constraints).
Audit log: append-only JSONL with a SHA-256 hash chain; `tally audit verify` checks the
chain, folds decisions and compares them to the decision store, and re-runs the last
reconciliation to check its digest.

Test plan: rule validation errors; order independence property; decisions re-applied on
re-run; tampering with any log line is detected; replay reproduces state.

Review notes:
- `verify` first compared decision sets with Python sets of pydantic models, which fails
  because decisions hold lists. Now compares per match id.
- The workspace config writer dumped every default (a long, noisy file). It now writes
  only non-default values plus version and time zone; a test checks the round trip.
- A rule may not be scoped by both vendor and category; that keeps "most specific wins"
  a total order and makes rule order irrelevant (property test).
- Two test regexes were wrong (unescaped parentheses); fixed with `re.escape`.
- Coverage: audit 97%, workspace 97%, trust 99%, decisions 100%.

## Phase 7: Benchmark

Design: `tally bench` runs seeds by split (tuning seeds 1-5, held-out evaluation seeds
101-105) and difficulty (easy, medium, hard); reports precision, recall and F1 per
problem type and runtime; writes `docs/benchmark.md`. Engine changes are evaluated on
tuning seeds only.

Review notes:
- The first scoring draft subclassed the counter to carry a second numerator, which
  was lost when results were summed. `Tally` now has separate `correct/predicted`
  (precision) and `found/actual` (recall) fields, and F1 is computed from the counts.
- Metric definitions were written before looking at results and were not changed
  afterwards (for example, every unmatched record counts as a predicted
  `missing_in_bank`, including near misses).
- Tried a 10-day date window on tuning seeds (medium and hard): hard date-shift recall
  rose from 84% to 100%, but medium `missing_in_bank` recall fell from 100% to 99.4%
  because books-only entries began pairing with unrelated charges. Kept 7 days:
  a missed match surfaces for review, a wrong match hides a problem.
- `docs/benchmark.md` is written only by `tally bench --write` (Phase 11 wires the
  command; Phase 8 adds the alert section).

## Phase 8: Alerts and brief metrics

Design: detectors share `Detector.detect(context) -> list[Alert]`. Each alert has a
stable ID, severity, transaction IDs, integer/string facts and an explanation built from
those facts. Brief metrics: cash by account, net burn, runway (method stated), largest
movements, new vendors, reconciliation status, open review items, top alerts.

Test plan: each detector on hand-built inputs (positive, negative, edge); benchmark
section for alerts against planted anomalies, with a baseline run on unmodified data.

Review notes:
- The first spike rule compared each charge with the vendor's all-time median. The
  sandbox's usage-based vendors grow 10-20x over the year, so the unmodified data
  produced 196 spike alerts in 90 days. The rule now uses the median of the previous 60
  days (or the last 6 charges for sparse vendors); the baseline is 15 alerts in total.
- The synthetic generator planted some anomalies months before the 90-day alert window
  and some round payments to payees that are always paid round amounts (rent). The
  generator now plants every anomaly in the last 60 days, round payments only to payees
  not normally paid round amounts, and spikes relative to recent spend. Detector
  thresholds were not changed to fit the generator; hard spikes (2.5-3.5x) below the 3x
  threshold are expected misses.
- Alert precision is reported strictly and adjusted against a baseline run on the
  unmodified sandbox data, because the sandbox has its own real irregularities.
- The golden reconciliation report was regenerated because the synthetic data changed
  (more March anomalies); the engine did not change.
- Brief averages round toward zero so a negative average is never overstated.
- Two test expectations were wrong (a May jump was correctly flagged; round test amounts
  also triggered the round-number detector). Fixed the tests; added a test for the
  first-payment wording.
- Coverage: insights 100%.

## Phase 9: AI layer

Design: `LLMProvider` protocol; `OfflineProvider` (deterministic templates);
`ClaudeProvider` (Anthropic SDK, model from `TALLY_MODEL`). Validator extracts money,
numbers, dates, percentages and IDs from model output and checks each against the facts
given to the model; one retry with errors fed back; then template fallback with a logged
reason. Prompts live in `ai/prompts/*.md` with a version header. Categorization: MCC map,
vendor dictionary, then LLM, with source recorded and a cache.

Test plan: adversarial outputs (wrong amount, invented ID, wrong date, extra number,
rounded amount, percent) must fail; good outputs pass; retry then fallback path with a
fake provider; Claude provider tested with a mocked HTTP transport.

Review notes (phase 9):

- Built: `ai/provider.py` (protocol, offline provider, `make_provider`), `ai/claude.py`,
  `ai/validators.py`, `ai/phrase.py`, `ai/brief.py`, `ai/categorize.py`, prompt files
  `brief`, `categorize`, `qa` (version 1). ADRs 0005 and 0006.
- Default model is `claude-opus-5-5` (overridable with `TALLY_MODEL`); server-side
  refusal fallback enabled on models that support it.
- Found by tests and fixed in code: the template printed a high-severity alert count
  that was not in the facts (counts now live in the payload); vendor normalization
  strips "LLP" so the `llp` rule never fired (rules now also see the raw name).
- Test corrected: `$11,048,885` is a correct dollar rounding of `$11,048,884.80`; the
  adversarial case now uses `$11,048,886`, and the correct rounding is a passing case.
- The SDK (2.18) sends the API key as `authorization: Bearer`, not `x-api-key`; the
  test checks that the key appears only in one of those headers.
- Known limits: numbers written as words are not checked; the validator checks figures,
  not whether a sentence's reasoning is sound. Offline categorization leaves 18 sandbox
  transactions uncategorized; no rules were added for them.
- Checks: 446 tests pass; ruff, mypy strict, money guard clean; `tally/ai` coverage 98%
  with a new 90% floor.

## Phase 10: Q&A

Design: tools over local data (search, aggregate, reconciliation status, alerts,
balances). Claude path: tool-use loop, answer must cite IDs or report sections returned
by tools; validated like the brief. Offline path: a deterministic intent parser over the
same tools. Refuses when tools cannot support an answer.

Test plan: evaluation set of 40 questions with expected answers or refusals; score
reported by `tally eval qa` and written to `docs/qa-eval.md`.

Review notes (phase 10):

- Built: `ai/tools.py` (five read-only tools), `ai/periods.py`, `ai/qa.py` (offline
  answerer over fixed question shapes, model tool loop with one correction round,
  fallback to offline), `ai/qa_eval.py`, `scripts/qa_oracle.py` (independent expected
  answers from the raw files).
- Evaluation set grew to 60 questions in three splits. dev (25) was used to build the
  answerer. held-out (15) was committed before the answerer was written but by the same
  author, so it is not blind. blind (20) was written by a separate agent that never saw
  the code, committed (e351a39) before the answerer ran on it, with the answerer frozen
  at c0ea7b6/09be81a.
- Offline scores: dev 25/25, held-out 15/15, blind 17/20. The three blind failures are
  kept and reported, not fixed against the blind set:
  - b06 "Which five vendors ... the most": the top-vendors shape needs "top N" in digits,
    so it was answered as total spend.
  - b08 "How much cash came in ...": "cash" routes to balances before money-in, so it
    reported cash on hand.
  - b11 "first half of 2026": not a recognised period, so the whole year was used.
  These show what the offline parser is: fixed shapes that break on rephrasing. The model
  path exists for open questions; it has not been scored here (no API key in this
  environment), so its score is not claimed.
- Test assumptions corrected while writing tests (code unchanged): the fuzzy vendor match
  does accept "Open" for "OpenAI"; search results are truncated at 20; the bank summary
  also counts excluded statuses (pending, failed, awaiting approval).
- Checks: 544 tests pass; ruff, mypy strict, money guard clean; `tally/ai` coverage 99%.

## Phase 11: CLI

Commands: `fetch`, `demo`, `synth`, `reconcile`, `review list|accept|reject`, `alerts`,
`brief`, `ask`, `bench`, `eval`, `audit verify`, `serve`, `mcp`. Human text by default,
`--json` everywhere.

Review notes (phase 11):

- Built `tally/cli/main.py` and `cli/render.py`: `fetch` (sandbox by default,
  `--production` needs `RHO_API_TOKEN`), `demo`, `synth`, `init`, `reconcile`,
  `review list|accept|reject`, `audit verify`, `alerts`, `brief`, `ask`, `bench`,
  `eval qa`. `serve` and `mcp` come with phases 12 and 13. Every command has `--json`;
  expected errors print one redacted line and exit 2; a problem found (unbalanced totals,
  failed verification) exits 1.
- Review decisions re-run the reconciliation by default so the queue reflects them.
- Found while testing and fixed: a workspace with no sources failed with "no period
  configured", and `review list` without a workspace said "no report yet". Both now say
  what is actually missing.
- `docs/benchmark.md` and `docs/qa-eval.md` are now generated by `tally bench --write`
  and `tally eval qa --ai offline --write`.
- The opt-in sandbox smoke test (`pytest -m sandbox`) was run once against the live
  sandbox: fetch, alerts and ask all succeeded.
- Checks: 562 tests pass; CLI coverage 93%.

## Phase 12: MCP server

Read-only tools: `reconciliation_summary`, `review_queue`, `alerts`, `brief`,
`search_transactions`, `ask`. Integration test starts the server over stdio and calls
each tool.

Review notes (phase 12):

- Built `tally/mcp/server.py` on the mcp 2.x `MCPServer` API (FastMCP was renamed in
  2.0) and `tally mcp` / `python -m tally mcp`. Tools: `reconciliation_summary`,
  `review_queue`, `unmatched`, `alerts`, `brief`, `search_transactions`, `aggregate`,
  `ask`. All are annotated read-only, idempotent and closed-world.
- Read-only is enforced by construction (no tool runs a reconciliation, records a
  decision, writes a cache or calls Rho) and checked by tests that hash every workspace
  file before and after a full session, in-process and over stdio.
- The integration test starts `python -m tally mcp` as a subprocess and calls every tool
  over stdio. Data reloads when the snapshot or report changes on disk.
- The test package is `tests/mcp_server`, not `tests/mcp`, so import sorting never
  mistakes the SDK for a local package.

## Phase 13: Local API

FastAPI under `/v1`, envelope `{schema_version, data, next_cursor}`, opaque cursors,
OpenAPI schema exported to `web/openapi.json` for type generation.

Review notes (phase 13):

- Built `tally/api/` (app, schemas, pagination), `tally/service.py` (shared cached
  reader, now also used by the MCP server), `tally serve`, `scripts/export_openapi.py`
  and ADR 0007. Fourteen routes under `/v1`; the only writes are review decisions,
  refused with 403 when read-only (the hosted demo).
- `app_from_env` builds the hosted app from environment variables, including a demo
  workspace created at startup, and chooses the AI provider from the same mapping.
- Tests: every route, a full cursor walk with no repeats, filter-mismatch and stale
  cursors, decisions persisting into later reports and the audit log, read-only mode,
  CORS, and the committed OpenAPI file being current. A live `tally serve` run answered
  `/v1/health`, `/v1/review` and `/v1/ask` over HTTP.

## Phase 14: Dashboard

Next.js App Router, TypeScript strict. Pages: reconciliation (landing), review, alerts,
brief, ask. Types generated from the API schema. Vitest unit tests; Playwright e2e
against the API on fixtures; Playwright screenshots for the README.

Review notes (phase 14):

- Built `web/` with Next.js 16 (App Router), React 19, TypeScript strict
  (`noUncheckedIndexedAccess` on). Pages: reconciliation (landing: coverage, per-source
  balancing bridge, unmatched lists), review (accept/reject with notes, disabled when
  the API is read-only), alerts (type and severity filters), brief, ask (citations as
  chips, refusals marked).
- Types come from `web/openapi.json` via openapi-typescript; `pnpm check:api` fails when
  the generated file is stale (checked by hand: exit 0 when current, 1 after an edit).
- Money is formatted from integer cents with integer arithmetic; non-integers throw.
  The brief's Markdown is rendered to React elements by a small renderer, never as HTML.
- ESLint (next core-web-vitals + typescript) flagged the first data hooks for calling
  setState inside effects; they were rewritten with request-keyed state and
  `useEffectEvent` rather than suppressing the rule.
- Vitest: 18 tests (formatting, API client errors and schema check, Markdown and
  citations, review card). Playwright: 5 tests against a real `tally serve --demo`
  (offline AI) and a production build; they also write docs/screenshots/*.png.
- Node 22 is required (vitest 5); `.nvmrc` pins it.

## Phase 15: Deployment

Hosted demo on sandbox fixtures in offline AI mode. Neither the Vercel nor the Railway
CLI is authenticated on this machine, so this phase produces configuration and
`docs/deploy.md`.

Review notes (phase 15):

- Checked the CLIs: Vercel prompted for a login and Railway reported an invalid saved login,
  so nothing was deployed. Config: `Dockerfile` (multi-stage, uv-locked, non-root, demo +
  read-only + offline AI baked in, listens on `$PORT`), `.dockerignore`, `railway.json`
  (Dockerfile builder, `/v1/health` health check) and `web/vercel.json`.
- Docker is not installed here. The image's install and `CMD` were replayed in an empty
  directory with an empty environment: health 200, reconciliation 200, ask 200 and a
  review decision 403 `read_only`. A `docker` CI job builds the real image and checks the
  same things.
- `.env.example` named variables the code never read (`TALLY_AI_PROVIDER`,
  `TALLY_WORKSPACE`, `TALLY_RHO_ENV`, `TALLY_TIMEZONE`). Rewritten from a grep of the
  environment variables the code reads, and it now says Tally does not load `.env` files.
- `docs/deploy.md` says plainly that the demo is not deployed, and lists the hosted demo's
  limits (no auth, no rate limiting, state rebuilt on start).

## Phase 16: Documentation

README, architecture, ADRs, product write-up, benchmark (generated), API notes, deploy,
verification map, changelog, contributing.

Review notes (phase 16):

- Written: README (reconciliation first, real `tally demo` output, screenshot from the
  e2e run), `docs/architecture.md` (Mermaid), `docs/product.md`, `docs/VERIFICATION.md`,
  ADRs 0001 (integer money), 0008 (stack), 0009 (read-only and secrets), 0010 (naming),
  CHANGELOG 0.1.0, CONTRIBUTING rewritten.
- Every claim in the new ADRs was checked against the code before committing. Three were
  wrong in the first draft and corrected: the money round-trip property test samples
  four currencies (not all); log lines are tested to never contain the token (they do
  not pass through `redact()`); not every JSON money field has a `_cents` suffix.
- Stale text found and fixed: CONTRIBUTING pointed at `web/README.md` and
  `python/tests/golden/` (neither exists) and the wrong regeneration variable; the package
  README and ADR 0010 said `pip install tally-recon`, but nothing is published to PyPI.
- `tests/test_docs.py` checks that every test named in `docs/VERIFICATION.md` exists and
  that relative links in the README and docs resolve, so a renamed test cannot leave a
  claim pointing at nothing.
- CI (previous commit): generated-file checks, benchmark and Q&A eval in the job
  summary, web checks and build, Playwright e2e, Docker image check, pip-audit and
  pnpm audit (both clean locally), coverage badge published to a `badges` branch. The
  repo scripts were not linted before; now they are, and their findings were fixed.
- README numbers come from `docs/benchmark.md`, `docs/qa-eval.md` and `tally demo`; each
  is mapped in `docs/VERIFICATION.md`. The README states the weak spots (hard date-shift
  recall, hard missing-in-bank precision, blind Q&A failures, unscored model path, demo
  not deployed).
- Checks: 588 tests passed before the docs tests were added (20 more since); ruff, mypy
  strict (now including scripts), money guard clean; coverage 99% lines.

## Phase 17: Final audit

Fresh clone, follow the quickstart, run every command in `docs/VERIFICATION.md`,
independent review, fix, repeat.

Review notes (phase 17):

- Fresh clone into an empty directory, Python 3.13 (the development machine used 3.12).
  The README quickstart (`uv tool install ./python`, `tally demo`) printed exactly the
  output in the README. `review accept`, `audit verify`, `brief` and `ask` (including a
  refusal) worked from the installed tool.
- Every command in `docs/VERIFICATION.md` was run there. All passed except two tests that
  depended on the Python version: FastAPI's 422 description comes from `HTTPStatus`,
  whose phrase changed in 3.13 ("Unprocessable Content"), so `web/openapi.json` differed;
  and `gzip.compress` writes a different OS byte in its header on 3.13, so the bundled
  snapshot was not rebuilt byte for byte. Fixed by pinning the 422 description in the
  schema and writing the gzip header explicitly; a test for each. CI runs 3.12 and 3.13.
- An independent reviewer (a separate agent given the code, not my conclusions) reported
  seven findings. All were confirmed and fixed, each with a test that fails without the
  fix:
  1. Figures could be laundered through tool arguments: the model could pass a number
     as a tool argument and then cite it as a fact. Tool arguments no longer count as
     facts, and filter values are checked against the data.
  2. Cutting lines from the end of the audit log went undetected (the rest of the chain
     still links). Added `audit.head`; verify also fails when a report exists without a
     recorded run.
  3. Review decisions were keyed by ids only; record ids fall back to row numbers, so
     inserting a CSV row moved an accepted decision to another record. Decisions now
     carry a content digest and lapse when the items change; deciding on a stale report
     is refused (API 409).
  4. Two vendor-scoped trust rules (books name and bank counterparty) could both apply,
     and the first listed won, contrary to "order never matters". Now every applicable
     rule must allow the difference; conflicting sides go to review. The order property
     test now includes such a pair and fails on the old code.
  5. Validator gaps: currency codes and `US$` before amounts, numbers glued to letters,
     and some list markers were not checked. Fixed with tests for each shape.
  6. The dashboard assumed two decimal places for every currency. It now has the same
     minor-units table as the Python side, and a Python test keeps the two in sync.
  7. `RedactingFilter` was defined and tested but never installed. Tally's loggers now
     carry it, and the Rho token and Anthropic key are registered with it.
  Lower-severity notes also fixed: alert text was always formatted in dollars and a
  vendor's history mixed currencies; a rejected model brief repeated the rejected
  figures in its fallback reason; the Claude client could read a different key from the
  one the provider check saw; the API and MCP server reloaded their data only when the
  snapshot or report changed, not when `tally.yaml` (timezone) or `category_rules.yaml`
  did. One note was accepted as is: if the offline template itself fails validation
  (a bug, never seen), `phrase.py` logs an error and still returns the template.
- After the fixes, a second fresh clone on Python 3.13 (commit 4f195bb): quickstart output
  identical to the README; review accept, audit verify (head hash printed), ask and an
  advice refusal worked; 640 tests passed; ruff, format, mypy strict and the money guard
  clean; every coverage floor met (overall 99%); oracle, OpenAPI and secret scan clean;
  `tally bench` and `tally eval qa` changed only timing and timestamp lines; pip-audit
  and pnpm audit clean; dashboard check:api, typecheck, lint, 19 unit tests, build and 5
  Playwright tests passed.

## Phase 18: Publish

Public GitHub repository `tally-recon`, green CI, topics, `v0.1.0` release.
