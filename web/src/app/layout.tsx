import type { Metadata } from "next";
import type { ReactNode } from "react";

import { Nav } from "@/components/nav";

import "./globals.css";

export const metadata: Metadata = {
  title: "Tally",
  description: "Reconciliation and spend intelligence, built on the public Rho API.",
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body>
        <Nav />
        <main className="main">{children}</main>
        <footer className="footer">
          Built on the public Rho API. This dashboard shows sandbox and synthetic data only.
        </footer>
      </body>
    </html>
  );
}
