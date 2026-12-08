import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { defineConfig, devices } from "@playwright/test";

// The end-to-end run starts the real API on a fresh demo workspace (offline AI, so no
// key is needed and nothing leaves the machine) and a production build of the dashboard.
const API_PORT = 8710;
const WEB_PORT = 3710;
process.env.TALLY_E2E_DIR ??= mkdtempSync(join(tmpdir(), "tally-e2e-"));
const workspace = process.env.TALLY_E2E_DIR;
const api = `http://127.0.0.1:${API_PORT}`;
const web = `http://127.0.0.1:${WEB_PORT}`;
process.env.TALLY_E2E_API = api; // the tests read decisions back from the API

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: [["list"]],
  timeout: 60_000,
  use: {
    baseURL: web,
    viewport: { width: 1280, height: 900 },
    trace: "retain-on-failure",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"], viewport: { width: 1280, height: 900 } } }],
  webServer: [
    {
      command: `uv --project ../python run tally --dir "${workspace}" serve --demo --port ${API_PORT} --cors ${web}`,
      url: `${api}/v1/health`,
      env: { TALLY_AI: "offline", ANTHROPIC_API_KEY: "", ANTHROPIC_AUTH_TOKEN: "" },
      timeout: 180_000,
      reuseExistingServer: false,
    },
    {
      command: `pnpm build && pnpm exec next start --port ${WEB_PORT} --hostname 127.0.0.1`,
      url: web,
      env: { NEXT_PUBLIC_TALLY_API: api },
      timeout: 300_000,
      reuseExistingServer: false,
    },
  ],
});
