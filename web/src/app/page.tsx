"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useSyncExternalStore } from "react";

import { Badge, BlockHead, ErrorBox, Loading, PageHead, Stat } from "@/components/status";
import { api, type PinnedFacts, type TodayFacts } from "@/lib/api";
import { formatCount, formatMoney, label } from "@/lib/format";
import { currentSince, markSeen, recordVisit, subscribe } from "@/lib/last-visit";
import { withoutCitations } from "@/lib/pinned";
import { useApi } from "@/lib/use-api";
import { useKeys } from "@/lib/use-keys";

const TONE = { high: "bad", medium: "warn", low: "neutral" } as const;

function greeting(hour: number): string {
  if (hour < 5) return "Working late";
  if (hour < 12) return "Good morning";
  if (hour < 18) return "Good afternoon";
  return "Good evening";
}

function when(iso: string): string {
  return new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" }).format(new Date(iso));
}

function runwayText(t: TodayFacts): { value: string; hint: string } {
  const m = t.runway.months_tenths;
  if (m === null) return { value: "Not limited", hint: "cash grew over the last 3 months" };
  return {
    value: `${Math.trunc(m / 10)}.${m % 10} mo`,
    hint: `at ${formatMoney(t.net_burn_cents, t.currency)} net burn a month`,
  };
}

function weekHint(t: TodayFacts): string {
  const out = -t.this_week.outflow_cents;
  const typical = -t.average_week.outflow_cents;
  if (typical <= 0) return `${formatMoney(t.this_week.outflow_cents, t.currency)} out`;
  const diff = Math.round(((out - typical) / typical) * 100);
  const direction = diff === 0 ? "in line with" : diff > 0 ? `${diff}% above` : `${-diff}% below`;
  return `spent ${formatMoney(out, t.currency)}, ${direction} a typical week`;
}

function NeedsYou({ t }: { t: TodayFacts }) {
  const review = Object.entries(t.review_by_source).filter(([, n]) => n > 0);
  // Without books to reconcile against (a bank export alone), there is nothing to review
  // or reconcile: those counts are null and their rows are left out.
  const rows = [
    {
      href: "/review",
      count: t.needs_review,
      what: "matches to review",
      detail: review.length ? review.map(([s, n]) => `${s} ${n}`).join(" · ") : "nothing waiting",
      key: "r",
    },
    {
      href: "/alerts",
      count: t.since.alert_count,
      what: "new alerts",
      detail: t.since.alert_count ? "cite transactions you haven't seen" : "nothing unusual since last time",
      key: "a",
    },
    {
      href: "/reconciliation",
      count: t.unreconciled,
      what: "unreconciled bank transactions",
      detail: "no source matched them",
      key: "c",
    },
  ];
  return (
    <div className="card needs" data-testid="needs-you">
      <div className="eyebrow">Needs you</div>
      <ul className="needs-list">
        {rows.flatMap((r) => (r.count === null ? [] : [{ ...r, count: r.count }])).map((r) => (
          <li key={r.href}>
            <Link href={r.href} className={r.count > 0 ? "needs-row has" : "needs-row"}>
              <span className="needs-count">{formatCount(r.count)}</span>
              <span className="needs-what">
                {r.what}
                <span className="needs-detail">{r.detail}</span>
              </span>
              <kbd aria-hidden="true">{r.key}</kbd>
            </Link>
          </li>
        ))}
      </ul>
      {t.pending_count > 0 ? (
        <p className="needs-foot">
          {formatCount(t.pending_count)} transactions still pending ({formatMoney(t.pending_cents, t.currency)}).
        </p>
      ) : null}
    </div>
  );
}

