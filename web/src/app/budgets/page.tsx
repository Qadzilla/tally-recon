"use client";

import { useState } from "react";

import { Badge, BlockHead, ErrorBox, Loading, PageHead, Stat } from "@/components/status";
import { api, type ApiError, type BudgetsFacts, type CategoryBudget } from "@/lib/api";
import { formatCount, formatMoney, formatPct, monthLabel, parseMoney, toMajorText } from "@/lib/format";
import { toApiError, useApi } from "@/lib/use-api";

const STATUS = {
  over: { tone: "bad", text: "over" },
  at_risk: { tone: "warn", text: "at risk" },
  on_track: { tone: "good", text: "on track" },
} as const;

// A past month, or the latest month once its last day has data: nothing left to project.
function monthOver(f: BudgetsFacts): boolean {
  return f.complete || f.days_elapsed >= f.days_in_month;
}

const FILL = { over: "var(--bad)", at_risk: "var(--warn)", on_track: "var(--accent)" } as const;

function LimitEditor({ initial, currency, busy, onSave, onCancel, onRemove, category }: {
  initial: number; currency: string; busy: boolean; category: string;
  onSave: (cents: number) => void; onCancel: () => void; onRemove?: () => void;
}) {
  const [text, setText] = useState(toMajorText(initial, currency));
  const cents = parseMoney(text, currency);
  return (
    <form className="limit-editor" onSubmit={(e) => { e.preventDefault(); if (cents !== null) onSave(cents); }}>
      <label className="sr-only" htmlFor={`limit-${category}`}>Monthly limit for {category}</label>
      <span className="limit-input">
        <span aria-hidden="true">$</span>
        <input id={`limit-${category}`} inputMode="decimal" autoFocus value={text} aria-invalid={cents === null}
               onFocus={(e) => e.currentTarget.select()}
               onChange={(e) => setText(e.target.value)}
               onKeyDown={(e) => { if (e.key === "Escape") onCancel(); }} />
        <span className="muted">/ mo</span>
      </span>
      <button type="submit" className="primary" disabled={busy || cents === null}>Save</button>
      {onRemove ? <button type="button" className="danger" disabled={busy} onClick={onRemove}>Remove</button> : null}
      <button type="button" disabled={busy} onClick={onCancel}>Cancel</button>
    </form>
  );
}

function BudgetRow({ b, f, editing, busy, readOnly, onEdit, onSave, onRemove, onCancel }: {
  b: CategoryBudget; f: BudgetsFacts; editing: boolean; busy: boolean; readOnly: boolean;
  onEdit: () => void; onSave: (cents: number) => void; onRemove: () => void; onCancel: () => void;
}) {
  const limit = b.limit_cents ?? 0;
  const status = b.status as keyof typeof STATUS;
  const finished = monthOver(f);
  const used = Math.min(1, b.spent_cents / limit);
  const projected = Math.min(1, b.projected_cents / limit);
  const pace = b.expected_cents !== null && b.expected_cents !== undefined && !finished ? b.expected_cents / limit : null;
  const remaining = b.remaining_cents ?? 0;
  return (
    <div className="item budget" data-testid={`budget-${b.category}`}>
      <div className="budget-head">
        <h3>{b.category}</h3>
        <Badge tone={STATUS[status].tone}>{STATUS[status].text}</Badge>
        <span className="spacer" />
        <span className="budget-figure">
          <b>{formatMoney(b.spent_cents, f.currency)}</b> <span className="muted">of {formatMoney(limit, f.currency)}</span>
        </span>
      </div>
      <div className="budget-bar" role="img"
           aria-label={`${formatPct(b.used_bps ?? 0)} used${pace !== null ? `; an even pace would be ${Math.trunc(pace * 100)}% by now` : ""}`}>
        {!finished && projected > used ? <span className="budget-projected" style={{ width: `${projected * 100}%` }} /> : null}
        <span className="budget-fill" style={{ width: `${used * 100}%`, background: FILL[status] }} />
        {pace !== null ? <span className="budget-pace" style={{ left: `${Math.min(1, pace) * 100}%` }} title="An even pace through the month" /> : null}
      </div>
      <div className="budget-meta">
        <span><b>{formatPct(b.used_bps ?? 0)}</b> used</span>
        <span>{remaining >= 0 ? <>{formatMoney(remaining, f.currency)} left</> : <span className="over">{formatMoney(-remaining, f.currency)} over</span>}</span>
        {!finished ? <span>projected {formatMoney(b.projected_cents, f.currency)}</span> : null}
        <span>3-month average {formatMoney(b.average_cents, f.currency)}</span>
        <span className="spacer" />
        {editing || readOnly ? null : <button type="button" className="link" onClick={onEdit}>Edit limit</button>}
      </div>
      {b.top_vendors.length ? (
        <p className="budget-vendors">
          {b.top_vendors.map((v) => `${v.vendor} ${formatMoney(v.amount_cents, f.currency)}`).join(" · ")}
          {b.transaction_count > b.top_vendors.reduce((n, v) => n + v.count, 0)
            ? <span className="muted"> · {formatCount(b.transaction_count)} charges in all</span> : null}
        </p>
      ) : null}
      {editing ? (
        <LimitEditor category={b.category} initial={limit} currency={f.currency} busy={busy}
                     onSave={onSave} onCancel={onCancel} onRemove={onRemove} />
      ) : null}
    </div>
  );
}

