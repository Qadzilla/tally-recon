import { fileURLToPath } from "node:url";

import type { NextConfig } from "next";

// Pin the project root so a lockfile in a parent directory is never mistaken for ours.
const root = fileURLToPath(new URL(".", import.meta.url));

// `pnpm build:local` builds a static copy into out/ for `tally serve --dashboard`, which
// serves it on the API's own origin. Every page is a client component, so nothing needs a
// Node server.
const local = process.env.TALLY_STATIC_EXPORT === "1";

const config: NextConfig = {
  ...(local ? { output: "export" as const, trailingSlash: true } : {}),
  reactStrictMode: true,
  poweredByHeader: false,
  turbopack: { root },
  outputFileTracingRoot: root,
};

export default config;