function TopVendors({ t }: { t: TodayFacts }) {
  return (
    <div className="card">
      <div className="eyebrow">Top spend this week</div>
      {t.top_vendors.length === 0 ? (
        <p className="muted">No spending this week.</p>
      ) : (
        <table className="bridge vendors">
          <tbody>
            {t.top_vendors.map((v, i) => (
              <tr key={v.vendor}>
                <td className="op">{String(i + 1).padStart(2, "0")}</td>
                <td>{v.vendor}{v.count > 1 ? <span className="muted"> × {v.count}</span> : null}</td>
                <td className="num">{formatMoney(v.amount_cents, t.currency)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

function Pinned({ p }: { p: PinnedFacts }) {
  return (
    <div className="block" data-testid="pinned">
      <BlockHead index="01" title="Pinned questions" count={p.questions.length}
                 aside={<Link href="/ask">Ask and pin another</Link>} />
      {p.questions.length === 0 ? (
        <div className="empty">
          Pin the questions you ask often, from <Link href="/ask">Ask</Link>, and their answers show here every day.
        </div>
      ) : (
        <ul className="pinned-list">
          {p.questions.map((q) => (
            <li key={q.question} className={q.refused ? "pinned refused" : "pinned"}>
              <div className="pinned-q">{q.question}</div>
              <div className="pinned-a">{withoutCitations(q.answer)}</div>
              {q.citations.length ? (
                <div className="pinned-meta">cites {q.citations.length} transaction{q.citations.length === 1 ? "" : "s"}</div>
              ) : null}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function SinceLastVisit({ t }: { t: TodayFacts }) {
  const s = t.since;
  const intro = s.first_visit ? "Your first visit: here are the last seven days." : `Since ${when(s.window_start)}`;
  return (
    <div className="block" data-testid="since">
      <BlockHead index="02" title={s.first_visit ? "The last seven days" : "Since your last visit"} count={s.count}
                 aside={s.count > 0 ? <button type="button" onClick={() => markSeen(t.watermark)}>Mark all as seen</button> : null} />
      {s.count === 0 ? (
        <div className="empty">
          <strong>You&apos;re up to date.</strong> Nothing new since {when(s.window_start)}.
        </div>
      ) : (
        <>
          <p className="since-summary">
            {intro} · <b>{formatCount(s.count)}</b> new · in <b>{formatMoney(s.inflow_cents, t.currency)}</b> · out{" "}
            <b>{formatMoney(-s.outflow_cents, t.currency)}</b>
          </p>
          <div className="table-wrap">
            <table>
              <thead>
                <tr><th>Date</th><th>Counterparty</th><th>Category</th><th>Status</th><th className="num">Amount</th></tr>
              </thead>
              <tbody>
                {s.transactions.map((x) => (
                  <tr key={x.id}>
                    <td className="date">{x.date}</td>
                    <td>{x.counterparty}<div className="cell-sub">{x.id}</div></td>
                    <td><span className="tag">{x.category}</span></td>
                    <td>{x.status === "settled" ? <span className="muted">settled</span> : <Badge tone="warn">{x.status}</Badge>}</td>
                    <td className="num amount">{formatMoney(x.amount_cents, t.currency)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {s.count > s.transactions.length ? (
            <p className="eyebrow table-more">Showing the {s.transactions.length} most recent of {formatCount(s.count)}</p>
          ) : null}
          {s.alerts.length ? (
            <div className="list since-alerts">
              {s.alerts.map((a) => (
                <Link key={a.id} href="/alerts" className="item alert-row">
                  <Badge tone={TONE[a.severity as keyof typeof TONE] ?? "neutral"}>{a.severity}</Badge>
                  <span className="tag">{label(a.type)}</span>
                  <span className="alert-title">{a.title}</span>
                  <span className="alert-date">{a.date}</span>
                </Link>
              ))}
            </div>
          ) : null}
        </>
      )}
    </div>
  );
}

function TodayView({ since }: { since: string }) {
  const router = useRouter();
  const [today] = useApi(() => api.today(since || null), since);
  const [pinned] = useApi(() => api.pinned());
  const ready = today.state === "ready" ? today.data.data : null;
  const books = ready?.needs_review !== null;
  useKeys(books
    ? { r: () => router.push("/review"), a: () => router.push("/alerts"), c: () => router.push("/reconciliation") }
    : { a: () => router.push("/alerts") });

  useEffect(() => {
    if (ready) recordVisit(since, ready.watermark);
  }, [ready, since]);

  if (today.state === "loading") return <Loading what="today" />;
  if (today.state === "error") return <ErrorBox error={today.error} />;
  const t = today.data.data;
  const runway = runwayText(t);
  return (
    <>
      <PageHead eyebrow={<>Data through {t.as_of} · cash as of {when(t.cash_as_of)}</>} title="Today">
        <p className="lede">
          {greeting(new Date().getHours())}. Here is where {books ? t.business_name : "your money"} stands.
        </p>
      </PageHead>
      <div className="kpis kpis-4">
        <Stat label="Cash on hand" value={formatMoney(t.cash_total_cents, t.currency)}
              hint={`across ${t.accounts.length} checking and savings account${t.accounts.length === 1 ? "" : "s"}`} />
        <Stat label="Runway" value={runway.value} hint={runway.hint} />
        <Stat label="This week" value={formatMoney(t.this_week.net_cents, t.currency)} hint={weekHint(t)} />
        <Stat label="New since last visit" value={formatCount(t.since.count)}
              hint={t.since.alert_count ? `${t.since.alert_count} new alert${t.since.alert_count === 1 ? "" : "s"}` : "no new alerts"} />
      </div>
      {pinned.state === "ready" ? <Pinned p={pinned.data.data} /> : null}
      <div className="block today-grid">
        <NeedsYou t={t} />
        <TopVendors t={t} />
      </div>
      <SinceLastVisit t={t} />
    </>
  );
}

export default function TodayPage() {
  // Read from storage on the client only; the server renders the loading state.
  const since = useSyncExternalStore(subscribe, currentSince, () => null);
  if (since === null) return <Loading what="today" />;
  return <TodayView since={since} />;
}
