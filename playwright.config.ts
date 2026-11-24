import { defineConfig } from "@playwright/test";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const seed = process.env.AGENTFORGE_BROWSER_SEED_FILE ??
  join(mkdtempSync(join(tmpdir(), "agentforge-browser-")), "seed.json");

process.env.AGENTFORGE_BROWSER_SEED_FILE = seed;

export default defineConfig({
  testDir: "./tests/browser",
  fullyParallel: false,
  workers: 1,
  reporter: "list",
  use: { baseURL: "http://127.0.0.1:3011", trace: "off" },
  webServer: [
    {
      command: "python apps/api/tests/browser_server.py",
      env: { AGENTFORGE_ENVIRONMENT: "test", PYTHONPATH: "apps/api", AGENTFORGE_BROWSER_SEED_FILE: seed },
      url: "http://127.0.0.1:8011/api/v1/health/live",
      gracefulShutdown: { signal: "SIGTERM", timeout: 10000 },
      timeout: 90000,
    },
    {
      command: [
        "npm run build --workspace @agentforge/web",
        "mkdir -p apps/web/.next/standalone/apps/web/.next",
        "cp -R apps/web/.next/static apps/web/.next/standalone/apps/web/.next/",
        "node apps/web/.next/standalone/apps/web/server.js",
      ].join(" && "),
      env: {
        AGENTFORGE_API_ORIGIN: "http://127.0.0.1:8011", NEXT_TELEMETRY_DISABLED: "1",
        HOSTNAME: "127.0.0.1", PORT: "3011",
      },
      url: "http://127.0.0.1:3011/api/healthz",
      timeout: 90000,
    },
  ],
});
