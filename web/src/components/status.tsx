import type { ReactNode } from "react";

import type { ApiError } from "@/lib/api";

export function Loading({ what }: { what: string }) {
  return <p className="loading" role="status">Loading {what}…</p>;
}

export function ErrorBox({ error }: { error: ApiError }) {
  return (
    <div className="error" role="alert">
      <strong>{error.code === "no_report" ? "No reconciliation yet." : "Something went wrong."}</strong>{" "}
      <span>{error.message}</span>
    </div>
  );
}

export function Badge({ tone, children }: { tone: "good" | "bad" | "warn" | "neutral"; children: ReactNode }) {
  return <span className={`badge badge-${tone}`}>{children}</span>;
}

export function Stat({ label, value, hint, dot }: { label: string; value: string; hint?: string; dot?: string }) {
  return (
    <div className="stat">
      <div className="stat-label">
        {dot ? <span className="swatch" style={{ background: dot }} aria-hidden="true" /> : null}
        {label}
      </div>
      <div className="stat-value">{value}</div>
      {hint ? <div className="stat-hint">{hint}</div> : null}
    </div>
  );
}

export function PageHead({ eyebrow, title, children }: { eyebrow: ReactNode; title?: string; children?: ReactNode }) {
  return (
    <div className="page-head">
      <div className="eyebrow">{eyebrow}</div>
      {title ? <h1>{title}</h1> : null}
      {children}
    </div>
  );
}

export function BlockHead({ index, title, count, aside }: { index: string; title: ReactNode; count?: number | null; aside?: ReactNode }) {
  return (
    <div className="block-head">
      <span className="index">{index}</span>
      <h2>
        {title} {count !== null && count !== undefined ? <span className="count">({count})</span> : null}
      </h2>
      {aside ? <span className="aside">{aside}</span> : null}
    </div>
  );
}

export function Meter({ parts, thin, label }: { parts: { value: number; color: string; name: string }[]; thin?: boolean; label: string }) {
  const total = parts.reduce((n, p) => n + p.value, 0) || 1;
  return (
    <div className={thin ? "bar bar-thin" : "bar"} role="img" aria-label={label}>
      {parts.filter((p) => p.value > 0).map((p) => (
        <span key={p.name} style={{ width: `${(p.value / total) * 100}%`, background: p.color }} />
      ))}
    </div>
  );
}
