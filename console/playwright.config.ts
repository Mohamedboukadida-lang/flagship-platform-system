import { defineConfig, devices } from "@playwright/test";

// The end-to-end tests run against the stack that e2e/run.sh starts; run them through it.
export default defineConfig({
  testDir: "e2e",
  // One stack, shared: tests run one at a time.
  workers: 1,
  forbidOnly: !!process.env.CI,
  // Real models answer in minutes on a CPU (E2E_MODELS=ollama); the stub in a second.
  timeout: process.env.E2E_MODELS === "ollama" ? 900_000 : 120_000,
  reporter: process.env.CI ? [["list"], ["html", { open: "never" }]] : "list",
  use: {
    ...devices["Desktop Chrome"],
    baseURL: process.env.E2E_BASE_URL ?? "http://localhost:5173",
    // Traces cost CPU; CI keeps them for failures (--trace retain-on-failure).
    trace: "off",
    // A browser already on the machine instead of the one Playwright installs.
    launchOptions: { executablePath: process.env.E2E_CHROMIUM },
  },
});
