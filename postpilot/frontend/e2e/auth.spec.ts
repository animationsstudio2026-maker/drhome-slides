import { execFileSync } from "node:child_process";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { expect, test } from "@playwright/test";
import { totp } from "./totp";

function makeClip(): string {
  const out = join(mkdtempSync(join(tmpdir(), "pp-e2e-")), "short.mp4");
  execFileSync("ffmpeg", [
    "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=360x640:rate=30",
    "-t", "1", "-c:v", "libx264", "-pix_fmt", "yuv420p", out,
  ]);
  return out;
}

const EMAIL = "owner@example.com";
const PASSWORD = "e2e-password-123";

test("owner signs in with 2FA, creates an agent token, connects a demo account and posts", async ({ page }) => {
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

  // Connect a demo YouTube account and post a Short now (dry-run: nothing leaves the machine).
  await page.getByRole("link", { name: "Accounts" }).click();
  await page.getByRole("button", { name: "Add demo" }).first().click();
  await expect(page.getByTestId("account-youtube")).toContainText("dry-run");

  await page.getByRole("link", { name: "Compose" }).click();
  await page.getByLabel("Media file").setInputFiles(makeClip());
  await expect(page.getByTestId("media-item")).toContainText("360×640");
  await page.getByLabel("Title").fill("E2E Short");
  await page.getByLabel("Description").fill("Saved by PostPilot");
  await page.getByLabel("Hashtags").fill("#shorts");
  await page.getByRole("button", { name: "Post now" }).click();
  await expect(page.getByTestId("results")).toContainText("published");
  await expect(page.getByTestId("results")).toContainText("dryrun://youtube/");

  await page.getByRole("link", { name: "All posts" }).click();
  await expect(page.getByTestId("post-card").first()).toContainText("E2E Short");
  await expect(page.getByTestId("post-card").first()).toContainText("published");
});
