---
name: postpilot
description: Operate PostPilot, the self-hosted auto poster for YouTube Shorts, Instagram Reels/carousels and TikTok. Use when asked to add videos or slide carousels, write captions, schedule or post content, check what's going out today, fix failed posts, fill days below the 3-a-day minimum, or report performance (top posts, best times) through PostPilot's MCP server or its JSON CLI.
---

# Operating PostPilot

PostPilot posts short videos and carousels on a schedule through official APIs. You drive it
through the **MCP server** (`/mcp`, preferred) or the **JSON CLI** (`postpilot --json ...` inside
the `api` container). Both expose the same task-shaped operations and return compact JSON with
short ids you can pass back.

## Connect

- **Claude Desktop / Claude Code:** MCP URL `https://<host>/mcp`, header
  `Authorization: Bearer pp_...` (Settings → API tokens → "Agent token").
- **claude.ai:** Settings → Connectors → Add custom connector → `https://<host>/mcp`. It signs in
  with OAuth (the owner approves once on PostPilot's consent page).
- **Shell:** `docker compose exec api postpilot --json status`.

## First call, every session

`status` — today's posts per account vs its daily minimum (`short` = still missing), what needs
attention (failed, paused, deferred and when it retries) and whether the workers are healthy.

## Everyday workflows

| Goal | MCP | CLI |
|---|---|---|
| Add media as posts | `add_content(items=[{path|url|bundle|media_id, title, captions}])` | `push FILE... [--queue]` |
| Captions you write | `write_captions(post, captions={platform: {title, caption, hashtags, first_comment}})` | `captions POST --caption ... --title ...` |
| Captions the server writes (needs its Anthropic key) | `write_captions(post, auto=true, instructions=...)` | `captions POST --auto` |
| Put posts in queue slots | `schedule(posts=[...], mode="queue", preview=true)`, then again without preview | `schedule POST... --mode queue` |
| Specific time / spread over a range | `schedule(mode="at", at="tomorrow 18:00")`, `mode="spread"` | same flags |
| Post right now | `change_post(action="post_now", posts=[POST])` | `post-now POST` |
| See the plan | `get_schedule(days=7)` (shows short days) | `calendar --days 7` |
| Change slots / minimum | `set_queue(queue, slots=[...], daily_minimum=3)` | `queue --slot "daily 09:00" --min 3` |
| Retry / pause / cancel / move | `change_post(action=retry|pause|resume|cancel|skip, posts=[...])`, `action="reschedule", at=...` | `pub retry POST...` |
| Undo a batch | `change_post(action="undo", batch=BATCH)` | `undo BATCH` |
| Find posts | `find(text=..., status=failed)` | `find TEXT --status failed` |
| Performance | `analytics(days=28)` | `analytics --days 28` |
| Reuse winners on short days | `analytics(evergreen_fill=true, evergreen_rule={min_percentile: 80, cooldown_days: 60})` | `analytics --evergreen` |
| Who did what | `audit(action="post.")` | `audit --action post.` |

## Rules that keep you out of trouble

- **Preview big changes.** `schedule(..., preview=true)` first for more than a few posts; every
  bulk change returns a `batch` id that `change_post(action="undo", batch=...)` reverts.
- **Limits are enforced by the server.** `deferred` / `rate_limited` / `quota_used_up` means
  "it will post in the next allowed window". Do **not** retry, re-post or create duplicates.
- **Dry-run is the default.** Accounts in dry-run return `dryrun://` URLs; nothing is public.
  Going live is the owner's decision (Accounts → Mode → Live and `POSTPILOT_MODE=live`); don't
  flip it on your own.
- **TikTok needs the owner's own choices** (privacy, interactions, disclosure, music consent) in
  Accounts → TikTok settings; `list_accounts` shows `tiktok: settings_needed_in_web_ui` until then.
  Never pick these for them.
- **Media is fixed automatically** (aspect, length rules, loudness). `cant_post_to` in
  `add_content` lists platforms a file can't go to (too long, too many slides); tell the user.
- **Captions:** YouTube title ≤ 100; captions ≤ 5000 (YouTube) / 2200 (Instagram, TikTok); ≤ 5
  hashtags on YouTube, ≤ 30 on Instagram. Never invent facts, prices or results in captions.
- **Approvals:** if the workspace requires approval, new posts wait in Approvals; an agent token
  with the owner's role can approve, but ask the user before approving content you wrote.

## Daily minimum (3 a day per account)

1. `status` → which accounts are short today.
2. `get_schedule(days=7)` → short days this week.
3. If the backlog is empty, ask the user for content, or add some (`add_content`) and
   `schedule(mode="queue")`. With evergreen fill on, proven posts fill gaps automatically.

## Troubleshooting

| Answer | Meaning | Do |
|---|---|---|
| `account_needs_reauth` | The platform revoked access | Ask the user to reconnect in Accounts |
| `tiktok_settings_required` | TikTok choices missing | Ask the user to set them in Accounts |
| `instagram_needs_public_media` | Images need public storage | Owner sets S3/R2 (SETUP.md) |
| `ai_not_configured` | No Anthropic key on the server | Write captions yourself with `write_captions(captions=...)` |
| `quota_used_up` / `deferred` | Daily limit reached | Nothing; it posts in the next window |
