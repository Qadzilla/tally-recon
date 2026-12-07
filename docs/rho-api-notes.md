# Rho API notes

Notes from reading the public Rho API documentation and OpenAPI specification, and from
calling every read endpoint on the sandbox on 2026-12-07. Tally is built against what is
written here. Where the sandbox and the spec disagree, both are recorded.

Sources:

- Guides: `https://docs.rho.co/docs/v1/getting-started`, `/auth`, `/pagination`,
  `/rate-limits`, `/versioning`, and the resource guides for accounts, transactions,
  statements, expenses and accounts payable.
- Spec: `https://docs.rho.co/_bundle/api/v1/openapi.yaml` (OpenAPI 3.0.3, `info.version`
  1.0.0, 8,249 lines). A copy is checked in at `fixtures/rho/openapi.yaml` so the model
  drift test runs offline.

## Base URLs and authentication

| Environment | Base URL |
| --- | --- |
| Production | `https://rhoapi.rho.co/api/v1` |
| Sandbox | `https://rhoapi-sandbox.rho.co/api/v1` |

- Every request sends `Authorization: Bearer <token>`. No other auth scheme is supported.
- Production tokens use the `rhobat_` prefix, are created by account owners and admins
  behind 2FA, expire within one year at most, and expire after 45 days without use.
- Scopes follow `resource:action`. A token without the required scope gets `403`.
  Tally needs only read scopes: `accounts:read`, `transactions:read`, and optionally
  `businesses:read`, `statements:read`, `accounts_payable:read`, `expenses:read`.
- The sandbox accepts any non-empty bearer token. A missing or empty token returns `401`.

## Endpoints

The spec defines 55 operations. 42 are `GET`; 13 are writes (9 `POST`, 2 `PATCH`, 1 `PUT`,
1 `DELETE`) for cards, transfers, AP payments and counterparties, transaction notes and
transaction fields. Tally's client allows only the `GET` routes it needs (see
`python/src/tally/rho/routes.py`) and refuses anything else before any network I/O.

Read endpoints used by Tally:

| Route | Used for |
| --- | --- |
| `GET /business` | Company name for the brief |
| `GET /accounts`, `GET /accounts/{account_id}` | Balances, cash position |
| `GET /transactions`, `GET /transactions/{id}` | The bank side of reconciliation |
| `GET /statements` | Recorded as fixtures; closing balances (not yet used, see limitations) |
| `GET /ap/bills`, `GET /ap/counterparties` | Recorded as fixtures |
| `GET /expenses` | Recorded as fixtures |

All other `GET` list endpoints were called once and recorded under `fixtures/rho/` so their
shapes are on file.

## Money

- `Money = {amount: integer, currency: string}`. `amount` is in minor units (cents for
  USD); `currency` is ISO 4217.
- Transaction amounts are signed from the point of view of `account_id`: negative is an
  outflow, positive an inflow. The sign does not say whether money has moved; read it with
  `status`.
- The guide states every Rho account is USD today and that international activity is
  converted before posting. v1 does not return FX amounts or rates. The sandbox returned
  only `USD` across all 2,140 transactions.
- Card transactions carry the authorization amount while pending and the cleared amount
  once settled. Tally re-reads amounts on each fetch and never persists a pending amount
  as final.
- Line-item splits (`lines`) divide one transaction; they are not extra money. `lines:
  null` means "no split or unknown", not "unsplit".
- One field in the spec is a non-money float: `CreditProgram.cashback_rate` (sandbox
  values `1.15`, `2`). Tally does not read it.

## Transactions

- Statuses: `pending`, `settled`, `failed`, `awaiting_approval`. `posted_at` is null while
  pending; v1 does not guarantee it is empty for failed transactions.
- 37 transaction types (see `TransactionType` in the spec). Internal transfers and card
  repayments produce two entries that share `money_movement_id` with opposite signs.
- Filters: `account_id`, `account_type`, `transaction_type`, `status`, `user_id`,
  `card_id` (all repeatable), `search`, `initiated_after` (inclusive),
  `initiated_before` (exclusive), `posted_after`, `posted_before`, `min_amount`,
  `max_amount`, `sort_by` (`initiated_at` default, `posted_at`, `amount`), `order`
  (`desc` default).
- `page_size` 1 to 100, default 20.

### Sandbox profile (2026-12-07)

