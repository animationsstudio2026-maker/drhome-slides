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
  test.setTimeout(120_000);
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

  // Schedule a second post three days out, drag it to a neighbouring day, then publish it (dry-run).
  const tz = "America/Los_Angeles";
  const dayIn = (n: number) =>
    new Date(Date.now() + n * 86_400_000).toLocaleDateString("en-CA", { timeZone: tz });
  const target = dayIn(3);
  await page.goto("/compose"); // a fresh form (client navigation keeps the last one's state)
  await page.getByLabel("Media file").setInputFiles(makeClip());
  await expect(page.getByTestId("media-item")).toBeVisible();
  await page.getByLabel("Title").fill("Scheduled Short");
  await page.getByLabel("Schedule time").fill(`${target}T10:00`);
  await page.getByRole("button", { name: "Schedule at" }).click();
  await expect(page.getByTestId("results")).toContainText("scheduled");

  await page.getByRole("link", { name: "Calendar" }).click();
  await expect(page.getByRole("heading", { name: "Calendar" })).toBeVisible();
  if (!(await page.getByTestId(`day-${target}`).isVisible())) {
    await page.getByRole("button", { name: "→" }).click();
  }
  const from = page.getByTestId(`day-${target}`);
  await expect(from.getByTestId("cal-item")).toContainText("10:00");
  const to = (await page.getByTestId(`day-${dayIn(2)}`).isVisible()) ? dayIn(2) : dayIn(4);
  await from.getByTestId("cal-item").dragTo(page.getByTestId(`day-${to}`));
  await expect(page.getByTestId(`day-${to}`).getByTestId("cal-item")).toContainText("10:00");
  await expect(from.getByTestId("cal-item")).toHaveCount(0);

  await page.getByRole("link", { name: "Queue" }).click();
  await expect(page.getByTestId("runway").first()).toContainText("days");

  await page.getByRole("link", { name: "Posts" }).click();
  const card = page.getByTestId("post-card").filter({ hasText: "Scheduled Short" });
  await card.getByRole("button", { name: "post now" }).click();
  await expect(card).toContainText("dryrun://youtube/");

  // TikTok: TikTok's posting rules need the user's own choices (no default privacy).
  await page.getByRole("link", { name: "Accounts" }).click();
  await page.getByRole("button", { name: "Add demo" }).nth(2).click();
  const tt = page.getByTestId("tiktok-settings");
  await expect(tt).toContainText("Posting as");
  const save = tt.getByRole("button", { name: "Save TikTok settings" });
  await expect(save).toBeDisabled();
  await tt.getByLabel("Who can view your posts").selectOption("SELF_ONLY");
  await tt.getByLabel("Allow comments").check();
  await tt.getByRole("checkbox", { name: /Music Usage Confirmation/ }).check();
  await save.click();
  await expect(page.getByTestId("account-tiktok")).toContainText("TikTok posts: Only me");

  // Analytics: published dry-run posts are counted; evergreen rules can be added.
  await page.getByRole("link", { name: "Analytics" }).click();
  await expect(page.getByTestId("totals")).toContainText("Posts");
  await expect(page.getByTestId("daily-views")).toBeVisible();
  await expect(page.getByText(/Not enough data yet/)).toBeVisible();
  await page.getByRole("button", { name: "Add rule" }).click();
  await expect(page.getByTestId("evergreen-rules")).toContainText("top 20% by views");

  // Stage 8: library, notifications, approvals.
  await page.getByRole("link", { name: "Settings" }).click();
  await page.getByLabel("Group name").fill("money");
  await page.getByLabel("Group hashtags").fill("#money #budget");
  await page.getByRole("button", { name: "Add group" }).click();
  await expect(page.getByTestId("hashtag-groups")).toContainText("#money #budget");
  await page.getByLabel("Name", { exact: true }).last().fill("Team");
  await page.getByLabel("Type").selectOption("email");
  await page.getByLabel("Address").fill("team@example.com");
  await page.getByRole("button", { name: "Add channel" }).click();
  const ch = page.getByTestId("channels");
  await expect(ch).toContainText("team@example.com");
  await ch.getByRole("button", { name: "Send test" }).click();
  await expect(ch).toContainText("Sent ✓");
  await page.getByLabel(/Require approval/).click();
  await expect(page.getByLabel(/Require approval/)).toBeChecked();

  await page.goto("/compose");
  await page.getByLabel("Media file").setInputFiles(makeClip());
  await expect(page.getByTestId("media-item")).toBeVisible();
  await page.getByLabel("Hashtag group").selectOption({ label: "money (2)" });
  await expect(page.getByLabel("Hashtags").first()).toHaveValue(/#money #budget/);
  await page.getByLabel("Title").fill("Needs approval");
  await page.getByRole("button", { name: "Save draft" }).click();
  await page.getByRole("link", { name: "Approvals" }).click();
  const row = page.getByTestId("approval").filter({ hasText: "Needs approval" });
  await expect(row).toBeVisible();
  await row.getByRole("button", { name: "Approve" }).click();
  await expect(row).toHaveCount(0);

  // Stage 9: Buffer CSV preview (nothing is created until Import).
  await page.getByRole("link", { name: "Settings" }).click();
  await page.getByLabel("CSV", { exact: true }).setInputFiles({
    name: "buffer.csv",
    mimeType: "text/csv",
    buffer: Buffer.from("Text,Media URL,Profile\nHello,https://cdn.example.com/a.mp4,TikTok\nNope,,Twitter\n"),
  });
  await page.getByRole("button", { name: "Preview" }).click();
  await expect(page.getByTestId("buffer-report")).toContainText("1 of 2 posts can be imported");
});
