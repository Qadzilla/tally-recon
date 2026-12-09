# ADR 0012: Pinned questions and the daily routine

Status: accepted

## Context

Tally is checked once a day. The same few questions come up every time (how much is
left, what did groceries cost this month, what was the biggest charge), and opening a
terminal or remembering to start two servers is friction a daily habit does not survive.

## Decision

- **Pinned questions** are Ask questions saved in `settings.yaml` (`pinned`, at most 8)
  and answered again on every visit: on Today (`GET /v1/pinned`), by `tally pin list`
  and in the morning summary. They are always answered by the offline answerer, never
  by a model, so the answers cost nothing, are the same on every reload and are
  computed in code like every other figure on Today. Relative periods ("this month")
  are read against the latest day in the data.
- A question can be pinned only if the offline answerer answers it at the time
  (`POST /v1/settings/pinned`, `tally pin add`). One that stops being answerable later
  is shown with its refusal and reason rather than hidden. Pinning is a settings change:
  audited, and refused on a read-only server.
- **The morning summary** (`tally notify`) is cash, what is new since the last summary,
  new alerts, budgets over or at risk, and the pinned answers. It uses Today's
  watermark, stored per workspace in `.tally/cache/notify.json`, and shows a desktop
  notification (`osascript` on macOS, `notify-send` on Linux); the text is passed to the
  notifier as arguments, never spliced into a script.
- **The routine** (`tally routine install`, macOS) writes two launchd agents to
  `~/Library/LaunchAgents`: one keeps `tally serve` running, one runs `tally notify` at
  a chosen time. They run `python -m tally` with the interpreter Tally is installed in
  and carry no environment variables, so no token or key is ever written to a plist.
  `--dry-run` prints them; `tally routine remove` unloads and deletes them.
- **One process for the dashboard.** `pnpm build:local` builds the dashboard as static
  files (every page is a client component) with the API on the page's own origin, and
  `tally serve --dashboard web/out` serves them next to `/v1`. The Vercel build is
  unchanged.

## Consequences

- A question only the model can answer cannot be pinned. That is deliberate: a pinned
  answer is read at a glance every morning and has to be right without a retry loop.
- The routine is macOS only; elsewhere `tally notify` can be run from cron.
- Nothing here writes to the bank. The new writes are `settings.yaml` (audited) and the
  notification watermark in the workspace cache.