| Property | Value |
| --- | --- |
| Transactions | 2,140 over 22 pages at `page_size=100`; all IDs unique |
| Date range | 2023-05-31 to 2026-11-30; 2,117 of them from 2025-12 onward |
| Status | 2,120 settled, 12 failed, 7 pending, 1 awaiting_approval |
| Account types | 1,802 credit, 324 checking, 7 savings, 7 rewards |
| Types | 1,780 `card_debit`, 179 `ach_credit`, 94 `ach_debit`, 28 `credit_repayment`, others below 10 |
| Counterparties | 107 distinct `counterparty_name` values |
| Optional fields present | `note` 326, `memo` 62, `attachments` 14, `lines` 5, `tracking_number` 0 |
| Posting lag | 1,856 posted the same UTC day, 271 the next day, 3 later |
| Two-entry movements | 19 `money_movement_id` values with two entries |

These counts come from the recorded fixtures and are re-derived by
`python/tests/rho/test_fixture_profile.py`.

## Pagination

- Opaque cursor: response has `page.next_page_token`; `null` on the last page. Pass it back
  as `page_token`.
- A cursor is bound to the endpoint, filters and sort order. Changing any filter while
  paging returns `400` (confirmed on sandbox: `{"type":"1317","title":"page_token must be a
  valid cursor","status":400}`).
- Cursors are for live iteration only; their format and lifetime are not part of the
  contract. Tally never stores them.
- Out-of-range `page_size` returns `400` (`"page_size must be between 1 and 100"`).

## Errors

- Errors use RFC 9457 problem details (`application/problem+json`) with `type`, `title`,
  `status`, optional `detail`.
- Observed on sandbox: `type` is often a numeric string (`"2"`, `"1303"`, `"1317"`), not a
  URI. Tally treats `type` as an opaque string.

| Case | Status | Body observed |
| --- | --- | --- |
| No or empty token | 401 | `{"type":"2","title":"Unauthenticated","status":401}` |
| Unknown account id | 404 | `{"type":"1303","title":"account not found","status":404}` |
| Malformed id | 400 | `{"type":"about:blank","title":"Bad Request","status":400,"detail":"invalid parameter: id"}` |
| Bad `page_size` or cursor | 400 | type `1317` |
| Unknown route | 404 | `text/plain` body `404 page not found` (not problem+json) |

The client handles a non-JSON error body.

## Rate limits

- About 60 requests per minute per token and about 600 per minute per source IP,
  enforced approximately across a distributed edge.
- The guide asks clients to pace below one request per second rather than burst.
- `429` responses carry `Retry-After` in seconds. A positive value must be honored. `0`
  means no fixed cooldown: use exponential backoff with jitter.
- No rate-limit headers were returned on successful sandbox responses (only
  `x-request-id`).

Tally's client paces requests with a token bucket (default 50 per minute), honors
`Retry-After`, and uses capped exponential backoff with jitter for `429`, `500`, `503`
and transport errors.

## Versioning

- v1 under `/api/v1`. Untagged resources are GA and additive-only; Beta resources may
  change with notice. Transactions, accounts and statements are GA; business, expenses,
  AP and several others are Beta.
- Because additive changes are allowed, Tally's response models ignore unknown fields
  instead of rejecting them, and the drift test checks that every field the spec defines
  is modelled with a compatible type.

## Spec versus sandbox differences

| Observation | Impact on Tally |
| --- | --- |
| Transactions include `bank_description` (2,069 of 2,140), which the spec does not define. | Modelled as an optional extra field and used as a reference/vendor hint. If it disappears, matching still works on `counterparty_name`. |
| Problem `type` values are numeric strings. | Treated as opaque. |
| Unknown routes return `text/plain`. | Error parser falls back to raw text. |
| Statement `pdf_url` values are signed URLs with `X-Goog-Signature` query parameters. | The fixture recorder replaces signed query strings with `REDACTED` before writing. |

## Write endpoints Tally never calls

`POST /cards`, `POST /cards/{id}/terminate|lock|unlock|reissue`,
`PATCH /cards/{id}/spending-controls`, `PATCH /transactions/{id}/note`,
`PUT|DELETE /transactions/{id}/fields/{field_id}`, `POST /transfers`,
`POST /ap/payments`, `POST /ap/counterparties`,
`POST /ap/counterparties/{id}/invitations`. None of these were called during
reconnaissance, including on the sandbox.
