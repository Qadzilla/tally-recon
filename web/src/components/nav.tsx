"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect } from "react";

import { api, type Health } from "@/lib/api";
import { DATA_CHANGED } from "@/lib/data-events";
import { useApi } from "@/lib/use-api";

// Reconciliation and Review need books to match against; a bank export alone has none.
const LINKS = [
  { href: "/", label: "Today" },
  { href: "/reconciliation", label: "Reconciliation", needsReport: true },
  { href: "/review", label: "Review", needsReport: true },
  { href: "/alerts", label: "Alerts" },
  { href: "/subscriptions", label: "Subscriptions" },
  { href: "/budgets", label: "Budgets" },
  { href: "/brief", label: "Brief" },
  { href: "/ask", label: "Ask" },
  { href: "/settings", label: "Settings" },
];

const SOURCE: Record<string, { text: string; title: string; dot: string }> = {
  sample: { text: "Sample data", title: "Rho sandbox and synthetic books, not your accounts", dot: "dot-warn" },
  bank_export: { text: "Your data", title: "Imported from your bank's statement exports; kept on this computer", dot: "dot-good" },
  rho: { text: "Rho · read-only", title: "Every Rho call is a GET; writes are refused in the client", dot: "dot-good" },
};

export function visibleLinks(h: Pick<Health, "report" | "workspace"> | null) {
  return LINKS.filter((l) => !l.needsReport || !h || h.report || !h.workspace);
}

export function Nav() {
  const path = usePathname();
  const [health, reload] = useApi(() => api.health());
  const h = health.state === "ready" ? health.data.data : null;
  const source = h ? SOURCE[h.data_source] : undefined;
  useEffect(() => {
    window.addEventListener(DATA_CHANGED, reload);
    return () => window.removeEventListener(DATA_CHANGED, reload);
  }, [reload]);
  return (
    <header className="header">
      <div className="header-inner">
        <Link href="/" className="brand" aria-label="Tally home">
          <span className="brand-mark" aria-hidden="true">
            <svg width="12" height="12" viewBox="0 0 12 12" fill="none">
              <path d="M1.5 2.5h9M6 2.5v8M3.5 6.5h5" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
            </svg>
          </span>
          Tally
        </Link>
        <nav aria-label="Main" className="nav">
          {visibleLinks(h).map((l) => (
            <Link key={l.href} href={l.href} className={path === l.href ? "nav-link active" : "nav-link"}
                  aria-current={path === l.href ? "page" : undefined}>
              {l.label}
            </Link>
          ))}
        </nav>
        <div className="header-meta">
          {h ? (
            <>
              {source ? (
                <span className="chip" title={source.title} data-testid="data-chip">
                  <span className={`dot ${source.dot}`} />
                  {source.text}
                </span>
              ) : null}
              {h.read_only ? <span className="chip">demo</span> : null}
              <span className="chip">AI · {h.ai_provider}</span>
              <span className="chip">v{h.version}</span>
            </>
          ) : null}
        </div>
      </div>
    </header>
  );
}
