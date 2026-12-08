"use client";

import { useEffect } from "react";

import { api } from "@/lib/api";
import { DATA_CHANGED } from "@/lib/data-events";
import { useApi } from "@/lib/use-api";

// What the footer says depends on where the data comes from; it never claims sample data
// when the dashboard is showing someone's own accounts.
export const FOOTER: Record<string, string> = {
  sample: "Built on the public Rho API. Showing sandbox and synthetic data.",
  bank_export: "Showing your bank statement exports, kept on this computer. Tally never connects to your bank.",
  rho: "Built on the public Rho API. Showing your Rho account.",
  none: "Built on the public Rho API.",
};

export function Footer() {
  const [health, reload] = useApi(() => api.health());
  useEffect(() => {
    window.addEventListener(DATA_CHANGED, reload);
    return () => window.removeEventListener(DATA_CHANGED, reload);
  }, [reload]);
  const source = health.state === "ready" ? health.data.data.data_source : "none";
  return (
    <footer className="footer">
      <span data-testid="footer-source">{FOOTER[source] ?? FOOTER.none}</span>
      <span className="mono">read-only by design</span>
    </footer>
  );
}
