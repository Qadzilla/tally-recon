# Contributing

## Setup

Python 3.12+, [uv](https://docs.astral.sh/uv/) 0.13+, Node 22 and pnpm 10 for the dashboard.

```bash
cd python && uv sync
uv run pre-commit install
```

## Checks

Run these from `python/` before opening a pull request. CI runs the same commands.

```bash
uv run ruff check src tests
uv run ruff format --check src tests
uv run mypy src tests
uv run python -m tally.devtools.money_guard src/tally
uv run pytest --cov=tally --cov-report=xml
uv run python ../scripts/check_coverage.py coverage.xml
```

Dashboard checks are listed in `web/README.md`.

## Rules

- Money is integer minor units plus a currency code. Never use `float` for an amount.
  The money guard enforces this; a line may opt out only with
  `# money-guard: ok - <reason>` when the value is not money.
- Tally is read-only against Rho. Do not add write routes to `tally/rho/routes.py`.
- No test may use the network. The only exception is the opt-in `-m sandbox` smoke test.
- Do not weaken, skip or mark as expected-failure a test to make it pass. If a test is
  wrong, fix it and explain why in the commit message.
- Do not lower coverage floors in `scripts/check_coverage.py`, loosen mypy, or add blanket
  `# type: ignore` / `# noqa`. A narrow suppression needs a comment saying why.
- Do not special-case fixture data, seeds or benchmark ground truth in production code.
- Numbers in the README and docs must come from a command listed in `docs/VERIFICATION.md`.
- Never commit tokens, `.env` files or unscrubbed recordings. `scripts/scan_secrets.py`
  runs in pre-commit.

## Golden files

Golden outputs live in `python/tests/golden/`. To regenerate after an intended change:

```bash
cd python && TALLY_REGENERATE_GOLDEN=1 uv run pytest tests/golden
git diff tests/golden   # review every change before committing
```

## Commits

Conventional commits (`feat:`, `fix:`, `test:`, `docs:`, `chore:`, `refactor:`).
