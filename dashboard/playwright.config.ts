import { defineConfig } from "@playwright/test";

const deployedUrl = process.env.SENTINELEVAL_REPORT_URL;

export default defineConfig({
  testDir: "./tests",
  workers: 1,
  use: { baseURL: deployedUrl || "http://127.0.0.1:4173", channel: "msedge", headless: true, trace: "retain-on-failure" },
  webServer: deployedUrl ? undefined : [
    { command: ".venv\\Scripts\\python.exe -m uvicorn sentineleval.report_api:create_app --factory --host 127.0.0.1 --port 8100",
      cwd: "..", url: "http://127.0.0.1:8100/api/benchmarks", timeout: 45_000 },
    { command: "node node_modules/vite/bin/vite.js preview --host 127.0.0.1 --port 4173 --strictPort",
      url: "http://127.0.0.1:4173", timeout: 45_000 },
  ],
});
