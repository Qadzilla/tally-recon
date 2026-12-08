"use client";

import { Fragment, useState } from "react";

import { Badge, BlockHead, ErrorBox, Loading, PageHead, Stat } from "@/components/status";
import { api, type Subscription, type SubscriptionsFacts } from "@/lib/api";
import { dayLabel, formatBps, formatCount, formatMoney, monthLabel, ordinal } from "@/lib/format";
import { useApi } from "@/lib/use-api";

type Kind = "all" | "fixed" | "variable";
type Sort = "monthly" | "next" | "vendor";

const SORTS: Record<Sort, (a: Subscription, b: Subscription) => number> = {
  monthly: (a, b) => b.monthly_cents - a.monthly_cents || a.vendor.localeCompare(b.vendor),
  next: (a, b) => a.next_expected.localeCompare(b.next_expected) || a.vendor.localeCompare(b.vendor),
  vendor: (a, b) => a.vendor.localeCompare(b.vendor),
};

function Trend({ s }: { s: Subscription }) {
  const max = Math.max(...s.history.map((h) => h.amount_cents), 1);
  const w = 6;
  const gap = 2;
  const h = 24;
  const first = s.history[0];
  const last = s.history.at(-1);
  const summary = first && last
    ? `${s.history.length} months, ${formatMoney(first.amount_cents, s.currency)} in ${monthLabel(first.month)} to ${formatMoney(last.amount_cents, s.currency)} in ${monthLabel(last.month)}`
    : "no history";
  return (
    <svg className="spark" width={s.history.length * (w + gap) - gap} height={h} role="img" aria-label={summary}>
      {s.history.map((c, i) => {
        const bh = Math.max(2, Math.round((c.amount_cents / max) * h));
        return <rect key={c.month} x={i * (w + gap)} y={h - bh} width={w} height={bh} rx={1.5}
                     className={i === s.history.length - 1 ? "spark-last" : "spark-bar"} />;
      })}
    </svg>
  );
}

function Change({ bps }: { bps: number | null | undefined }) {
  if (bps === null || bps === undefined) return <span className="muted">—</span>;
  if (bps === 0) return <span className="muted">no change</span>;
  return <span className={bps > 0 ? "change up" : "change down"}>{bps > 0 ? "+" : ""}{formatBps(bps)}</span>;
}

