"use client";

import Link from "next/link";

import { Badge, BlockHead, ErrorBox, Loading, Meter, PageHead, Stat } from "@/components/status";
import { api, type ReconSummary, type UnmatchedBank, type UnmatchedRecord } from "@/lib/api";
import { formatMoney, formatCount, label } from "@/lib/format";
import { useApi } from "@/lib/use-api";
import { usePaged } from "@/lib/use-paged";

type Source = ReconSummary["sources"][number];

const COLORS = {
  reconciled: "var(--series-1)",
  partial: "var(--series-2)",
  unreconciled: "var(--series-3)",
  excluded: "var(--series-4)",
};

function pct(part: number, whole: number): string {
  return whole > 0 ? `${((part / whole) * 100).toFixed(1)}%` : "–";
}

function Bridge({ source }: { source: Source }) {
  return (
    <>
      {source.totals.map((t) => (
        <div key={t.currency}>
          <div className="bridge-caption">
            <span className="eyebrow">Bridge · {t.currency}</span>
            {t.balanced ? <Badge tone="good">balanced</Badge> : <Badge tone="bad">does not balance</Badge>}
          </div>
          <table className="bridge" aria-label={`${source.name} totals ${t.currency}`}>
            <tbody>
              <tr><td className="op" /><td>Book records</td><td className="num">{formatMoney(t.records_total, t.currency)}</td></tr>
              <tr><td className="op">−</td><td>Unmatched records</td><td className="num">{formatMoney(-t.records_unmatched, t.currency)}</td></tr>
              <tr><td className="op">+</td><td>Match differences</td><td className="num">{formatMoney(t.matched_difference, t.currency)}</td></tr>
              <tr><td className="op">+</td><td>Unmatched bank</td><td className="num">{formatMoney(t.bank_unmatched, t.currency)}</td></tr>
              <tr className="total"><td className="op">=</td><td>Bank covered</td><td className="num">{formatMoney(t.bank_covered, t.currency)}</td></tr>
            </tbody>
          </table>
        </div>
      ))}
    </>
  );
}

function SourceCard({ source, index }: { source: Source; index: number }) {
  return (
    <div className="card" data-testid={`source-${source.name}`}>
      <div className="source-head">
        <span className="index">{String(index + 1).padStart(2, "0")}</span>
        <div>
          <h3>{source.name}</h3>
          <span className="kind">{source.kind}</span>
        </div>
        <span className="spacer" />
        {source.needs_review > 0 ? (
          <Link href="/review"><Badge tone="warn">{source.needs_review} to review</Badge></Link>
        ) : (
          <Badge tone="good">nothing to review</Badge>
        )}
      </div>
      <div className="meters">
        <div className="meter-row">
          <div className="meter-label">
            <span>Bank matched</span>
            <span><b>{formatCount(source.bank_matched)}</b> / {formatCount(source.bank_covered)} · {pct(source.bank_matched, source.bank_covered)}</span>
          </div>
          <Meter thin label={`${source.name} bank matched ${pct(source.bank_matched, source.bank_covered)}`}
                 parts={[
                   { name: "matched", value: source.bank_matched, color: "var(--series-1)" },
                   { name: "unmatched", value: source.bank_covered - source.bank_matched, color: "var(--series-3)" },
                 ]} />
        </div>
        <div className="meter-row">
          <div className="meter-label">
            <span>Records matched</span>
            <span><b>{formatCount(source.records_matched)}</b> / {formatCount(source.records)} · {pct(source.records_matched, source.records)}</span>
          </div>
          <Meter thin label={`${source.name} records matched ${pct(source.records_matched, source.records)}`}
                 parts={[
                   { name: "matched", value: source.records_matched, color: "var(--series-1)" },
                   { name: "unmatched", value: source.records - source.records_matched, color: "var(--series-3)" },
                 ]} />
        </div>
      </div>
      <div className="tiers" aria-label="Matches by tier">
        <span className="tiers-total">{formatCount(source.matches)} matches</span>
        {Object.entries(source.by_tier).length ? (
          Object.entries(source.by_tier).map(([k, v]) => <span key={k} className="tag">{k} <b>{formatCount(v)}</b></span>)
        ) : (
          <span className="tag">no matches</span>
        )}
      </div>
      <Bridge source={source} />
    </div>
  );
}

function Reason({ reason, detail }: { reason: string; detail: string }) {
  return (
    <div className="reason">
      <span className="tag">{label(reason)}</span>
      <span className="reason-detail">{detail}</span>
    </div>
  );
}

