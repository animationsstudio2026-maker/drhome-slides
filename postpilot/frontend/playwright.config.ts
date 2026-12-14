import { defineConfig, devices } from "@playwright/test";

const API_PORT = 8010;
const WEB_PORT = 3010;
const E2E_DB = "e2e.sqlite3";

export default defineConfig({
  testDir: "./e2e",
  timeout: 60_000,
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? "github" : "list",
  use: { baseURL: `http://127.0.0.1:${WEB_PORT}`, trace: "off" },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: [
    {
      cwd: "../backend",
      command:
        `rm -f ${E2E_DB} && .venv/bin/alembic upgrade head && ` +
        `.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port ${API_PORT}`,
      url: `http://127.0.0.1:${API_PORT}/health`,
      reuseExistingServer: false,
      timeout: 60_000,
      env: {
        APP_ENV: "test",
        DATABASE_URL: `sqlite:///./${E2E_DB}`,
        REDIS_URL: "redis://127.0.0.1:1/0",
        SECRET_KEY: "e2e-secret-key-not-for-production-use-0123456789",
        OWNER_EMAIL: "owner@example.com",
        OWNER_PASSWORD: "e2e-password-123",
        PUBLIC_BASE_URL: `http://127.0.0.1:${WEB_PORT}`,
        WEB_BASE_URL: `http://127.0.0.1:${WEB_PORT}`,
        POSTPILOT_MODE: "dry_run",
      },
    },
    {
      command: `npx next dev --port ${WEB_PORT} --hostname 127.0.0.1`,
      url: `http://127.0.0.1:${WEB_PORT}/login`,
      reuseExistingServer: false,
      timeout: 120_000,
      env: { API_INTERNAL_URL: `http://127.0.0.1:${API_PORT}` },
    },
  ],
});