function Detail({ s }: { s: Subscription }) {
  return (
    <div className="sub-detail">
      <div>
        <div className="eyebrow">Monthly charges</div>
        <table className="bridge">
          <tbody>
            {[...s.history].reverse().map((c) => (
              <tr key={c.month}>
                <td className="op">{c.month}</td>
                <td>{c.date}{c.transaction_ids.length > 1 ? <span className="muted"> · {c.transaction_ids.length} charges</span> : null}
                  <div className="cell-sub">{c.transaction_ids.join(", ")}</div></td>
                <td className="num">{formatMoney(c.amount_cents, s.currency)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="sub-side">
        <div>
          <div className="eyebrow">Price changes</div>
          {s.price_changes.length === 0 ? <p className="muted">The amount has not changed.</p> : (
            <ul className="plain">
              {s.price_changes.slice(0, 6).map((c) => (
                <li key={c.month}>
                  <span className="mono">{c.month}</span> {formatMoney(c.previous_cents, s.currency)} → {formatMoney(c.amount_cents, s.currency)}{" "}
                  <Change bps={c.change_bps} />
                </li>
              ))}
              {s.price_changes.length > 6 ? <li className="muted">and {s.price_changes.length - 6} earlier</li> : null}
            </ul>
          )}
        </div>
        <div>
          <div className="eyebrow">Off-cycle charges</div>
          {s.one_off.length === 0 ? <p className="muted">None.</p> : (
            <ul className="plain">
              {s.one_off.map((o) => (
                <li key={o.id}><span className="mono">{o.date}</span> {formatMoney(o.amount_cents, s.currency)} <span className="cell-sub">{o.id}</span></li>
              ))}
            </ul>
          )}
          <p className="muted small">Not counted in the monthly amount.</p>
        </div>
        <p className="muted small">
          First charged {s.first_charged} · {formatCount(s.months)} months billed
          {s.year_ago_cents !== null && s.year_ago_cents !== undefined
            ? ` · ${formatMoney(s.year_ago_cents, s.currency)} a month a year ago` : ""}
        </p>
      </div>
    </div>
  );
}

function Table({ subs, currency }: { subs: Subscription[]; currency: string }) {
  const [open, setOpen] = useState<string | null>(null);
  return (
    <div className="table-wrap">
      <table className="subs">
        <thead>
          <tr>
            <th>Vendor</th><th>Billed</th><th>Last 12 months</th><th className="num">Change</th>
            <th className="num">Monthly</th><th className="num">Yearly</th>
          </tr>
        </thead>
        <tbody>
          {subs.map((s) => {
            const key = `${s.vendor}|${s.currency}`;
            const expanded = open === key;
            return (
              <Fragment key={key}>
                <tr className={expanded ? "open" : undefined}>
                  <td>
                    <button type="button" className="row-toggle" aria-expanded={expanded}
                            onClick={() => setOpen(expanded ? null : key)}>
                      <span className="caret" aria-hidden="true">›</span>{s.vendor}
                    </button>
                    <div className="sub-tags">
                      <span className="tag">{s.category}</span>
                      {s.kind === "variable" ? <span className="tag">varies</span> : null}
                      {s.one_off.length ? <span className="tag">{s.one_off.length} off-cycle</span> : null}
                    </div>
                  </td>
                  <td className="billed">
                    {ordinal(s.billing_day)} of the month
                    <div className="cell-sub">{s.status === "active" ? `next ${dayLabel(s.next_expected)}` : `last ${s.last_charged}`}</div>
                  </td>
                  <td><Trend s={s} /></td>
                  <td className="num"><Change bps={s.change_bps} /></td>
                  <td className="num amount">{formatMoney(s.monthly_cents, s.currency)}{s.currency !== currency ? ` ${s.currency}` : ""}</td>
                  <td className="num">{formatMoney(s.annual_cents, s.currency)}</td>
                </tr>
                {expanded ? (
                  <tr className="detail-row"><td colSpan={6}><Detail s={s} /></td></tr>
                ) : null}
              </Fragment>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function Upcoming({ f }: { f: SubscriptionsFacts }) {
  const shown = f.upcoming.slice(0, 8);
  return (
    <div className="card">
      <div className="eyebrow">Next {f.upcoming_days} days</div>
      {shown.length === 0 ? <p className="muted">Nothing expected.</p> : (
        <table className="bridge vendors upcoming">
          <tbody>
            {shown.map((u) => (
              <tr key={`${u.vendor}|${u.date}`}>
                <td className="op">{dayLabel(u.date)}</td>
                <td>{u.vendor}{u.kind === "variable" ? <span className="muted"> · about</span> : null}</td>
                <td className="num">{formatMoney(u.amount_cents, f.currency)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {f.upcoming.length > shown.length ? (
        <p className="needs-foot">and {f.upcoming.length - shown.length} more, {formatMoney(f.upcoming_cents, f.currency)} in all</p>
      ) : null}
    </div>
  );
}

function ByCategory({ f }: { f: SubscriptionsFacts }) {
  const totals = new Map<string, number>();
  for (const s of f.subscriptions) {
    if (s.currency === f.currency) totals.set(s.category, (totals.get(s.category) ?? 0) + s.monthly_cents);
  }
  const rows = [...totals.entries()].sort((a, b) => b[1] - a[1]);
  const max = rows[0]?.[1] ?? 1;
  return (
    <div className="card">
      <div className="eyebrow">Monthly by category</div>
      <ul className="cat-bars">
        {rows.map(([cat, cents]) => (
          <li key={cat}>
            <span>{cat}</span>
            <span className="num">{formatMoney(cents, f.currency)}</span>
            <span className="bar bar-thin" aria-hidden="true"><span style={{ width: `${(cents / max) * 100}%`, background: "var(--series-1)" }} /></span>
          </li>
        ))}
      </ul>
    </div>
  );
}

export default function SubscriptionsPage() {
  const [result] = useApi(() => api.subscriptions());
  const [kind, setKind] = useState<Kind>("all");
  const [sort, setSort] = useState<Sort>("monthly");
  if (result.state === "loading") return <Loading what="subscriptions" />;
  if (result.state === "error") return <ErrorBox error={result.error} />;
  const f = result.data.data;
  const subs = f.subscriptions.filter((s) => kind === "all" || s.kind === kind).sort(SORTS[sort]);
  const fixed = f.subscriptions.filter((s) => s.kind === "fixed").length;
  return (
    <>
      <PageHead eyebrow={<>Data through {f.as_of} · found from monthly billing patterns</>} title="Subscriptions">
        <p className="lede">
          Everything that charges you on the same day each month, what it costs a year, and when it changed.
        </p>
      </PageHead>
      <div className="kpis kpis-4">
        <Stat label="Per month" value={formatMoney(f.monthly_cents, f.currency)}
              hint={`${formatCount(f.active_count)} active subscriptions`} />
        <Stat label="Per year" value={formatMoney(f.annual_cents, f.currency)} hint="at today's prices" />
        <Stat label={`Next ${f.upcoming_days} days`} value={formatMoney(f.upcoming_cents, f.currency)}
              hint={`${formatCount(f.upcoming.length)} charges expected`} />
        <Stat label="Price changes" value={formatCount(f.changed_count)} hint="in the last 90 days" />
      </div>
      <div className="block today-grid">
        <Upcoming f={f} />
        <ByCategory f={f} />
      </div>
      <div className="block" data-testid="subscriptions">
        <BlockHead index="01" title="All subscriptions" count={subs.length} aside={
          <span className="filters inline">
            <label>Show
              <select value={kind} onChange={(e) => setKind(e.target.value as Kind)}>
                <option value="all">All</option>
                <option value="fixed">Fixed price ({fixed})</option>
                <option value="variable">Varies monthly ({f.subscriptions.length - fixed})</option>
              </select>
            </label>
            <label>Sort
              <select value={sort} onChange={(e) => setSort(e.target.value as Sort)}>
                <option value="monthly">Monthly cost</option>
                <option value="next">Next charge</option>
                <option value="vendor">Name</option>
              </select>
            </label>
          </span>
        } />
        {subs.length === 0 ? (
          <div className="empty"><strong>No subscriptions found.</strong> A vendor shows up here after three monthly charges.</div>
        ) : <Table subs={subs} currency={f.currency} />}
      </div>
      {f.stopped.length ? (
        <div className="block">
          <BlockHead index="02" title="Stopped" count={f.stopped.length} aside="no charge since the expected date" />
          <div className="table-wrap">
            <table>
              <thead><tr><th>Vendor</th><th>Last charged</th><th>Expected</th><th className="num">Was monthly</th></tr></thead>
              <tbody>
                {f.stopped.map((s) => (
                  <tr key={`${s.vendor}|${s.currency}`}>
                    <td>{s.vendor} <Badge tone="neutral">stopped</Badge></td>
                    <td className="date">{s.last_charged}</td>
                    <td className="date">{s.next_expected}</td>
                    <td className="num">{formatMoney(s.monthly_cents, s.currency)}</td>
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
