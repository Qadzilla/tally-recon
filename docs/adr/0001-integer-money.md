# ADR 0001: Money is an integer number of minor units

Status: accepted

## Context

Reconciliation compares amounts for equality and sums them into totals that must balance
to the cent. Binary floating point cannot represent most decimal amounts exactly
(`0.1 + 0.2 != 0.3`), so float sums drift and equality checks fail in ways that look
like real discrepancies. The Rho API already sends amounts as integers in minor units
(`{amount: integer, currency: string}`; see `docs/rho-api-notes.md`). The user's files
send decimal text in many styles: `1,234.56`, `(1,234.56)`, `-$1,234.56`, `1234.5`.

## Decision

- Every amount is an `int` of minor units plus an ISO 4217 code
  (`python/src/tally/models/money.py`). Pydantic models use `StrictInt`, so a float is
  rejected at construction, not silently truncated.
- The exponent comes from a fixed ISO 4217 table. An unknown currency is an error, not
  a guess, because a wrong exponent scales every amount by 10 or 100.
- Text is parsed with `Decimal`, then checked to be exact in the currency: `1.005` USD is
  an error, not `1.00` or `1.01`. Thousands separators must group thousands (`1,5` is an
  error, not 15). At most one sign marker is allowed (`--5` and `(-5)` are errors).
- Arithmetic across currencies raises `CurrencyMismatchError`. Tally does no FX.
- Ratios that are not money (confidence, percentages) are integer basis points.
- A static check, `python -m tally.devtools.money_guard`, fails the build on `float(...)`,
  on float literals or annotations near money-like names, and on true division of a
  money-like operand. A line can opt out only with `# money-guard: ok - <reason>`.
- Display formatting uses integer arithmetic in Python and in the dashboard
  (`web/src/lib/format.ts` throws on a non-integer).
- JSON outputs (reports, CLI `--json`, API, MCP) carry amounts as integers in minor
  units next to a currency code, never as floats or decimal strings. MCP and brief
  fields name the unit with a `_cents` suffix.

## Consequences

- Totals balance exactly; the report checks the balancing identity from independently
  summed parts and raises if it fails.
- Averages and runway divide integers with explicit rounding (toward zero for averages,
  so a negative average is never overstated).
- Multi-currency books reconcile per currency only. Converted card spend shows only the
  posted USD amount, because the API does not return the original amount.
- A property test checks that formatting then parsing returns the same amount, for
  currencies with 0, 2 and 3 decimal places (JPY, USD, EUR, KWD).
