# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- Today page, now the dashboard's home: cash, runway, this week against a typical week,
  what needs a decision, top spend, and what is new since your last visit. Backed by a
  new `GET /v1/today` endpoint whose figures are all computed in code.
- Keyboard review: `j`/`k` to move, `a`/`r` to accept or reject, `n` to write a note,
  `Esc` to leave it. Key auto-repeat never decides a run of matches.
- Subscriptions page and `GET /v1/subscriptions`: charges that follow a monthly billing
  day, with the monthly and yearly cost, the next expected date, twelve months of
  history, price changes, off-cycle charges, and subscriptions that stopped.
- Budgets page and `GET /v1/budgets`: monthly limits by category from
  `.tally/budgets.yaml`, spend so far, an even-pace marker, a month-end projection, and
  past months. `POST /v1/budgets` sets or removes a limit (local workspace only, recorded
  in the audit log, refused when the server is read-only). The demo ships with six.
- Bank statement import: `tally import` and `POST /v1/import` read Bank of America
  checking, savings and credit card CSV exports, and any CSV with date, description and
  amount columns, into a workspace of their own. Re-importing adds nothing; card payments
  and transfers between your accounts are not counted as spending.
- Settings page and `/v1/settings`: data source and accounts, statement import, a
  business or personal profile, categories of your own, vendor rules and vendor names.
  Every page, the brief and Ask use the workspace's categories.
- The header shows whether the data is sample data, your bank exports or your Rho
  account.
- Pinned questions: pin an Ask answer to Today (`POST /v1/settings/pinned`,
  `tally pin add`), answered again on every visit by the offline answerer
  (`GET /v1/pinned`, `tally pin list`). The demo ships with three.
- `tally notify`: a morning summary as a desktop notification (cash, what is new since
  the last one, alerts, budgets, pinned answers).
- `tally routine install|status|remove` (macOS): launchd agents that keep the API and
  dashboard running and send the morning summary at a set time.
- `pnpm build:local` and `tally serve --dashboard`: the dashboard as static files,
  served by the API on one origin.

### Changed

- Dashboard redesign: light theme, Geist Sans and Geist Mono, ruled tables, meters.
- The reconciliation page moved from `/` to `/reconciliation`.
- Ask (offline) refuses a question about a category the workspace does not have, and
  lists the ones it has, instead of answering for all spending.
- The secret scan also fails on workspace files, snapshots other than the bundled one,
  and bank statement exports.

### Fixed

- Transaction IDs from imported statements (`bx-...`) are recognized as citations and
  checked by the validator. Before, answers on imported data reported no citations, and
  the model path fell back to the offline answer every time.

## [0.1.0] - 2026-12-07

First release.

### Added

- Read-only Rho API client: GET allow-list enforced before any I/O, retries with
  `Retry-After` and capped backoff, cursor pagination, token from the environment only
  and redacted everywhere, record and replay of scrubbed fixtures.
- Integer money model and CSV ingest for general ledger, bills, receipts and a
  YAML-mapped generic format, with row-level errors.
- Reconciliation engine: exact, strong, fuzzy and group (split and batch) tiers,
  documented tie-breaks, unmatched items with reasons, per-source totals bridge that must
  balance, versioned JSON and text reports.
- Trust rules in YAML (per field, scoped by vendor or category), a review queue whose
  decisions are re-applied on every run while the items keep the content the reviewer
  saw, and a hash-chained JSONL audit log with a head file, verify and replay.
- Unusual spend alerts: spikes, new vendors, duplicate charges, unusual timing, round
  numbers, subscription price changes.
- Weekly founder brief with figures computed in code.
- AI layer: Claude and offline providers, versioned prompt files, an output validator
  with one retry then template fallback, categorization (rules, then model, with a
  cache).
- Q&A over the bank data with citations and refusals; a 60-question evaluation set with
  an independent oracle and a blind split.
- Synthetic data generator with planted problems and ground truth; `tally bench` with
  tuning and held-out seeds.
- `tally` CLI with `--json` on every command; read-only MCP server; FastAPI `/v1` API
  with opaque cursors and an exported OpenAPI schema; Next.js dashboard.
- Dockerfile, Railway and Vercel configuration for a read-only, offline demo (not
  deployed).
- CI: lint, format, strict types, tests with per-package coverage floors and a badge,
  small benchmark and Q&A evaluation, dashboard checks and build, Playwright end-to-end
  tests, Docker image check, dependency audits.

[Unreleased]: https://github.com/Qadzilla/tally-recon/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/Qadzilla/tally-recon/releases/tag/v0.1.0
