"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

import { api } from "@/lib/api";
import { useApi } from "@/lib/use-api";

const LINKS = [
  { href: "/", label: "Reconciliation" },
  { href: "/review", label: "Review" },
  { href: "/alerts", label: "Alerts" },
  { href: "/brief", label: "Brief" },
  { href: "/ask", label: "Ask" },
];

export function Nav() {
  const path = usePathname();
  const [health] = useApi(() => api.health());
  return (
    <header className="header">
      <div className="header-inner">
        <Link href="/" className="brand">
          Tally
        </Link>
        <nav aria-label="Main">
          {LINKS.map((l) => (
            <Link key={l.href} href={l.href} className={path === l.href ? "nav-link active" : "nav-link"}
                  aria-current={path === l.href ? "page" : undefined}>
              {l.label}
            </Link>
          ))}
        </nav>
        <div className="header-meta">
          {health.state === "ready" ? (
            <span>
              v{health.data.data.version} · AI: {health.data.data.ai_provider}
              {health.data.data.read_only ? " · read-only" : ""}
            </span>
          ) : null}
        </div>
      </div>
    </header>
  );
}
