# PostPilot user guide

PostPilot posts your short videos and carousels to **YouTube Shorts, Instagram and TikTok** on a
schedule, by itself, through each platform's official API. You (or Claude) add content; PostPilot
fixes the media for each platform, writes captions if you want, picks the time slots, posts,
checks the post went live, and tells you if anything needs you.

Setup (keys, going live, production) is in `SETUP.md`. Limits are in `KNOWN_LIMITS.md`.

---

## The idea in one minute

- **Accounts** are your YouTube channels, Instagram and TikTok accounts. Each has a **daily
  minimum** (default 3 posts a day).
- **Queues** hold weekly **time slots** (default weekdays 07:30, 13:00, 18:30; weekends 09:30,
  13:30, 18:30; the platforms a few minutes apart). Content you add takes the next free slot on every account it fits.
- **Autopilot** runs all the time: it fills days that are short of the minimum from your backlog
  (and, if you turn it on, by reposting proven posts), captions posts that arrived without text,
  publishes on time, retries safely, and sends you alerts.
- **Dry-run** is the default. Nothing goes out for real until you switch an account *and* the
  server to live. Dry-run posts show links like `dryrun://youtube/...`.

## Daily use

### Add content

- **Compose** (web): drop a video or several images (a carousel), or paste a link
  (Google Drive and Dropbox share links work). Write the text per platform, or click
  **Write with AI**. Insert a **template** or a **hashtag group** if you saved some. Then:
  - **Add to queue**: the next free slots.
  - **Schedule at**: a specific time.
  - **Post now**.
  - **Save draft**.
- **Watch folder** (hands-free): drop files into the `inbox` folder. Each video becomes a post and
  goes into the queue on its own. A folder with images plus a `caption.txt` becomes a carousel.
- **Claude**: "Here are 20 clips, caption them and fill next week" works through MCP. See
  `skills/postpilot/SKILL.md`.

Media is fixed automatically:
- vertical 1080×1920;
- loudness evened out;
- carousels resized per platform;
- a carousel becomes a slideshow Short on YouTube.

If something can't be fixed (for example a video too long for TikTok), PostPilot tells you which
platforms it can't go to instead of cutting it.

### See what's going out

- **Dashboard**: today and the next 7 days against your daily minimum. Red means a day is short.
- **Calendar**: week or month view; drag a post to another day to move it.
- **Queue**: edit slots per weekday, pause a queue, reorder, and see **runway** (how many days of
  content you have left). **Fill short days from backlog** does now what autopilot does hourly.
- **Posts**: every post with its status per account; **post now**, retry, pause or cancel.

### When something needs you

PostPilot emails workspace owners, and any Slack, Discord or webhook channels you add, when:

| Message | What to do |
|---|---|
| A post failed | Open Posts, read the reason, fix it, press **Retry** |
| Reconnect an account | Accounts → **Reconnect** (the platform revoked access). Its posts resume by themselves |
| Days below the daily minimum | Add content, or turn on evergreen reposting |
| Content is running low | Same: the runway is under 3 days |
| Waiting for approval | Approvals → **Approve** or **Send back** with a note |

"Deferred" is normal: a platform's daily limit was reached, so the post goes out in the next
allowed window. Nothing to do.

### Approvals and team

- **Settings → Require approval**: new posts wait in **Approvals** until an owner or approver
  approves them.
- **Settings → Members**: invite people with a role.

| Role | What they can do |
|---|---|
| Owner | Everything |
| Editor | Create, schedule and post |
| Approver | Approve and read |
| Viewer | Read only |

### Analytics

**Analytics** shows:
- totals against the previous period, and views by day;
- top posts, and each platform side by side;
- a **best times** heatmap once you have 20+ posts at least a week old;
- **Export CSV**.

Numbers refresh at 1 hour, 1 day, 7 days and 30 days after posting, then weekly. A summary email
arrives every Monday morning.

**Evergreen reposting** (off by default):
- Add a rule, for example "top 20% by views, at most every 60 days, at most 3 times".
- Tick **Fill short days from evergreen posts**.
- Proven posts then fill days your backlog can't. Reposts are unchanged and spaced out; keep the
  cooldown long.

### Captions with AI

With an Anthropic key in `.env`:
- **Settings → AI captions and brand voice**: describe your brand, audience and tone.
- **Write with AI** in Compose fills every platform's title, caption and hashtags from the
  video's frames, for you to edit.
- With **Autopilot** ticked, posts that arrive with no text (watch folder, imports) get captions
  automatically.

Claude through MCP can also write captions without a server key.

### TikTok specifics

TikTok requires that **you** choose, per account:
- who can see your posts;
- whether comments, Duet and Stitch are allowed;
- the commercial-content disclosure;
- your agreement to its Music Usage Confirmation.

Do it once in Accounts → **TikTok settings**. Until TikTok audits your app, posts can only be
**Only me**. **Inbox** mode instead sends each video to your TikTok inbox as a draft to post with
one tap.

## Moving from Buffer

**Settings → Move from Buffer**:
1. Upload Buffer's CSV export, or paste a Buffer access token.
2. Click **Preview**, then **Import**.
3. Posts keep their Buffer times; the rest go into your queue.

Posts for networks PostPilot doesn't support are listed and skipped.

## Safety switches

- **Kill switch** (Settings): stops all posting immediately. Nothing is lost; posts wait.
- **Pause** an account or a queue.
- **Undo**: every bulk change (a schedule, an import, a fill) has a batch id; "undo" cancels what
  it scheduled that hasn't posted yet.
- **Audit log**: who did what and when, including Claude's actions.

## Backups

`make backup` daily (see `SETUP.md` → Backups), and keep your `.env` somewhere safe.
