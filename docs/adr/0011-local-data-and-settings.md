# ADR 0011: Bank statement imports and workspace settings

Status: accepted

## Context

Tally was built for a Rho account and a set of books. Someone whose account is at another
bank, or who wants to see personal spending, has neither: what they can get is the CSV
export their bank's online banking offers. That data is as private as it gets, and the
repository is public. Their spending also does not fit the business categories
(Software, Payroll), and bank descriptions such as `CHECKCARD 1001 TRADER JOE S #552
BROOKLYN NY` are hard to read.

## Decision

- `tally import` and `POST /v1/import` read statement exports into the workspace
  snapshot. Bank of America checking, savings and credit card layouts are recognized by
  their headers; any CSV with date, description and amount (or debit and credit) columns
  also works. Transaction IDs are a hash of the reference number when the bank gives
  one, otherwise of account, date, description, amount and occurrence, so importing a
  file again adds nothing and overlapping exports can be imported in any order.
- A workspace holds one source. The importer refuses a snapshot from Rho or the demo,
  and an older statement never overwrites a newer balance.
- Bank data stays local. Import refuses a workspace inside a git work tree that does not
  ignore `.tally/`. The secret scan (pre-commit and CI) fails on any tracked file in a
  `.tally/` folder, any snapshot other than the bundled sandbox one, and any CSV with a
  Bank of America export header. Tests use statements written inline, never `.csv`
  fixtures. The audit log records an import's hash, counts and dates, never its rows.
- A workspace has settings (`settings.yaml`): a profile that picks the built-in
  categories and vendor rules (business or personal), categories of your own, and vendor
  names. Categorization rules of your own (`category_rules.yaml`) come before the
  built-in ones. Every reader (insights, brief, Q&A, budgets, the API) gets the
  workspace's categories, not a fixed list.
- Vendor names change what readers see. Categories are worked out from the snapshot as
  the bank sent it, so renaming a vendor never changes its category, and reconciliation
  and audit replay never see the names.
- A category used by a rule or a budget cannot be removed, and the profile cannot be
  switched away from it, until the rule or budget is changed.
- Settings and imports change only the local workspace, are audited, hold the server's
  write lock, and are refused when the server is read-only (the hosted demo).

## Consequences

- The importer is tested on synthetic files in the documented layouts. A bank changing
  its export format needs a code change; the error names the columns it looked for.
- Reconciliation needs books; a workspace of bank exports alone has no report, and the
  dashboard hides the reconciliation pages for it.
- Vendor names come from cleaning descriptions with rules (prefixes, store numbers,
  card-network references, dates, cities). They will sometimes be wrong; renaming is the
  remedy, and it is keyed by the bank's name so it survives re-imports.
