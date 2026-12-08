# ADR 0003: Trust rules and the review queue

Status: accepted

## Context

When the bank and the books disagree about a matched pair (amounts a few dollars apart,
dates three days apart, a vendor spelled differently), someone has to decide two
things: whether the match can be accepted without a person looking at it, and which
side's value is the one to report. Teams answer these differently per vendor (a cloud
provider that always bills with a few cents of tax rounding) or per category (travel
that settles in another currency).

## Decision

A YAML file (`.tally/trust_rules.yaml`, `python/src/tally/reconcile/trust.py`) holds
rules per field: `amount`, `date` or `vendor`. Each rule says which side to trust
(`bank` or `books`) and the limit within which a match is accepted automatically
(`max_difference_cents` and/or `max_difference_bps`, `max_days`, `min_similarity`). A
rule may be scoped to one vendor or one category, not both.

For a match and a field, the most specific rules apply: vendor scope, then category
scope, then the field's default rule, then a built-in default (amount: exact; date: 3
days; vendor: similarity 85). Two rules for the same field and scope are a validation
error naming both rule positions.

A vendor scope is checked against the names on both sides, so two vendor rules can
apply to one match: the books say "Acme", the bank says "Northwind", and each has a
rule. Then every such rule must allow the difference (the stricter limit decides), and
if they trust different sides the match goes to review with a reason saying so. The
`resolved` values then come from the rule whose vendor sorts first, and the review
reason makes the conflict visible. Rule order in the file cannot change the outcome; a
property test shuffles rule lists, including a pair with two applicable vendor rules,
and compares results. (An earlier version let the first-listed vendor rule win; the
independent review found it.)

Split and batch matches always go to review unless `review_groups: false`.

A match that passes every applicable rule is `auto_accepted`; otherwise it is
`needs_review` with one plain-language reason per failed rule. Every match carries
`resolved` values (amount, date, vendor) taken from the trusted side.

Review decisions (`tally review accept|reject <match id>`) are stored in
`.tally/decisions.json`, keyed by match id (a hash of source, bank ids and record ids),
and written to the audit log. On every run, accepted links are applied before matching
and rejected ids are never proposed again, as long as the items keep the content the
reviewer saw (ADR 0004). The latest decision for an id wins.

## Consequences

- Rules are explicit and reviewable in version control; there is no hidden learning.
- A vendor scope matches on normalized names (the same normalization the matcher uses),
  so "Amazon Web Services, Inc." and "AMAZON WEB SERVICES" share a rule.
- Rejecting a match does not by itself pair the items differently; the next run
  proposes the next-best candidate, which may itself need review.
- Unmatched items are not review items; they are reported with reasons. Accepting a
  pairing the matcher never proposed is not supported in this version.
