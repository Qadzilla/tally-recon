import { fileURLToPath } from "node:url";

import type { NextConfig } from "next";

// Pin the project root so a lockfile in a parent directory is never mistaken for ours.
const root = fileURLToPath(new URL(".", import.meta.url));

const config: NextConfig = {
  reactStrictMode: true,
  poweredByHeader: false,
  turbopack: { root },
  outputFileTracingRoot: root,
};

export default config;
