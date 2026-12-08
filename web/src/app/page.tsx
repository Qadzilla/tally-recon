"use client";

import Link from "next/link";

import { Badge, ErrorBox, Loading, Stat } from "@/components/status";
import { api, type ReconSummary, type UnmatchedBank, type UnmatchedRecord } from "@/lib/api";
import { formatCents, formatCount, label } from "@/lib/format";
import { useApi } from "@/lib/use-api";
import { usePaged } from "@/lib/use-paged";

type Source = ReconSummary["sources"][number];

function Bridge({ source }: { source: Source }) {
  return (
    <>
      {source.totals.map((t) => (
        <table key={t.currency} className="bridge" aria-label={`${source.name} totals ${t.currency}`}>
          <tbody>
            <tr><td>Book records</td><td className="num">{formatCents(t.records_total, t.currency)}</td></tr>
            <tr><td>Remove unmatched records</td><td className="num">{formatCents(-t.records_unmatched, t.currency)}</td></tr>
            <tr><td>Add match differences</td><td className="num">{formatCents(t.matched_difference, t.currency)}</td></tr>
            <tr><td>Add unmatched bank</td><td className="num">{formatCents(t.bank_unmatched, t.currency)}</td></tr>
            <tr className="total">
              <td>= Bank covered {t.balanced ? <Badge tone="good">balanced</Badge> : <Badge tone="bad">does not balance</Badge>}</td>
              <td className="num">{formatCents(t.bank_covered, t.currency)}</td>
            </tr>
          </tbody>
        </table>
      ))}
    </>
  );
}

function SourceCard({ source }: { source: Source }) {
  return (
    <div className="card" data-testid={`source-${source.name}`}>
      <h3>
        <span>
          {source.name} <span className="muted">({source.kind})</span>
        </span>
        {source.needs_review > 0 ? (
          <Link href="/review"><Badge tone="warn">{source.needs_review} to review</Badge></Link>
        ) : (
          <Badge tone="good">nothing to review</Badge>
        )}
      </h3>
      <p className="muted">
        {formatCount(source.matches)} matches · bank {formatCount(source.bank_matched)}/{formatCount(source.bank_covered)} matched ·
        records {formatCount(source.records_matched)}/{formatCount(source.records)} matched
      </p>
      <p className="muted">
        By tier: {Object.entries(source.by_tier).map(([k, v]) => `${k} ${v}`).join(", ") || "none"}
      </p>
      <Bridge source={source} />
    </div>
  );
}

function UnmatchedBankTable() {
  const paged = usePaged<UnmatchedBank>((cursor) => api.unmatchedBank(cursor));
  return (
    <section>
      <h2>Bank transactions with no book record {paged.total !== null ? <span className="muted">({paged.total})</span> : null}</h2>
      {paged.error ? <ErrorBox error={paged.error} /> : null}
      <div className="table-wrap">
        <table>
          <thead>
            <tr><th>Date</th><th>Counterparty</th><th className="num">Amount</th><th>Source</th><th>Why</th></tr>
          </thead>
          <tbody>
            {paged.items.map((u) => (
              <tr key={`${u.source}-${u.bank_id}`}>
                <td>{u.date}</td>
                <td>{u.counterparty}<div className="ids">{u.bank_id}</div></td>
                <td className="num">{formatCents(u.amount, u.currency)}</td>
                <td>{u.source}</td>
                <td>{label(u.reason)}: {u.detail}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {paged.hasMore ? <button className="more" onClick={paged.loadMore} disabled={paged.loading}>Load more</button> : null}
    </section>
  );
}

function UnmatchedRecordTable() {
  const paged = usePaged<UnmatchedRecord>((cursor) => api.unmatchedRecords(cursor));
  return (
    <section>
      <h2>Book records with no bank transaction {paged.total !== null ? <span className="muted">({paged.total})</span> : null}</h2>
      {paged.error ? <ErrorBox error={paged.error} /> : null}
      <div className="table-wrap">
        <table>
          <thead>
            <tr><th>Date</th><th>Vendor</th><th className="num">Amount</th><th>Record</th><th>Why</th></tr>
          </thead>
          <tbody>
            {paged.items.map((u) => (
              <tr key={`${u.source}-${u.record_id}`}>
                <td>{u.date}</td>
                <td>{u.vendor}</td>
                <td className="num">{formatCents(u.amount, u.currency)}</td>
                <td className="mono">{u.record_id} (row {u.row})</td>
                <td>{label(u.reason)}: {u.detail}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {paged.hasMore ? <button className="more" onClick={paged.loadMore} disabled={paged.loading}>Load more</button> : null}
    </section>
  );
}

export default function ReconciliationPage() {
  const [summary] = useApi(() => api.reconciliation());
  if (summary.state === "loading") return <Loading what="the reconciliation" />;
  if (summary.state === "error") return <ErrorBox error={summary.error} />;
  const s = summary.data.data;
  const excluded = Object.entries(s.bank.excluded_by_status);
  return (
    <>
      <h1>Reconciliation</h1>
      <p className="lede">
        {s.period.start} to {s.period.end} ({s.timezone}) · bank transactions matched against{" "}
        {s.sources.map((x) => x.name).join(", ")} ·{" "}
        {s.balanced ? <Badge tone="good">totals balance</Badge> : <Badge tone="bad">totals do not balance</Badge>}
      </p>
      <div className="grid">
        <Stat label="Bank transactions" value={formatCount(s.bank.in_period)}
              hint={excluded.length ? `not reconciled: ${excluded.map(([k, v]) => `${v} ${k.replaceAll("_", " ")}`).join(", ")}` : undefined} />
        <Stat label="Reconciled" value={formatCount(s.bank.reconciled)} hint="in every source that covers them" />
        <Stat label="Partly reconciled" value={formatCount(s.bank.partial)} hint="matched in some sources" />
        <Stat label="Unreconciled" value={formatCount(s.bank.unreconciled)} />
        <Stat label="Decisions recorded" value={formatCount(Object.values(s.decisions).reduce((a, b) => a + b, 0))} />
      </div>
      <h2>Sources</h2>
      <div className="cards">
        {s.sources.map((src) => <SourceCard key={src.name} source={src} />)}
      </div>
      <UnmatchedBankTable />
      <UnmatchedRecordTable />
      <p className="muted">Report digest <span className="mono">{s.report_digest.slice(0, 16)}</span></p>
    </>
  );
}
