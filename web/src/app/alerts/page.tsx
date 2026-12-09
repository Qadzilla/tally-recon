"use client";

import { useState } from "react";

import { Badge, ErrorBox, Loading, PageHead } from "@/components/status";
import { api, type Alert } from "@/lib/api";
import { label } from "@/lib/format";
import { usePaged } from "@/lib/use-paged";

const TYPES = ["amount_spike", "new_vendor", "duplicate_charge", "unusual_timing", "round_number", "subscription_price_change"];
const TONE = { high: "bad", medium: "warn", low: "neutral" } as const;

export default function AlertsPage() {
  const [type, setType] = useState("");
  const [severity, setSeverity] = useState("");
  const alerts = usePaged<Alert>((cursor) => api.alerts(cursor, type || undefined, severity || undefined), `${type}|${severity}`);
  return (
    <>
      <PageHead eyebrow="Alerts · last 90 days" title="Unusual spend">
        <p className="lede">
          Every explanation is computed from the transactions it lists, so you can check it yourself.
        </p>
      </PageHead>
      <div className="filters">
        <label>
          Type
          <select value={type} onChange={(e) => setType(e.target.value)} aria-label="Alert type">
            <option value="">All types</option>
            {TYPES.map((t) => <option key={t} value={t}>{label(t)}</option>)}
          </select>
        </label>
        <label>
          Severity
          <select value={severity} onChange={(e) => setSeverity(e.target.value)} aria-label="Severity">
            <option value="">All</option>
            <option value="high">High</option>
            <option value="medium">Medium</option>
            <option value="low">Low</option>
          </select>
        </label>
        {alerts.total !== null ? <span className="total" data-testid="alerts-total">{alerts.total} alerts</span> : null}
      </div>
      {alerts.error ? <ErrorBox error={alerts.error} /> : null}
      {alerts.loading && alerts.items.length === 0 ? <Loading what="alerts" /> : null}
      <div className="list">
        {alerts.items.map((a) => (
          <article key={a.id} className="item alert" data-testid="alert-item">
            <span className="alert-date">{a.date}</span>
            <div className="alert-body">
              <div className="item-head">
                <Badge tone={TONE[a.severity]}>{a.severity}</Badge>
                <span className="tag">{label(a.type)}</span>
              </div>
              <div className="alert-title">{a.title}</div>
              <p>{a.explanation}</p>
              <div className="ids">{a.id} · transactions {a.transaction_ids.join(", ")}</div>
            </div>
          </article>
        ))}
      </div>
      {alerts.hasMore ? <button className="more" onClick={alerts.loadMore} disabled={alerts.loading}>Load more</button> : null}
    </>
  );
}