function MonthPicker({ f, onPick }: { f: BudgetsFacts; onPick: (month: string | null) => void }) {
  const i = f.months.indexOf(f.month);
  return (
    <div className="month-picker">
      <button type="button" aria-label="Previous month" disabled={i >= f.months.length - 1}
              onClick={() => onPick(f.months[i + 1] ?? null)}>‹</button>
      <select aria-label="Month" value={f.month} onChange={(e) => onPick(e.target.value === f.months[0] ? null : e.target.value)}>
        {f.months.map((m) => <option key={m} value={m}>{monthLabel(m, "long")}</option>)}
      </select>
      <button type="button" aria-label="Next month" disabled={i <= 0}
              onClick={() => onPick(i - 1 === 0 ? null : (f.months[i - 1] ?? null))}>›</button>
    </div>
  );
}

export default function BudgetsPage() {
  const [month, setMonth] = useState<string | null>(null);
  const [result, reload] = useApi(() => api.budgets(month), month ?? "");
  const [health] = useApi(() => api.health());
  const readOnly = health.state === "ready" && health.data.data.read_only;
  const [editing, setEditing] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<ApiError | null>(null);

  async function save(category: string, cents: number | null) {
    setBusy(true);
    setFailure(null);
    try {
      await api.setBudget(category, cents);
      setEditing(null);
      reload();
    } catch (err) {
      setFailure(toApiError(err));
    } finally {
      setBusy(false);
    }
  }

  if (result.state === "loading") return <Loading what="budgets" />;
  if (result.state === "error") return <ErrorBox error={result.error} />;
  const f = result.data.data;
  const usedBps = f.limit_cents ? Math.trunc((f.budgeted_spent_cents * 10000) / f.limit_cents) : 0;
  return (
    <>
      <PageHead eyebrow={<>Data through {f.as_of} · {monthOver(f) ? "a full month" : `day ${f.days_elapsed} of ${f.days_in_month}`}</>}
                title="Budgets">
        <div className="lede-row">
          <p className="lede">Monthly limits by category, and how {monthLabel(f.month, "long")} is tracking against them.</p>
          <MonthPicker f={f} onPick={(m) => { setEditing(null); setMonth(m); }} />
        </div>
      </PageHead>
      {readOnly ? <div className="notice">This is a read-only demo; budgets cannot be changed.</div> : null}
      {failure ? <ErrorBox error={failure} /> : null}
      <div className="kpis kpis-4">
        <Stat label="Budgeted" value={formatMoney(f.limit_cents, f.currency)}
              hint={`${formatCount(f.budgets.length)} categor${f.budgets.length === 1 ? "y" : "ies"} with a limit`} />
        <Stat label="Spent against budgets" value={formatMoney(f.budgeted_spent_cents, f.currency)}
              hint={f.limit_cents ? `${formatPct(usedBps)} of the total limit` : "no limits set"} />
        <Stat label="Over or at risk" value={`${formatCount(f.over_count)} · ${formatCount(f.at_risk_count)}`}
              hint={f.over_count + f.at_risk_count === 0 ? "everything on track" : `${f.over_count} over, ${f.at_risk_count} projected over`} />
        <Stat label="All spending" value={formatMoney(f.total_spent_cents, f.currency)}
              hint={`in ${monthLabel(f.month, "long")}, budgeted or not`} />
      </div>
      <div className="block" data-testid="budgets">
        <BlockHead index="01" title="Your budgets" count={f.budgets.length}
                   aside={monthOver(f) ? null : <span className="pace-key"><span className="budget-pace-key" aria-hidden="true" /> even pace</span>} />
        {f.budgets.length === 0 ? (
          <div className="empty"><strong>No budgets yet.</strong> Set a monthly limit on any category below.</div>
        ) : (
          <div className="list">
            {f.budgets.map((b) => (
              <BudgetRow key={b.category} b={b} f={f} editing={editing === b.category} busy={busy} readOnly={readOnly}
                         onEdit={() => setEditing(b.category)} onCancel={() => setEditing(null)}
                         onSave={(cents) => save(b.category, cents)} onRemove={() => save(b.category, null)} />
            ))}
          </div>
        )}
      </div>
      {f.unbudgeted.length ? (
        <div className="block" data-testid="unbudgeted">
          <BlockHead index="02" title="Not budgeted" count={f.unbudgeted.length} aside="suggestions are the 3-month average, rounded up" />
          <div className="table-wrap">
            <table>
              <thead>
                <tr><th>Category</th><th className="num">{monthLabel(f.month, "long")}</th><th className="num">3-month average</th><th className="num">Limit</th></tr>
              </thead>
              <tbody>
                {f.unbudgeted.map((b) => (
                  <tr key={b.category}>
                    <td>{b.category}{b.top_vendors[0] ? <div className="cell-sub">mostly {b.top_vendors[0].vendor}</div> : null}</td>
                    <td className="num amount">{formatMoney(b.spent_cents, f.currency)}</td>
                    <td className="num">{formatMoney(b.average_cents, f.currency)}</td>
                    <td className="num">
                      {editing === b.category ? (
                        <LimitEditor category={b.category} initial={b.suggested_cents} currency={f.currency} busy={busy}
                                     onSave={(cents) => save(b.category, cents)} onCancel={() => setEditing(null)} />
                      ) : (
                        <button type="button" disabled={readOnly} onClick={() => setEditing(b.category)}>
                          Set {formatMoney(b.suggested_cents, f.currency)}…
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      ) : null}
    </>
  );
}
