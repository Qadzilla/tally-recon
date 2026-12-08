# ADR 0004: Append-only audit log with a hash chain

Status: accepted

## Context

A reconciliation result is only useful if someone can later show what it was based on
and that nobody changed it. Users need to answer: which inputs produced this report,
which decisions were applied, and has anything been edited since?

## Decision

`.tally/audit.jsonl` holds one JSON object per line:
`{"seq", "ts", "event", "data", "prev", "hash"}`. `hash` is SHA-256 over the canonical
JSON (sorted keys, no whitespace) of the other five fields; `prev` is the previous
line's hash (64 zeros for the first). The file is opened only in append mode and each
write is flushed and fsynced.

Events:

- `run_started`: SHA-256 of the configuration, snapshot, trust rules and each source
  file (plus its mapping file), the period, and the effective decisions.
- `run_completed`: the run's sequence number, the report digest and per-source counts.
- `decision_recorded`: the full decision (match id, ids, verdict, note, time).

The log stores ids, fingerprints and counts. It never stores tokens or bank data.

`tally audit verify` (`Workspace.verify`):

1. recomputes every hash and link and reports the first broken line;
2. folds `decision_recorded` events and compares them with `decisions.json`;
3. checks the current input files have the fingerprints recorded by the last
   `run_started`, re-runs that reconciliation with the recorded decisions and period,
   and compares the digest with `run_completed`;
4. checks `reports/latest.json` against the recorded digest.

The report digest is SHA-256 over the canonical JSON of the report with the digest
field empty. Reports contain no timestamps, so the same inputs always give the same
digest.

## Consequences

- Tampering with any single line is detected; tampering that rewrites the whole chain
  consistently is not (there is no external anchor). Publishing the latest hash
  elsewhere would close that gap; it is out of scope for 0.1.
- If inputs change after a run, verify reports that replay is not possible and asks for
  a new run rather than guessing.
- Concurrent writers are not coordinated; Tally is a single-user local tool.
