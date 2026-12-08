# ADR 0006: Offline mode is a first-class provider

Status: accepted

## Context

Tally must work without an API key: in CI, in tests, for the hosted demo (which must
not hold secrets) and for users who do not want bank data sent to a model provider.

## Decision

- `LLMProvider` is a small protocol (`complete(LLMRequest) -> LLMResponse`). Two
  implementations ship: `ClaudeProvider` (Anthropic SDK) and `OfflineProvider`.
- `OfflineProvider` returns the deterministic template registered for the task. It never
  opens a socket. Its output goes through the same validator as model output.
- Selection: `TALLY_AI=offline|claude|auto` (default `auto`). `auto` uses Claude only
  when an Anthropic credential is in the environment. The hosted demo sets
  `TALLY_AI=offline`.
- `ClaudeProvider` reads the model from `TALLY_MODEL` (default `claude-opus-5-5`) and an
  optional `TALLY_EFFORT`. On models that support it, it opts into the API's server-side
  refusal fallback. API errors, refusals and truncated answers become `ProviderError`,
  which every caller turns into the offline result with the reason recorded.
- Tests never call the API. The Claude provider is tested through the real SDK with the
  HTTP transport replaced (`httpx2.MockTransport`), which checks the request body,
  headers, error mapping and key redaction.

## Consequences

- Every feature has a complete offline path; model output only improves wording (and,
  for Q&A, the range of questions understood).
- Offline categorization leaves vendors that no rule matches as `Uncategorized`.
- The brief and answers say which path produced them, so offline output is never
  mistaken for model output or the reverse.
