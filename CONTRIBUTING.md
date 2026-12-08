# Contributing

## Setup

Python 3.12+, [uv](https://docs.astral.sh/uv/) 0.13+, Node 22.12+ and pnpm 10 for the
dashboard.

```bash
cd python && uv sync
uv run pre-commit install
```

```bash
cd web && pnpm install
```

## Checks

CI runs all of these (`.github/workflows/ci.yml`). Python, from `python/`:

```bash
uv run ruff check src tests ../scripts
uv run ruff format --check src tests ../scripts
uv run mypy src tests ../scripts
uv run python -m tally.devtools.money_guard src/tally
uv run pytest --cov=tally --cov-report=xml
uv run python ../scripts/check_coverage.py coverage.xml
```

Generated files, from the repository root:

```bash
uv --project python run python scripts/qa_oracle.py --check     # Q&A expected answers
uv --project python run python scripts/export_openapi.py --check  # web/openapi.json
```

Dashboard, from `web/`:

```bash
pnpm check:api    # src/lib/api-types.ts matches openapi.json (pnpm gen:api to regenerate)
pnpm typecheck
pnpm lint
pnpm test         # Vitest
pnpm build
pnpm e2e          # Playwright: starts the API on a demo workspace and a production build
```

`docs/VERIFICATION.md` lists every command and which README claim each one checks.

## Rules

- Money is integer minor units plus a currency code. Never use `float` for an amount.
  The money guard enforces this; a line may opt out only with
  `# money-guard: ok - <reason>` when the value is not money.
- Tally is read-only against Rho. Do not add write routes to `tally/rho/routes.py`.
- No test may use the network (`tests/conftest.py` blocks sockets). The only exception
  is the opt-in `-m sandbox` smoke test.
- Do not weaken, skip or mark as expected-failure a test to make it pass. If a test is
  wrong, fix it, explain why in the commit message, and add a test for the corrected
  behavior.
- Do not lower coverage floors in `scripts/check_coverage.py`, loosen mypy, or add blanket
  `# type: ignore` / `# noqa`. A narrow suppression needs a comment saying why.
- Do not special-case fixture data, seeds or benchmark ground truth in production code.
  Matcher changes are evaluated on tuning seeds only; held-out seeds are for reporting.
- Numbers in the README and docs must come from a command listed in
  `docs/VERIFICATION.md`. `docs/benchmark.md` and `docs/qa-eval.md` are written only by
  `tally bench --write` and `tally eval qa --write`.
- Never commit tokens, `.env` files or unscrubbed recordings. `scripts/scan_secrets.py`
  runs in pre-commit and CI.

## Golden files

Golden reconciliation reports live in `fixtures/golden/`. To regenerate them after an
intended change:

```bash
cd python && TALLY_UPDATE_GOLDEN=1 uv run pytest tests/reconcile/test_golden.py
git diff ../fixtures/golden   # review every change before committing
```

## Fixtures

Recorded sandbox responses live in `fixtures/rho/cassettes/`. `scripts/record_fixtures.py`
re-records them from the live sandbox (scrubbed; the recorder refuses anything
token-like). After re-recording, rebuild the bundled snapshot with
`uv --project python run python scripts/build_snapshot.py`.

## Commits

Conventional commits (`feat:`, `fix:`, `test:`, `docs:`, `build:`, `ci:`, `chore:`,
`refactor:`).
