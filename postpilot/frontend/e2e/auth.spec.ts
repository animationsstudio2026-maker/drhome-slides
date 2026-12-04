import { expect, test } from "@playwright/test";
import { totp } from "./totp";

const EMAIL = "owner@example.com";
const PASSWORD = "e2e-password-123";

test("owner signs in, sets up 2FA, reaches the dashboard, creates an agent token", async ({ page }) => {
  await page.goto("/");
  await expect(page).toHaveURL(/\/login/);

  await page.getByLabel("Email").fill(EMAIL);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();

  await expect(page).toHaveURL(/\/setup-2fa/);
  const secret = (await page.getByTestId("totp-secret").textContent())!.replace(/\s/g, "");
  await page.getByLabel(/code/i).fill(totp(secret));
  await page.getByRole("button", { name: /turn on 2fa/i }).click();
  await expect(page.getByTestId("recovery-codes")).toBeVisible();
  await page.getByRole("button", { name: /continue/i }).click();

  await expect(page.getByRole("heading", { name: "Dashboard" })).toBeVisible();
  await expect(page.getByTestId("mode-badge")).toHaveText("DRY-RUN");

  await page.getByRole("link", { name: "Settings" }).click();
  await page.getByRole("button", { name: "Create token" }).click();
  await expect(page.getByTestId("new-token")).toContainText("pp_");

  await page.getByRole("link", { name: "Audit log" }).click();
  await expect(page.getByTestId("audit-rows")).toContainText("token.create");

  // Sign out, sign back in with 2FA (next time step so the code is not a replay).
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page).toHaveURL(/\/login/);
  await page.getByLabel("Email").fill(EMAIL);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.getByLabel(/6-digit code/).fill(totp(secret, Date.now(), 1));
  await page.getByRole("button", { name: "Verify" }).click();
  await expect(page.getByRole("heading", { name: "Dashboard" })).toBeVisible();
});
