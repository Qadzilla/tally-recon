# Tally

[![CI](https://github.com/Qadzilla/tally-recon/actions/workflows/ci.yml/badge.svg)](https://github.com/Qadzilla/tally-recon/actions/workflows/ci.yml)
[![coverage](https://raw.githubusercontent.com/Qadzilla/tally-recon/badges/coverage.svg)](https://github.com/Qadzilla/tally-recon/actions/workflows/ci.yml)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

A finance tool I built for myself and use on my own bank account: what changed today,
subscriptions, budgets and answers that cite the transactions behind them. It also
reconciles a company's bank activity against its books, on the public Rho API.

For reconciliation, Tally reads bank transactions from Rho and your own books (general
ledger, bills, receipts, or any CSV), pairs them, and tells you what does not agree and
why. Every pair has a tier, a confidence and an explanation; every unmatched item has a
reason; the totals for every source balance to the cent. You decide in a YAML file which
differences may be accepted automatically. The rest goes to a review queue, and every
decision is kept in an append-only, verifiable audit log.

On top of the reconciled data it flags unusual spend, writes a weekly founder brief and
answers questions about your bank data with citations. It is read-only: it cannot move
money or change anything at the bank.

![Today, the home page: cash, runway, this week's spend and pinned questions answered with citations (sample data)](docs/screenshots/today.png)

![Reconciliation page of the dashboard, showing per-source totals that balance](docs/screenshots/reconciliation.png)

## Why I built it

I built Tally to use myself, and I do: my checking account's history is imported into
it, and it is where I check my money. I wanted to look once a day and trust what I saw,
and that set the rules. Every figure is computed in code, every answer cites the
transactions behind it, a model may phrase things but never decides a number, and
nothing in it can move money.

It started as bank reconciliation on the public Rho API. Using it on my own account is
what turned it into an everyday tool: a home page with what changed since my last visit,
subscriptions found from the charges themselves, budgets projected from my own spending,
the questions I ask most pinned to the top, and a summary that can arrive in the
morning. Each decision along the way, with the date and the reason, is in
[docs/decisions.md](docs/decisions.md).

## Quickstart

Needs Python 3.12+ and [uv](https://docs.astral.sh/uv/) (or pip). The demo uses the Rho
sandbox data bundled with the package and synthetic books with planted problems, so it
needs no account, no token and no network.

```bash
git clone https://github.com/Qadzilla/tally-recon.git
cd tally-recon
uv tool install ./python     # or, in a virtualenv: pip install ./python
mkdir ~/tally-demo && cd ~/tally-demo
tally demo
```

```text
Created a demo workspace in /Users/you/tally-demo/.tally (seed 1, medium).
Bank data: the recorded Rho sandbox. Books: synthetic, with planted problems.

Period 2025-12-01 to 2026-11-30: 2132 bank transactions
  reconciled 1973, partly reconciled 140, unreconciled 4, not covered 0
  bills: 95 matches, 5 need review, 3 unmatched bank, 0 unmatched records
  gl: 2055 matches, 90 need review, 34 unmatched bank, 55 unmatched records
  receipts: 1683 matches, 0 need review, 107 unmatched bank, 0 unmatched records
  totals balance
```

Then:

```bash
tally reconcile                  # full report: tiers, totals bridge, unmatched with reasons
tally review list                # matches waiting for a decision, with why
tally review accept <match-id>   # or reject; re-runs and records it in the audit log
tally audit verify               # checks the hash chain and replays the last run
tally alerts                     # unusual spend in the last 90 days
tally brief                      # weekly founder brief
tally ask "How much did we spend on AWS last month?"
```

Every command takes `--json` for machine-readable output with a `schema_version`.

To use your own data: `tally init` writes a `.tally/tally.yaml` to fill in with your
book exports, and `RHO_API_TOKEN=... tally fetch --production` reads your Rho account
(with a read-only token; `tally fetch` alone reads the sandbox).

### Your own bank statements

Tally also reads the CSV statement exports your bank's online banking offers, for an
account that is not at Rho. Bank of America checking, savings and credit card exports
are read in their own layouts; other banks work when the file has date, description and
amount (or debit and credit) columns. Keep the workspace in a folder of its own, outside
any repository:

```bash
tally --dir ~/Tally import ~/Downloads/stmt.csv --account "BofA checking"
tally --dir ~/Tally import ~/Downloads/card.csv --account "BofA card"
tally --dir ~/Tally serve
```

Importing the same file again adds nothing, so a newer export can simply be imported on
top. A workspace created this way uses the personal profile (Groceries, Dining, Housing,
Utilities and so on). The dashboard's Settings page shows the accounts, imports more
statements, adds categories of your own, files a vendor under a category (a rule that
also applies to future imports) and renames vendors whose bank names are unreadable.
Today, Subscriptions, Budgets, Brief and Ask all use your categories and names.
Reconciliation needs books to match against, so those pages are hidden for a bank export
on its own.

### Every day

Pin the questions you ask most, from the Ask page or with `tally pin add "..."`. Today
answers them on every visit, without a model, so the answers cost nothing and are the
same on every reload. `tally notify` sends a morning summary as a desktop notification:
cash, what is new since the last summary, new alerts, budgets over or at risk, and your
pinned answers. On macOS one command keeps the dashboard running and sends the summary
at a time you pick:

```bash
cd web && pnpm install && pnpm build:local && cd ..   # a static dashboard in web/out
tally --dir ~/Tally routine install --at 08:00 --dashboard web/out
```

The dashboard and the API are then at http://127.0.0.1:8000/, from one process that
starts at login. `tally routine status` shows the two launchd agents, `--dry-run` prints
them before installing, and `tally routine remove` takes them away. They hold no tokens
or keys. macOS shows `osascript` notifications under Script Editor's name, so if none
appears, allow notifications for Script Editor in System Settings. Elsewhere, run
`tally notify` from cron.

## Reconciliation

Each source (ledger, bills, receipts, mapped CSV) is matched separately against the bank
transactions it should contain. Passes run in a fixed order
([ADR 0002](docs/adr/0002-matching-and-scoring.md)):

| Tier | Meaning |
| --- | --- |
| exact | Same amount, same date, vendor names agree |
| strong | Same amount, dates or names differ a little |
| fuzzy | Amounts differ within tolerance, or dates or names differ more |
| group | One bank payment for several records (split), or several bank charges for one record (batch) |
| unmatched | No pair, with a reason: no candidate, near miss (naming the closest item), possible duplicate, or outside the period |

A match is accepted automatically only if every difference is allowed by a trust rule
([ADR 0003](docs/adr/0003-trust-rules.md)):

```yaml
# .tally/trust_rules.yaml
version: 1
rules:
  - field: amount          # default: amounts must agree exactly
    trust: bank
    max_difference_cents: 0
  - field: date
    trust: bank
    max_days: 3
  - field: amount          # travel often settles with small FX or fee differences
    category: Travel
    trust: bank
    max_difference_bps: 100
```

Ties are broken by documented keys, so the same inputs always give the same report, byte
for byte. Review decisions are re-applied on every run: an accepted pair is kept, a
rejected pair is never proposed again, for as long as the items keep the amounts, dates
and names the reviewer saw. Every run and decision is appended to a SHA-256-chained
JSONL log; `tally audit verify` detects edited, removed or reordered lines and replays
the last run to check the report digest. A rewrite of the whole log is detectable only
against a head hash you recorded elsewhere ([ADR 0004](docs/adr/0004-audit-log.md)).

Each source's report ends with a bridge: book records, minus unmatched records, plus
match differences, plus unmatched bank transactions, equals the bank total the source
covers. The identity is checked from independently summed parts; if it fails, the run
fails.

## How well it works

Measured on synthetic books with planted problems (missing entries, duplicates, amount
and date differences, vendor spelling variants, splits and batches) over the bundled
sandbox bank data. Tuning seeds were used during development; held-out seeds were not.
From [docs/benchmark.md](docs/benchmark.md), generated by `tally bench --write`:

| Held-out seeds | Precision | Recall | F1 |
| --- | --- | --- | --- |
| easy | 100.0% | 100.0% | 100.0% |
| medium | 99.9% | 99.9% | 99.9% |
| hard | 99.9% | 99.5% | 99.7% |

Weak spots, from the same report: at hard difficulty some dates are shifted 8 days,
past the default 7-day window, so date-shift recall is 82.5% on held-out seeds; and
precision of "missing in bank" at hard is 76.2%, because heavily altered records are
reported as unmatched rather than paired. Real exports are messier than synthetic ones.

Q&A is scored on 60 questions with expected answers computed by an independent script
([docs/qa-eval.md](docs/qa-eval.md), generated by `tally eval qa --write`). The offline
answerer scores 57/60. On the 20 questions written by someone who never saw its code it
scores 17/20; the three failures are rephrasings it does not recognise, and are kept in
the report. The model-backed path has not been scored.

## Other features

- **Alerts**: spikes against a vendor's recent spend, new vendors, duplicate charges,
  night and weekend payments, round amounts, subscription price changes. Each lists its
  transactions and the facts behind it.
- **Weekly brief**: cash, net burn, runway (method stated), the week's flows, largest
  payments, new vendors, alerts and reconciliation status. Figures are computed in code;
  a model may only phrase the summary.
- **Ask**: answers cite transaction IDs; questions the data cannot answer are refused.

With `ANTHROPIC_API_KEY` set (or `TALLY_AI=claude`), the brief and Q&A use Claude. Model
output is checked: every amount, number, date and ID in it must appear in the computed
facts or tool results. One retry with the errors, then the deterministic template
([ADR 0005](docs/adr/0005-llm-boundaries-and-validation.md)). Without a key everything
runs offline with the same figures ([ADR 0006](docs/adr/0006-offline-mode.md)).

## Surfaces

- **CLI**: `tally --help`. Human text by default, `--json` everywhere.
- **MCP server**: `tally mcp` serves read-only tools (summary, review queue, unmatched,
  alerts, brief, search, aggregate, ask) over stdio. For Claude Code:
  `claude mcp add tally -- tally --dir /path/to/project mcp`.
- **HTTP API**: `tally serve` serves `/v1` with cursor pagination and an OpenAPI schema
  at `/docs` ([ADR 0007](docs/adr/0007-pagination-and-versioning.md)).
- **Dashboard**: `web/`, Next.js. A Today page (cash, runway, what needs you, what is new
  since your last visit), then pages for reconciliation, review (keyboard-driven: `j`/`k`,
  `a`/`r`, `n`), alerts, subscriptions (every monthly charge, its yearly cost, next date
  and price history), budgets (monthly limits by category with pace, set from the page or
  in `.tally/budgets.yaml`), brief, ask (pin an answer to Today), and settings (data
  source and accounts, statement import, categories, vendor rules and names, pinned
  questions). `pnpm build:local` builds it as static files that `tally serve
  --dashboard web/out` serves next to the API.
  Types are generated from the API's OpenAPI schema.

```bash
uv --project python run tally --dir "$(mktemp -d)" serve --demo
```

```bash
cd web && pnpm install && pnpm dev   # http://localhost:3000, needs Node 22
```

## Safety

- Read-only against the bank: the client allows `GET` on a fixed list of routes and
  refuses everything else before any I/O. Tests try every write operation in the API
  spec ([ADR 0009](docs/adr/0009-read-only-and-secrets.md)).
- The Rho token is read from `RHO_API_TOKEN` only, never written to disk, and redacted
  from errors and output. Recorded test fixtures are scrubbed and scanned.
- Money is integer cents everywhere; a static check fails the build on floats near money
  ([ADR 0001](docs/adr/0001-integer-money.md)).
- Development, tests and the demo use the Rho sandbox and synthetic data only.
- Imported bank data stays on your computer, in the workspace folder. Import refuses a
  workspace inside a git repository that does not ignore `.tally/`, and the secret scan
  fails on workspace files, snapshots and bank-export CSVs in the repository
  ([ADR 0011](docs/adr/0011-local-data-and-settings.md)).

## Documentation

- [Product](docs/product.md): who it is for, what it does and does not do.
- [Architecture](docs/architecture.md): packages, data flow, the workspace.
- [Decisions](docs/adr/): integer money, matching, trust rules, audit log, model
  boundaries, offline mode, pagination and versioning, stack, read-only and secrets,
  naming, local data and settings, pinned questions and the daily routine.
- [Decision log](docs/decisions.md): every product and design decision in order, with
  why.
- [Benchmark](docs/benchmark.md) and [Q&A evaluation](docs/qa-eval.md): generated by
  commands, not written by hand.
- [Rho API notes](docs/rho-api-notes.md): what the client relies on, and drift found.
- [Deploying the demo](docs/deploy.md).
- [Verification](docs/VERIFICATION.md): each claim in this README and the command or
  test that checks it.
- [Changelog](CHANGELOG.md), [Contributing](CONTRIBUTING.md).

## Known limitations

- Books come in as CSV exports; there is no direct accounting-system integration.
- No FX: amounts are compared per currency.
- The default date window is 7 days; payments booked later than that are not paired
  automatically (they appear as near misses).
- The offline Q&A recognises fixed question shapes and refuses others; open-ended
  questions need the model path, which has not been scored.
- Offline categorization leaves vendors no rule covers as `Uncategorized`; a rule set
  from the Settings page fixes that for good.
- The statement importer is tested on synthetic files in Bank of America's layouts, not
  yet on real exports, so a layout change at the bank may need a fix. Vendor names come
  from cleaning the bank's description and can be imperfect; renaming fixes how they show.
- Only questions the offline answerer can answer can be pinned; one only the model can
  answer is refused with the reason.
- The always-on routine is for macOS (launchd); elsewhere `tally notify` runs from cron.
- The hosted demo configuration is written but not deployed
  ([docs/deploy.md](docs/deploy.md)).
- The API has no authentication or rate limiting; run it locally or in front of your own
  auth.

## Development

```bash
cd python && uv sync
uv run pytest
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for every check CI runs.

## License

[MIT](LICENSE). Tally is an independent project built on the public Rho API; it is not
affiliated with or endorsed by Rho.
