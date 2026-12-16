import { defineConfig, devices } from "@playwright/test";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(fileURLToPath(import.meta.url), "../..");
const python = process.env.AR_PYTHON ?? join(root, ".venv", process.platform === "win32" ? "Scripts/python.exe" : "bin/python");
const port = 8799;
// A fresh data directory per run keeps fixture tests away from real research data.
process.env.AR_E2E_DATA ??= mkdtempSync(join(tmpdir(), "ar-e2e-"));
export const TOKEN = "e2e-local-fixture-only-token";
// Use an installed browser (Edge on Windows) so no browser download is needed; set AR_E2E_CHANNEL="" for bundled Chromium.
const channel = process.env.AR_E2E_CHANNEL ?? (process.platform === "win32" ? "msedge" : undefined);

export default defineConfig({
  testDir: "./e2e",
  timeout: 90_000,
  expect: { timeout: 30_000 },
  workers: 1,
  reporter: [["list"]],
  use: { baseURL: `http://127.0.0.1:${port}`, channel: channel || undefined, trace: "retain-on-failure" },
  projects: [
    { name: "desktop", use: { viewport: { width: 1280, height: 800 } } },
    { name: "mobile", use: { ...devices["Pixel 7"], channel: channel || undefined } },
  ],
  webServer: {
    command: `"${python}" "${join(root, "scripts", "serve.py")}" --fixture`,
    url: `http://127.0.0.1:${port}/healthz`,
    reuseExistingServer: false,
    env: { AR_DATA_DIR: process.env.AR_E2E_DATA, AR_PORT: String(port), AR_AUTH_TOKEN: TOKEN },
  },
});
