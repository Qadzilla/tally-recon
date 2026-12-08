import { GeistMono } from "geist/font/mono";
import { GeistSans } from "geist/font/sans";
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
    <html lang="en" className={`${GeistSans.variable} ${GeistMono.variable}`}>
      <body>
        <Nav />
        <main className="main">{children}</main>
        <footer className="footer">
          <span>Built on the public Rho API. This dashboard shows sandbox and synthetic data only.</span>
          <span className="mono">read-only by design</span>
        </footer>
      </body>
    </html>
  );
}
