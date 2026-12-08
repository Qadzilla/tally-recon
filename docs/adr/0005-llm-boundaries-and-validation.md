# ADR 0005: The language model phrases facts; code computes and checks them

Status: accepted

## Context

Tally writes a weekly brief, answers questions about bank data and suggests spend
categories. A language model writes better prose than a template, but it can also
invent a figure, mis-round one, or do arithmetic that is subtly wrong. In a finance tool
one wrong number costs more trust than any amount of nice wording earns.

## Decision

1. **Code computes, the model phrases.** Cash, burn, runway, week-over-week changes,
   counts and every comparison the summary may mention are computed in
   `tally.insights.metrics` and `tally.ai.brief` with integer arithmetic. The model
   receives them as JSON and is told not to calculate. The tables, totals and method
   notes in the brief are rendered by code; only the short summary is model-written.

2. **Every figure is checked.** `tally.ai.validators` extracts amounts, percentages,
   plain numbers, dates, months and IDs from the model's text and checks each one
   against an index built from the facts by key name (`*_cents` money, `*_bps`
   percentages, `*_tenths` one-decimal numbers, list lengths as counts, ISO dates).
   Rounding is allowed only to the precision the text shows: `$520.2k` must round from
   a fact, `$520,000` must equal one exactly, and a k/M/B figure must keep two
   significant digits so `$1M` cannot stand for $520k. Amounts are compared by
   magnitude, because prose says "spent $5,000" for -$5,000. A figure is extracted even
   when letters touch it (`USD5,000`, `up400%`); only one- or two-digit list numbering
   at the start of a line is ignored.

   For Q&A the facts are the tool results. Tool arguments the model controls are
   checked against fixed lists or the data before they are echoed into a result
   (dates must parse, `transaction_type` must be a type present in the data, `status`
   and `direction` come from fixed lists, vendors are replaced by the matching vendor
   names), so a model cannot plant a figure in its own tool call and then cite it.

3. **One retry, then the template.** On failure the exact errors go back to the model
   for one more attempt (`tally.ai.phrase`). If the second answer also fails, or the
   provider errors, refuses or truncates, the deterministic template is used. The
   reason is logged and stored in the output (`summary_meta.fallback_reason`) and shown
   in the brief's method notes, so a reader can tell which text they got. The reason
   gives the number of unsupported items, not the items: rejected figures are never
   shown to a reader. The validator's messages stay in `summary_meta.attempts`.

4. **The template obeys the same rule.** The template's text is run through the same
   validator, and a test checks it on several synthetic datasets (with alerts, a
   reconciliation and new vendors) and two as-of dates. This caught a real gap during
   development: the template printed a count of high-severity alerts that was not in
   the facts, so the count was added to the facts.

5. **Prompts are files with versions.** `tally/ai/prompts/<id>.md` carries `id` and
   `version` front matter; outputs record `id@version`, and the category cache is keyed
   by it.

6. **Categories: rules before the model.** Transaction type decides first (money in,
   transfers between own accounts, refunds, fees), then keyword rules (workspace rules
   before bundled defaults), then a cache, then one batched model request. The reply
   must be a JSON object over the vendors asked about with categories from a fixed list;
   invalid entries are reported back once and otherwise left `Uncategorized`. Every
   category carries its source: `type`, `rule`, `cache`, `llm` or `none`.

## Consequences

- The model cannot introduce a number a reader would take as data. It can still write
  a misleading sentence built from true numbers (for example, contrasting two
  unrelated figures); the prompt forbids comparisons not in `comparisons`, but the
  validator checks figures, not meaning.
- Some correct phrasings fail: a model that writes "about half" or computes a correct
  percentage that is not in the facts is rejected. This is intended; the fix is to add
  the figure to the facts in code.
- Numbers written as words ("three months", "five million dollars") are not checked.
  The prompt asks for digits. A one- or two-digit number at the start of a line followed
  by `.` or `)` is read as list numbering and not checked.
- The bundled keyword rules are a hand-written list of common startup vendors. They
  were checked against the sandbox's vendor list for coverage (18 of 2,140 sandbox
  transactions are left for the model); no rule was added for the vendors left over.