function UnmatchedBankTable() {
  const paged = usePaged<UnmatchedBank>((cursor) => api.unmatchedBank(cursor));
  return (
    <section className="block">
      <BlockHead index="02" title="Bank transactions with no book record" count={paged.total} />
      {paged.error ? <ErrorBox error={paged.error} /> : null}
      <div className="table-wrap">
        <table>
          <thead>
            <tr><th>Date</th><th>Counterparty</th><th className="num">Amount</th><th>Source</th><th>Why</th></tr>
          </thead>
          <tbody>
            {paged.items.map((u) => (
              <tr key={`${u.source}-${u.bank_id}`}>
                <td className="date">{u.date}</td>
                <td>{u.counterparty}<div className="cell-sub">{u.bank_id}</div></td>
                <td className="num amount">{formatMoney(u.amount, u.currency)}</td>
                <td><span className="tag">{u.source}</span></td>
                <td><Reason reason={u.reason} detail={u.detail} /></td>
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
    <section className="block">
      <BlockHead index="03" title="Book records with no bank transaction" count={paged.total} />
      {paged.error ? <ErrorBox error={paged.error} /> : null}
      <div className="table-wrap">
        <table>
          <thead>
            <tr><th>Date</th><th>Vendor</th><th className="num">Amount</th><th>Record</th><th>Why</th></tr>
          </thead>
          <tbody>
            {paged.items.map((u) => (
              <tr key={`${u.source}-${u.record_id}`}>
                <td className="date">{u.date}</td>
                <td>{u.vendor}<div className="cell-sub">{u.source}</div></td>
                <td className="num amount">{formatMoney(u.amount, u.currency)}</td>
                <td className="mono">{u.record_id}<div className="cell-sub">row {u.row}</div></td>
                <td><Reason reason={u.reason} detail={u.detail} /></td>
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
  const excludedTotal = excluded.reduce((n, [, v]) => n + v, 0);
  const decisions = Object.values(s.decisions).reduce((a, b) => a + b, 0);
  return (
    <>
      <PageHead eyebrow={<>{s.period.start} → {s.period.end} · {s.timezone}</>} title="Reconciliation">
        <div className="lede-row">
          <p className="lede">
            Bank transactions matched against {s.sources.map((x) => x.name).join(", ")}.
          </p>
          {s.balanced ? <Badge tone="good">totals balance</Badge> : <Badge tone="bad">totals do not balance</Badge>}
        </div>
      </PageHead>

      <div className="kpis">
        <Stat label="Bank transactions" value={formatCount(s.bank.in_period)}
              hint={excluded.length ? `${excludedTotal} not reconciled: ${excluded.map(([k, v]) => `${v} ${k.replaceAll("_", " ")}`).join(", ")}` : undefined} />
        <Stat label="Reconciled" dot={COLORS.reconciled} value={formatCount(s.bank.reconciled)}
              hint={`${pct(s.bank.reconciled, s.bank.in_period)} · in every source that covers them`} />
        <Stat label="Partly reconciled" dot={COLORS.partial} value={formatCount(s.bank.partial)} hint="matched in some sources" />
        <Stat label="Unreconciled" dot={COLORS.unreconciled} value={formatCount(s.bank.unreconciled)} hint="no source matched" />
        <Stat label="Decisions" value={formatCount(decisions)} hint="accepted or rejected by you" />
      </div>
      <div className="distribution">
        <Meter label={`${pct(s.bank.reconciled, s.bank.in_period)} of bank transactions reconciled`}
               parts={[
                 { name: "reconciled", value: s.bank.reconciled, color: COLORS.reconciled },
                 { name: "partial", value: s.bank.partial, color: COLORS.partial },
                 { name: "unreconciled", value: s.bank.unreconciled, color: COLORS.unreconciled },
                 { name: "excluded", value: excludedTotal, color: COLORS.excluded },
               ]} />
        <div className="legend">
          <span><i className="swatch" style={{ background: COLORS.reconciled }} />Reconciled <b>{pct(s.bank.reconciled, s.bank.in_period)}</b></span>
          <span><i className="swatch" style={{ background: COLORS.partial }} />Partly <b>{pct(s.bank.partial, s.bank.in_period)}</b></span>
          <span><i className="swatch" style={{ background: COLORS.unreconciled }} />Unreconciled <b>{pct(s.bank.unreconciled, s.bank.in_period)}</b></span>
          <span><i className="swatch" style={{ background: COLORS.excluded }} />Pending or failed <b>{pct(excludedTotal, s.bank.in_period)}</b></span>
        </div>
      </div>

      <div className="block">
        <BlockHead index="01" title="Sources" count={s.sources.length}
                   aside={<>Each bridge walks book totals to the bank total it should equal.</>} />
        <div className="cards">
          {s.sources.map((src, i) => <SourceCard key={src.name} source={src} index={i} />)}
        </div>
      </div>
      <UnmatchedBankTable />
      <UnmatchedRecordTable />
      <p className="eyebrow block">Report digest <span className="mono">{s.report_digest.slice(0, 16)}</span></p>
    </>
  );
}
