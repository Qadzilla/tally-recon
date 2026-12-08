# ADR 0009: Read-only against the bank, and how secrets are handled

Status: accepted

## Context

Tally reads a company's bank data. A tool like this should never be able to move money
or change anything at the bank, even by mistake or through a prompt-injected model, and
it must not leak the API token that grants access.

## Decision

Read-only:

- The Rho client allows only `GET` on an explicit list of path templates
  (`python/src/tally/rho/routes.py`). Any other method, or any `GET` not on the list, raises
  `ForbiddenRouteError` before a request is built. The final request is checked again
  (method, host and path) just before it is sent.
- Path parameters must look like identifiers (no slashes, dots or encoding), so a
  template cannot be stretched to reach another route.
- Tests try every write operation in the recorded API spec and every `GET` not on the
  list, and check all are refused without I/O.
- Nothing above the client has a way to write to the bank. The model only sees read-only
  tools over local data; it never sees the client.
- The MCP server and the hosted API are read-only over the workspace too. The only write
  in the HTTP API is a change to the local workspace (a review decision, or a budget
  limit in `.tally/budgets.yaml`), both audited and both disabled with
  `TALLY_READ_ONLY=1`.

Secrets:

- The Rho token comes from `RHO_API_TOKEN` only. There is no flag, config key or file for
  it. It is held in a `Token` wrapper whose `repr` and `str` are redacted.
- Client error messages and CLI error output pass through `redact()`, which removes the
  known token and anything token-shaped. Tally's own loggers (`tally.rho`, `tally.ai`)
  carry a redacting filter, and a client registers its token with it (in memory only),
  so a token is removed from log lines even in a shape no pattern knows. Loggers of
  other libraries are not filtered. Tests check exception messages, reprs, logs and CLI
  output for the token.
- The fixture recorder scrubs authorization headers and signed URL query strings, and
  refuses to save a cassette that still contains anything token-like.
  `scripts/scan_secrets.py` runs in pre-commit and CI over every tracked file.
- The Anthropic key is passed to the Anthropic SDK from the environment, registered with
  the same log filter, and never logged or stored by Tally.
- The dashboard holds no secrets. Its only configuration, `NEXT_PUBLIC_TALLY_API`, is a
  public URL.

## Consequences

- Features that would need writes (creating bills, categorizing in the bank) are out of
  scope by design.
- Adding a new endpoint is a deliberate change to the allow-list and its tests.
- The sandbox accepts any non-empty token; Tally sends a placeholder for it, so the demo
  and tests never need a real token.
