"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

import { api } from "@/lib/api";
import { useApi } from "@/lib/use-api";

const LINKS = [
  { href: "/", label: "Today" },
  { href: "/reconciliation", label: "Reconciliation" },
  { href: "/review", label: "Review" },
  { href: "/alerts", label: "Alerts" },
  { href: "/subscriptions", label: "Subscriptions" },
  { href: "/budgets", label: "Budgets" },
  { href: "/brief", label: "Brief" },
  { href: "/ask", label: "Ask" },
];

export function Nav() {
  const path = usePathname();
  const [health] = useApi(() => api.health());
  const h = health.state === "ready" ? health.data.data : null;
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
          {LINKS.map((l) => (
            <Link key={l.href} href={l.href} className={path === l.href ? "nav-link active" : "nav-link"}
                  aria-current={path === l.href ? "page" : undefined}>
              {l.label}
            </Link>
          ))}
        </nav>
        <div className="header-meta">
          {h ? (
            <>
              <span className="chip" title="Every Rho call is a GET; writes are refused in the client">
                <span className="dot dot-good" />
                Rho · read-only
              </span>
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
