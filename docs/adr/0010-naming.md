# ADR 0010: Names

Status: accepted

## Context

The project needs a product name, a distribution name, an import package name and a
command name that do not collide with existing packages and that do not use another
company's trademarks.

## Decision

- Product: **Tally**. Short, describes the job (making the books and the bank agree).
- Distribution and repository: **`tally-recon`**. `tally` is taken on PyPI;
  `tally-recon` was free on PyPI and GitHub when checked (Phase 0).
- Import package: **`tally`**, console script **`tally`**. The import name is not
  globally unique on PyPI, which is acceptable for an application; it is documented here
  in case it ever needs to change.
- The bank data source is described as "built on the public Rho API". The project does
  not use Rho's name in its own name and does not use Rho's logo, colors or other brand
  assets anywhere.

## Consequences

- Installing `tally-recon` (from a clone; it is not published to PyPI) gives a package
  imported as `tally`. The package README says so.
- Installing alongside the unrelated PyPI `tally` package would conflict on the import
  name.
