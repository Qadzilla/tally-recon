# ADR 0002: Matching tiers, scoring and tie-breaks

Status: accepted

## Context

Reconciliation pairs Rho transactions with rows from user files (general ledger, bills,
receipts, or any mapped CSV). Users must be able to predict and audit the result: the
same inputs must always give the same pairs, and every pair needs a reason a person can
check. Real files disagree with the bank in predictable ways: dates a few days apart,
vendor names spelled differently, fees that make amounts differ, one payment recorded as
several entries, several card charges booked as one.

## Decision

Each source is matched separately against the bank transactions it is expected to
contain (its coverage: a bills file covers ACH, wire and check payments; a receipts file
covers card transactions; a ledger covers everything). Only settled transactions in the
period are reconciled; pending and failed ones are counted and reported apart.

Passes, in order (`python/src/tally/reconcile/engine.py`):

1. Re-apply links a reviewer accepted earlier.
2. One-to-one pairs with equal amounts: tiers exact, strong and fuzzy.
3. Split payments: one bank transaction equal to the sum of 2-4 records.
4. Batched entries: 2-4 bank transactions equal to one record.
5. Records that repeat an already matched record are set aside as possible duplicates.
6. One-to-one pairs whose amounts differ within tolerance (fuzzy).
7. Everything left is unmatched with a reason: no candidate, near miss (naming the
   closest item and, if it was taken, the match that took it), possible duplicate, or
   outside the period.

Equal-amount pairs run before group search so a split piece never takes a same-amount
transaction from its real partner. Group search runs before the tolerance pass so the
large piece of a split is never paired with the whole payment as a "close" amount.

Tiers and confidence (integer basis points, `scoring.py`):

| Tier | Rule | Confidence |
|---|---|---|
| exact | equal amount, same date, reference found or vendor similarity >= 90 | 10000 |
| strong | equal amount, <= 3 days, reference or similarity >= 85 | 9700 - 200/day - 10/point below 100 |
| fuzzy | equal amount, <= 7 days, similarity >= 60 | 8500 - 150/day - 20/point below 100 |
| fuzzy | equal amount, <= 3 days, weak vendor evidence | 6000 - 300/day |
| fuzzy | amount within max(5%, $50), <= 7 days, reference or similarity >= 85 | 8000 - 150/day - half the gap in bps (max 1500) - 10/point |
| group | exact sum of 2-4 items, <= 7 days, similarity >= 60 for every pair | 8000 - 100/day - 10/point |

Dates compare the record date with the nearer of the bank's initiated and posted dates
(both in the business time zone). Vendor similarity is 0-100 from normalized names
(processor prefixes, store numbers, phone numbers, trailing state codes and legal
suffixes removed), taking the best of a weighted fuzzy ratio, a ratio with spaces
removed, and a truncation check. All thresholds live in `MatchConfig`.

Assignment is greedy over all candidate pairs sorted by:

1. confidence, highest first
2. tier (exact, strong, fuzzy)
3. days apart, fewest first
4. absolute amount difference, smallest first
5. bank transaction id
6. record id

Groups choose the fewest parts, then the highest weakest-pair similarity, then the
smallest largest date gap, then ids. Inputs are sorted by id before matching, so output
does not depend on input order; a property test shuffles inputs and compares report
digests.

Match ids are a hash of source, bank ids and record ids, so a reviewer's decision about a
pairing survives re-runs. A rejected pairing is never proposed again. Both apply only
while the items keep the amounts, dates and names the reviewer saw (ADR 0004).

## Consequences

- Greedy assignment is not globally optimal. With equal-amount candidates, the
  confidence order makes the difference small in practice, and the result is easy to
  explain ("this pair had higher confidence"). The benchmark measures the cost.
- Group search is exact-sum only and bounded (2-4 parts from the 12 nearest
  candidates). A split with a fee taken out, or one of five parts, is not found; it
  appears as unmatched items with near-miss reasons.
- Date shifts beyond 7 days are not matched by default. The window is configurable;
  widening it raises false matches for recurring same-amount charges.
- Thresholds were chosen from the rules above and checked on tuning seeds only
  (`docs/benchmark.md`); held-out seeds are reported separately.
