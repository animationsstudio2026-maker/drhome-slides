# PostPilot — Implementation Plan

> **Status:** Draft for approval. No code is written until you approve this plan.
> **Branch:** `claude/postpilot-auto-poster-sa6bv5` · **Date:** 2026-12-04
> **Product:** A self-hosted Buffer replacement for short-form video **and photo carousels** on TikTok,
> Instagram, and YouTube Shorts. It runs on **autopilot**: you drop content in, and it is processed,
> captioned, scheduled, published, verified, measured, and recycled with no further clicks.

---

## 0. TL;DR

- **What:** FastAPI + Celery backend, Next.js frontend, Postgres, Redis, S3-compatible storage, ffmpeg.
  Everything runs in Docker Compose on one small VPS.
- **Autopilot:** content comes in from a watch folder (Dropbox, Google Drive, S3/R2 or a local folder),
  the API or a CLI. Then: auto-fix the media, let AI write per-platform captions, fill the next queue
  slot, publish through official APIs, verify the post is live, post the first comment, pull analytics,
  and re-queue top performers. You only hear about exceptions.
- **Reliability:** the database is the source of truth. Each publish is a checkpointed state machine
  with an idempotency key, so a crash, restart or retry can never post twice or lose a post.
- **Rules:** official APIs only. Platform limits are tracked, and posts wait for the next window
  instead of being forced through. Nothing evades quotas, spam detection or duplicate detection.
- **No caps in our code:** unlimited workspaces, accounts, videos, queues and schedules. The only
  limits are the platforms' own (tracked and respected) and your disk.
- **Dry-run first:** every platform has a mock adapter. The whole system runs end to end without
  credentials; an account goes live only once you connect real credentials and switch it to live.
- **Volume:** a built-in **daily minimum of 3 posts per platform per account** (YouTube, TikTok, Instagram).
  Every day in the next week is checked, and short days get filled or flagged. The platforms' maximums are
  far higher (section 3.1).
- **Built for Claude to operate:** the main way to run PostPilot is asking me. An MCP server and a JSON CLI
  expose about a dozen compact tools ("what's posting today?", "add these 20 slides and fill next week").
  The web UI is mainly for checking and visual edits (section 3.2).
- **Build order:** your 9 stages, unchanged. Each stage ends with passing tests, a commit and a summary.
- **Section 11** lists the defaults I'll use unless you change them. The biggest one: **carousel
  support is in scope**, because this repo already produces carousels and Buffer handles them today.

---

## 1. Goals and non-goals

### Goals (v1)
1. Replace Buffer for TikTok, Instagram and YouTube Shorts, covering video and photo carousels.
2. Run fully hands-off once set up (section 3). People step in only where a platform requires it.
3. Be production-grade: no duplicate posts, no lost posts, a full audit trail, encrypted secrets, tests.
4. Be cheap to run: one VPS plus R2 storage plus API usage. No per-channel pricing.

### Non-goals (v1, adapter-ready for later)
- Other networks (Threads, Facebook Reels, X, LinkedIn, Pinterest, Bluesky). The adapter interface
  makes each one a self-contained module.
- Native mobile apps (the web UI will be responsive), a browser extension, a comment/DM inbox, link-in-bio pages.
- Any unofficial API, scraping, browser automation of platform UIs, fake engagement, or changing
  media to get around duplicate detection.
- SaaS multi-tenancy or billing. This is single-install software, with as many workspaces and users as you want.

---

## 2. What makes it a better Buffer

**Parity (must match Buffer's core):** posting queues with weekly time slots, drag-and-drop calendar,
drafts, multi-account posting, per-network caption customization, first comment, an AI writing assistant,
team roles with approvals, analytics with export, and multiple workspaces/brands.

**Beyond Buffer:**

| Area | PostPilot |
|---|---|
| Limits | No caps on channels, posts, queue length or schedules in our code. Self-hosted, with no per-channel fees. |
| Hands-off intake | Watch folders (Dropbox, Drive, S3/R2, local), REST ingest API and a `postpilot push` CLI. Your `render.py` output can go straight to the queue. |
| Media auto-fix | ffmpeg validates and repairs every file per platform: 9:16, resolution, H.264/AAC, bitrate, faststart, loudness, duration. Carousel images get per-platform renditions (for example 4:5 for the Instagram feed). |
| AI per platform | Captions, titles and hashtags are generated automatically at intake, different for each platform, in your brand voice. The AI can use the transcript and keyframes. |
| Scheduling power | Per-platform time offsets, bulk spreading of 50+ videos across a date range, recurring rules (daily, weekdays, cron), evergreen recycling with cooldowns, and best-time suggestions from **your** data. |
| Reliability | Idempotent publish state machine, quota-aware deferral, exponential backoff, dead-letter queue, one-click retry, post-publish verification with the stored URL, and a full audit log. |
| Safety | Global kill switch, per-account pause, dry-run/sandbox mode, posting-frequency warnings, low-queue runway alerts. |
| Ownership | Your server, your database, your media. Backup/restore and settings export/import. |
| Migration | Buffer importer for schedules and queued posts (stage 9), with a CSV fallback. |

**Honest gaps vs Buffer in v1:** fewer networks, no mobile app or extension, no engagement inbox,
and you run the server (Docker makes that roughly one command; section 4.10).

---

## 3. Autopilot: what "fully automated" means here

```
 INGEST ──► PROCESS ──► WRITE ──► APPROVE ──► SCHEDULE ──► PUBLISH ──► VERIFY ──► LEARN ──► RECYCLE
 watch      validate    AI per-   auto rule   next open    official    live +     metrics   evergreen
 folders,   auto-fix    platform  or human    slot per     APIs,       URL,       sync,     re-queue
 API, CLI,  thumbs,     captions, (optional)  account +    quota-      first      best      after
 upload     subtitles   hashtags              offsets      aware       comment    times     cooldown
                                                    ▲                                  │
                                                    └────── low-queue auto-fill ◄──────┘
```

| Step | Automated behavior | Default |
|---|---|---|
| Ingest | Poll watch folders every 2 min; the API and CLI push instantly. A folder of images plus `caption.txt` becomes a carousel post (the format this repo already produces). | on |
| Process | Probe, auto-fix to each platform's spec, pick a thumbnail, optional subtitles and watermark, detect duplicates by hash. | on |
| Write | If no caption is provided, generate per-platform title, caption, hashtags and first comment from the brand-voice profile. If `caption.txt` exists, use it as the base and adapt it per platform. | on |
| Approve | Approval rules are per workspace and per source. When approval is required, nothing publishes unapproved: an unapproved post gives up its slot and stays at the front of the queue. | auto-approve |
| Schedule | Fill the next open slot per target account, with per-platform offsets. Recurring rules and bulk spread also apply. Default queue has **3 slots a day** per platform. | on |
| Daily minimum | Every hour, check the next 7 days for any account-day below its minimum (default 3). Fill short days from the backlog, then from evergreen (if on); otherwise alert, for example "Tue: TikTok 2/3". | on |
| Publish | Preflight (token, quota, TikTok creator settings), publish, verify, then post the first comment where supported. | on (dry-run until live) |
| Recover | Retry transient errors; move limit-hit posts to the next window; pause the account and alert on auth loss, then resume automatically after reconnecting; send permanent failures to the dead-letter queue with an alert. | on |
| Learn | Pull metrics at +1h, +24h, +7d and +30d, then weekly. Compute best times. Optionally retune slots (opt-in). | on / tune off |
| Recycle | When an account's runway drops below the threshold, re-queue top performers whose cooldown has passed. | off (opt-in per platform) |
| Report | Alerts only on exceptions, plus a weekly summary email. | on |

**Where a person is still required (platform rules, not our choice):**
- Connecting each account once (OAuth), and reconnecting if the platform revokes access.
- App setup and review: Google OAuth app plus the YouTube API audit, Meta app, and TikTok
  app plus Content Posting audit. Until those audits pass, TikTok and new YouTube API projects only
  allow **private** posts. `SETUP.md` walks through each one.
- **TikTok settings:** TikTok's sharing guidelines say the creator must choose privacy and interaction
  settings themselves, with no default pre-selected. For hands-off posting, you choose them **once per
  TikTok account** in an "Autopilot settings" form fed by live `creator_info`, with an explicit consent
  checkbox. Each post can still override them. If a chosen option stops being available, the post is
  **held and you're alerted**; it is never quietly posted with different settings. (Audit risk: R2.)

### 3.1 Posting volume: your minimum and the platform maximums

**Your minimum: 3 posts a day on each platform, per account.** It is the default for every account and can
be changed per account. The default queue template has 3 daily slots, taken from your `wealth/PLAN.md` times
(weekdays 07:30 / 13:00 / 18:30, weekends 09:30 / 13:30 / 18:30, Los Angeles time), with small per-platform
offsets so the three platforms don't all post in the same minute.

**PostPilot itself sets no maximum.** The ceilings are the platforms' own:

| Platform | Hard maximum (platform-enforced) | 3/day uses | What PostPilot does at the limit |
|---|---|---|---|
| YouTube | (a) **API quota** of your Google Cloud project: uploads have their own bucket, **default 100/day**, shared by every channel connected through that project. More can be requested in the audit. (b) A **per-channel 24 h upload cap** across web, mobile and API. YouTube doesn't publish the number; it surfaces as `uploadLimitExceeded`. | ~3% of quota | Defers to the next window (midnight PT for quota, 24 h for the channel cap) |
| Instagram | **50 API-published posts per rolling 24 h** per account (Meta's current page; older pages said 100). PostPilot reads the live value from the API. A carousel counts as 1 post. | 6% | Defers until the oldest post leaves the 24 h window |
| TikTok | **About 15 posts per 24 h** per account via the API. TikTok says "typically around 15"; it varies by creator and is shared across every app posting for that account. | ~20% | Defers on `spam_risk_too_many_posts` |

**The real blocker isn't volume, it's visibility.** Until the reviews pass, TikTok and YouTube only allow
**private** posts through the API (R1). Instagram can post publicly right away for accounts you add to your own app.

**Sensible upper range:** PostPilot **warns** (never blocks) above **5 posts a day** per platform per
account. That's my default, not a platform rule, and you can change it. TikTok is widely quoted as suggesting
1–4 a day, but I couldn't find that on an official TikTok page.

**What 3 a day takes:** if the same piece goes to all three platforms, you need **3 new pieces a day per
brand: about 21 a week, about 90 a month.** To help keep that up:
- bulk import of your rendered slide folders;
- automatic carousel → slideshow conversion so carousels count toward YouTube (**on by default**, since
  YouTube's API can't post images);
- optional evergreen fill;
- runway alerts measured against the minimum.

### 3.2 Built for Claude to operate

You'll mostly run PostPilot by asking me, so the **primary interface is built for an AI operator**. The
web UI is for viewing and visual edits.

**Interfaces**
- **MCP server** at `/mcp` (official Python MCP SDK, Streamable HTTP, served by the API container). Connect it
  in Claude Code (`claude mcp add --transport http postpilot https://<your-domain>/mcp --header "Authorization: Bearer pp_…"`),
  Claude Desktop, or claude.ai as a custom connector (OAuth for claude.ai comes in stage 8).
- **JSON CLI** (`postpilot --json …`) with the same operations, for Claude Code sessions on the server.
- **Claude skill file** (`postpilot/skills/postpilot/SKILL.md`) describing the common workflows, so any new
  Claude session knows how to drive it from the first message.

**Tools:** about 12, each shaped around a task rather than mirroring every REST endpoint.

| Tool | Purpose |
|---|---|
| `status` | One-call overview: today per platform vs the 3/day minimum, runway in days, failures needing action, deferred posts with reasons, autopilot health |
| `list_accounts` | Accounts, dry-run/live mode, token health, review status (TikTok audit, YouTube audit) |
| `add_content` | Add one or many items from a URL, storage path, bundle folder, or Drive/Dropbox link, with optional captions. Processing starts automatically. Returns IDs. |
| `write_captions` | Set per-platform title, caption, hashtags and first comment. I write them myself in the conversation, **so no Anthropic API key is needed when I'm operating**. Or pass `auto: true` to use the server's AI. |
| `schedule` | Queue posts (next open slots) or set exact times for chosen accounts. `preview: true` shows the slot assignments and warnings before anything is committed. Bulk. |
| `get_schedule` | Compact calendar for a date range: counts per day per platform, **days under the minimum**, items |
| `change_post` | Reschedule, pause, resume, skip, cancel, retry or post now. Works on one post or a whole `batch_id`, which is also how a bulk change is **undone in one call**. |
| `set_queue` | View or edit slots, offsets, daily minimum and warning threshold |
| `analytics` | Summary, top posts, best times, platform comparison for a date range |
| `find` | Search posts and media by text, tag or status |
| `audit` | Recent activity, including what the agent did |
| `kill_switch` | Owner scope only; requires `confirm: true` |

**Efficiency rules (tested in every stage)**
- **Compact by default:** counts first, short IDs, local times, cursor pagination. `detail: "full"` gives
  more on request. Tests enforce size budgets, for example a typical `status` reply under 2 KB.
- **Bulk arrays everywhere:** a week of scheduling is one call, not 21.
- **Server does the heavy work:** media processing, slot math, quota checks. I never download or process
  video in the chat.
- **Preview, then commit** for schedule changes. **Idempotency keys**, so a retried tool call never books twice.
- **Errors say what to do next**, for example "TikTok app unaudited → only private; options: inbox mode, or apply for audit (SETUP.md §TikTok)".
- **MCP resources** (brand voice, platform limits, queue template) and **prompts** ("plan next week", "weekly review").

**Guardrails for an AI operator**
- **Scoped agent tokens:** content, schedule and analytics by default. No connecting or deleting accounts,
  managing members, or using the kill switch unless you grant it.
- Destructive or bulk-cancel actions need `confirm: true`. Every action is audit-logged as `agent:<token name>`
  and shown in the UI.
- The agent follows the same rules as everything else: dry-run, kill switch, platform limits, and your saved
  TikTok consent settings. It cannot bypass them.

---

## 4. Architecture

### 4.1 Repository layout
The repo already holds the carousel generators (`render.py`, `slides/`, `wealth/`). They stay untouched.
PostPilot lives in its own folder, so it can be split into its own repo later.

```
/CLAUDE.md                  # repo-wide rules (stage 1); mostly about postpilot/
/.github/workflows/         # CI, path-filtered to postpilot/**
/postpilot/
  PLAN.md  DECISIONS.md  SETUP.md  KNOWN_LIMITS.md  USER_GUIDE.md
  docker-compose.yml  docker-compose.prod.yml  .env.example  Makefile
  backend/
    pyproject.toml  alembic/  alembic.ini
    app/
      api/            # FastAPI routers (v1), deps, error handlers
      agent/          # MCP server + tools (same service layer as REST; compact serializers)
      services/       # use-case layer shared by REST, MCP and CLI
      core/           # settings, security, crypto, logging, rate limits
      db/             # SQLAlchemy models, session, repositories
      domain/         # pure logic: scheduling, slots, tz/DST, quotas, state machine
      platforms/      # adapter interface + youtube/ instagram/ tiktok/ mock/
      media/          # ffprobe/ffmpeg pipeline, profiles, thumbnails, subtitles
      ingest/         # watch folders (dropbox, gdrive, s3, local), URL import, bundles
      ai/             # Anthropic client, prompts, schemas
      notify/         # email, slack, discord, webhook
      analytics/      # sync, aggregation, best-time, evergreen
      workers/        # celery app, tasks, beat schedule
      cli.py          # `postpilot` CLI (Typer)
    tests/            # unit, integration, contract (respx), e2e helpers
  frontend/
    package.json  next.config.ts  src/app/...  src/components/...  tests/e2e/ (Playwright)
  skills/postpilot/SKILL.md   # how a Claude session operates PostPilot
  config/
    platform_specs.yaml     # per-platform media/text limits, versioned, verified per stage
    quotas.yaml             # quota buckets and per-call costs (overridable)
  scripts/                  # backup.sh, restore.sh, seed_demo.py, smoke_*.py
  infra/                    # Caddyfile, Dockerfiles
```

### 4.2 Runtime components

```
                 ┌──────────── Caddy (TLS, prod profile) ────────────┐
 Browser ──────► │  web: Next.js  ──/api/* rewrite──►  api: FastAPI  │◄── platform OAuth callbacks
                 └───────────────────────────────────────┬───────────┘
                                                          │ SQLAlchemy
        ┌──────────────┐   enqueue    ┌──────────┐   ┌────▼──────┐
        │ beat (Celery)│────────────► │  Redis   │   │ Postgres  │  source of truth
        │ dispatcher,  │  (broker,    │ (broker, │   │ (SQLite   │
        │ reconciler,  │   locks)     │  rate    │   │  for unit │
        │ refreshers   │              │  limits) │   │  tests)   │
        └──────────────┘              └────┬─────┘   └────▲──────┘
                                           │              │
             ┌─────────────────────────────▼──────────────┴───────────────┐
             │ workers (Celery) queues: dispatch · publish · media · ai ·  │
             │ analytics · ingest · notify                                 │
             └────┬──────────────────┬─────────────────────┬──────────────┘
                  │ ffmpeg/ffprobe   │ S3 API              │ HTTPS (httpx)
                  ▼                  ▼                     ▼
              local scratch     R2 / S3 / MinIO    YouTube · Instagram · TikTok
                                (signed URLs)       · Anthropic · Slack/Discord/SMTP
```

- **Dev compose:** postgres, redis, minio, mailpit (catches outgoing email), api, worker, beat, web.
- **Prod compose:** adds Caddy (automatic HTTPS), drops MinIO and Mailpit, sets `restart: unless-stopped`,
  runs containers as non-root, and adds health checks.
- **Why a DB dispatcher instead of Celery ETA tasks:** long-ETA Celery tasks can be lost on a Redis flush
  or redelivered after the visibility timeout. Instead, Beat runs a dispatcher every 30 s (configurable)
  that atomically **claims** due rows and enqueues them. Redis is just a delivery mechanism: if it is
  wiped, nothing is lost.

### 4.3 Publishing engine

**Adapter interface** (`app/platforms/base.py`), shared by all platforms and the mock:

```python
class PlatformAdapter(Protocol):
    platform: Platform
    capabilities: Capabilities   # video, carousel, first_comment, native_schedule, limits...
    def authorization_url(self, state: str, pkce: PKCE, scopes: list[str]) -> str: ...
    def exchange_code(self, code: str, pkce: PKCE) -> TokenSet: ...
    def refresh(self, tokens: TokenSet) -> TokenSet: ...
    def account_info(self, tokens: TokenSet) -> AccountInfo: ...
    def preflight(self, ctx: PublishContext) -> Preflight: ...        # quota, creator_info, limits
    def upload(self, ctx: PublishContext, ckpt: Checkpointer) -> UploadResult: ...   # resumable
    def publish(self, ctx: PublishContext, ckpt: Checkpointer) -> PublishResult: ...
    def status(self, ctx: PublishContext) -> RemoteStatus: ...
    def verify(self, ctx: PublishContext) -> Verification: ...       # live? + permalink
    def delete(self, ctx: PublishContext) -> None: ...
    def post_comment(self, ctx: PublishContext, text: str) -> str | None: ...
    def fetch_metrics(self, ctx: MetricsContext) -> list[MetricSnapshot]: ...
```

All HTTP calls use `httpx`, so every platform is mocked the same way in tests (`respx`) and the
resumable-upload code paths stay under our control. Adapters raise **typed errors**, which drive the
retry policy:

| Error class | Examples | Action |
|---|---|---|
| `Transient` | 5xx, timeouts, connection resets | Exponential backoff with full jitter (30 s → 1 m → 2 m → … → 1 h); attempt count configurable |
| `RateLimited` / `QuotaExceeded` | 429, YouTube `quotaExceeded`, IG publishing limit, TikTok `spam_risk_too_many_posts` | **Defer to the next window** (state `deferred`, reason shown in the UI). Does not count as a failed attempt. |
| `AuthError` | revoked or expired token, missing scope | Account set to `needs_reauth`; its publications paused; alert sent; automatic resume after reconnect |
| `Permanent` | validation or policy rejection, media rejected | `failed`, into the dead-letter view with an alert; one-click retry after you fix the cause |
| `Unknown` | anything else | Treated as transient for N attempts, then `failed` |

**Publication state machine.** User-facing post statuses are exactly your six:
Draft → Approved → Scheduled → Publishing → Published | Failed. Each post has one **publication** per
target account, with extra internal sub-states shown as badges: `deferred`, `retry_wait`, `paused`,
`skipped`, `canceled`.

**No duplicates, no losses:**
1. `UNIQUE(post_id, social_account_id, generation)` prevents duplicate publications. Evergreen
   recycling increments `generation`.
2. **Claiming** is a compare-and-set update: `UPDATE … SET lease_owner, lease_expires_at WHERE id=? AND
   (lease expired) AND state IN (…)`, with a row-count check. This works on Postgres and SQLite.
   Postgres batches additionally use `FOR UPDATE SKIP LOCKED`.
3. **Checkpointed phases** are written to the DB *before and after* every external call: for example
   `upload_session_created(uri)` → `uploaded(remote_id)` → `publish_requested` → `published(remote_id)`
   → `verified(url)` → `comment_posted`. A resumed task continues from the last durable phase.
4. **Reconcile before repeating:** once a phase at or past `publish_requested` has been recorded, the
   engine never calls publish again until it has asked the platform what happened. YouTube: query the
   resumable session, which returns the finished video if the upload completed. Instagram: the
   container `status_code` reads `PUBLISHED` if publishing went through. TikTok: poll `publish_id`.
5. Celery runs with `acks_late`, `reject_on_worker_lost` and prefetch 1. A **reconciler** job every
   minute re-claims expired leases.
6. **Missed slots** (server was down): publish late if within a grace window (default 60 min).
   Otherwise move to the next open slot and alert. Nothing is silently dropped.
7. Every attempt is written to `publish_attempts` with request IDs, so the full history can be audited.
8. **Kill switch:** a global flag (env plus DB), checked by the dispatcher **and** immediately before
   every outbound publish call. Per-workspace and per-account pause work the same way.

**Pre-staging for on-time posting:** Instagram containers are created about 10 minutes before the slot,
and published exactly at the slot. YouTube can optionally upload early as `private` with `publishAt`,
and YouTube flips it public on time. TikTok direct posts publish on upload, so the upload starts at the slot.

### 4.4 Quota and limit tracker
- **Reserve, then call:** before an API call, reserve units in the matching bucket. A Postgres row lock
  keeps this correct, and a `quota_ledger` keeps it auditable. Reservations are committed on success and
  released on failure. If a bucket can't cover the call, the publication is `deferred` until the bucket
  resets (plus jitter).
- **Buckets come from config (`config/quotas.yaml`), not hard-coded**, because they change:
  - **YouTube:** quota belongs to the **Google Cloud project** and is shared by every channel connected
    through it. It resets at midnight Pacific. Google changed upload costs on 2025-12-04 (from about
    1,600 to about 100 units) and now documents a separate per-method bucket for `videos.insert`
    (default 100 calls/day) apart from the 10,000-unit shared pool. Defaults follow the current docs,
    are overridable, and **self-correct**: a `quotaExceeded` response marks the bucket exhausted until reset.
  - **Instagram:** a rolling 24 h limit per account, **read live** from
    `GET /{ig-user-id}/content_publishing_limit`. Meta's pages currently disagree (50 vs 100), so the
    value is never assumed. App-level usage headers trigger backoff at 80%.
  - **TikTok:** a per-creator rolling 24 h cap (TikTok says "typically around 15", shared across all apps
    the creator uses), learned from responses. Plus token-bucket rate limits (for example 6 init calls
    per minute per token).
- **Daily minimum and frequency warnings:** each account has a `daily_minimum` (default **3**) and a
  `warn_above` (default **5**). Days below the minimum are filled or flagged (section 3). Going above
  `warn_above` shows a warning and never blocks. Only the platforms' own hard limits ever delay a post.

### 4.5 Scheduling engine
- **Time:** stored in UTC (`timestamptz`). Slots and rules are stored as **local wall time plus an IANA
  zone**. Default zone `America/Los_Angeles`, overridable per workspace and per account.
- **DST handling:** a nonexistent local time (spring forward) moves to the next valid minute. An
  ambiguous time (fall back) uses the first occurrence. Both are covered by explicit tests for the 2027 transitions.
- **Queues:** a queue has a name, target accounts, weekly slots and a per-account offset (for example
  TikTok +0, IG +15 min, YouTube +30 min). Items have a position. Slot assignment is recomputed when
  items are reordered, added or removed, or when slots change.
  **Default template: 3 slots a day** from `wealth/PLAN.md` (weekdays 07:30/13:00/18:30, weekends 09:30/13:30/18:30).
- **Bulk:** upload 50+ items, choose a date range and mode: *fill slots*, or *spread evenly* with a
  minimum gap per account. Preview, then commit in one transaction.
- **Recurring:** RRULE presets (daily, weekdays, custom) or a cron expression. Each firing takes the
  next item from a chosen queue or the evergreen pool.
- **Controls:** post now, pause/resume, skip, cancel, reschedule by drag and drop (with optimistic
  concurrency through ETags), global kill switch.
- **Runway:** days the backlog can still meet the daily minimum = queued items ÷ max(slots per day, daily
  minimum). Alerts below the threshold (default 3 days); optional evergreen auto-fill.
- **Coverage check** (hourly): any account-day in the next 7 days below `daily_minimum` → fill from the
  backlog → evergreen (if on) → alert.

### 4.6 Media pipeline
- **Uploads:** the browser uploads straight to S3/R2 with **multipart upload (Uppy)**, which is
  resumable and doesn't pass through the API server. The API only signs the upload parts.
  MinIO stands in during development.
- **Imports:** from a URL (SSRF-guarded: no private IPs, content type checked, streamed to storage),
  Google Drive (Picker with `drive.file` for one-off picks; watch folder needs `drive.readonly`),
  Dropbox (**App Folder** access, the least privilege option), S3/R2 prefix, local folder, and **bundles**
  (a folder per post containing images or video plus an optional `caption.txt` and `meta.json`).
- **Validation:** `ffprobe` result checked against the profiles in `config/platform_specs.yaml`.
- **Auto-fix (ffmpeg):** scale and pad (blurred background) or crop to 1080×1920; H.264 High,
  yuv420p, constant frame rate within 23–60 fps; AAC 48 kHz stereo; bitrate caps; `+faststart`;
  two-pass `loudnorm` to −14 LUFS. Duration over a platform's maximum is **flagged, never silently cut**
  (an optional trim is offered). Each per-platform rendition is generated once and cached.
- **Carousels:** per-platform image renditions. TikTok photo posts use 1080×1920. The Instagram API
  only accepts images between 4:5 and 1.91:1, so your 9:16 slides get a 4:5 rendition (padded or
  smart-cropped). **On by default:** a carousel becomes a slideshow **video** for YouTube Shorts
  (timing per slide set by you, silent or with an audio file you supply), since YouTube's API has no
  image posts. This keeps carousel days from leaving YouTube below the minimum.
- **Thumbnails:** N candidate frames plus ffmpeg's `thumbnail` filter as the default pick; you can change it.
- **Duplicates:** SHA-256 of the original file flags exact duplicates per workspace. A perceptual hash may come later.
- **Optional extras:** watermark/logo overlay (your own logo, with position, opacity and scale), and
  subtitles with `faster-whisper` (small model by default, runs on CPU) burned in or uploaded as a caption track.
- **Sandboxing:** ffmpeg runs with protocol allow-list `file`, a timeout and resource limits, as non-root,
  in the `media` queue (concurrency matched to CPU cores).

### 4.7 Platform specifics (verified again at each platform's stage)

| | YouTube Shorts | Instagram Reels / carousels | TikTok video / photo |
|---|---|---|---|
| API | Data API v3 (+ Analytics API for watch time) | Instagram API with **Instagram Login** (no Facebook Page needed) | Content Posting API (Direct Post) + Display API |
| Scopes (least privilege, requested incrementally) | `youtube.upload`, `youtube.readonly`; `youtube.force-ssl` only if first comments are on; `yt-analytics.readonly` | `instagram_business_basic`, `instagram_business_content_publish`; `_manage_comments`, `_manage_insights` when those features are on | `user.info.basic`, `video.publish`; `video.upload` (inbox fallback), `video.list`, `user.info.stats` |
| Upload | Resumable upload protocol, chunked, resumes after interruption | Container from a signed `video_url`, or resumable upload to `rupload.facebook.com` → poll `status_code` → `media_publish` | `FILE_UPLOAD` in chunks (video). Photos require `PULL_FROM_URL` on a **verified domain** |
| Shorts / Reels rules | Vertical or square and ≤ 3 min = Short | Containers expire after 24 h; publishing limit read live | `creator_info` before each post: allowed privacy levels, max duration, disabled interactions |
| First comment | `commentThreads.insert` | `/{media-id}/comments` | Not supported by the API (KNOWN_LIMITS) |
| Verify | `videos.list` processing status + privacy → `youtube.com/shorts/{id}` | `permalink` field | Status `PUBLISH_COMPLETE` + post ID → URL |
| Tokens | Refresh token long-lived **only if the OAuth app is "In production"** (testing mode expires them after 7 days) | 60-day long-lived token, refreshed automatically | 24 h access token, 365-day refresh token |
| Approval gate | Projects created after July 2020 upload **private-only** until the API compliance audit passes | Advanced access requires app review. Accounts with a role on the app can post during development | Unaudited apps: **SELF_ONLY** posts, up to 5 posting users per 24 h, account must be private (`unaudited_client_can_only_post_to_private_accounts`) |

**TikTok compliance UI:** creator nickname and avatar; privacy chosen from live options with **no default**;
comment/duet/stitch toggles (greyed out when the creator has disabled them); commercial-content disclosure
("Your brand" / "Branded content", where branded content can't be private); AI-generated-content flag;
the required Music Usage Confirmation (and Branded Content Policy) consent text; a content preview. PostPilot
adds no watermark or branding of its own. When the app is unaudited, a banner explains the restriction and
offers **Inbox mode**: the video is uploaded as a draft and you finish posting in the TikTok app.

### 4.8 AI assistant (Anthropic API)
- Official `anthropic` Python SDK. `ANTHROPIC_API_KEY` in `.env`. `ANTHROPIC_MODEL` defaults to
  `claude-opus-5-5` and can be set to a cheaper model (for example `claude-sonnet-5-5` or `claude-haiku-5-5`).
- **Structured outputs** (`messages.parse` with a Pydantic schema) return a variant per platform:
  `{title, caption, hashtags[], first_comment, alt_text}`. The result is then **validated
  deterministically** against platform limits (characters, hashtag count, mentions). If it fails, it is
  regenerated once, then trimmed with a rule-based fallback.
- **Brand voice profile** per workspace: tone, audience, call to action, banned words, emoji policy,
  hashtag groups, and factual rules (for example your "never invent statistics"). It goes in a stable
  system prompt with **prompt caching**, so repeated generations are cheap.
- **Context:** `caption.txt`, filename, transcript (if subtitles are on) and 3–4 keyframes (vision).
- **Bulk:** 50+ items use the **Message Batches API** (half price, asynchronous). Single items call the API directly.
- Refusals are handled with server-side fallbacks.
- **The key is optional.** When I operate PostPilot through MCP, I write captions in the conversation
  (`write_captions`), so no API key is needed. The server-side AI only matters for fully unattended
  intake, for example a file landing in a watch folder at 3 a.m. With no key set, unattended items fall
  back to `caption.txt` or templates.

### 4.9 Security
- **Auth:** email and password hashed with argon2id; **TOTP 2FA** with recovery codes, required for
  Owners by default; server-side sessions in httpOnly, Secure, SameSite=Lax cookies; session rotation;
  CSRF double-submit token; login rate limiting with backoff; password reset by emailed one-time token.
- **Roles:** Owner (everything, including accounts, members and secrets), Editor (create, edit, schedule),
  Approver (approve or reject, plus view), Viewer (read-only). Enforced by a single permission map in the
  API and mirrored in the UI.
- **Encryption at rest:** OAuth tokens, webhook URLs and integration configs are encrypted with
  `MultiFernet` using a **key ring** from `TOKEN_ENCRYPTION_KEYS`, so keys can be rotated. Tokens are never
  returned by the API, and a redaction filter keeps them out of logs.
- **OAuth:** state plus PKCE, exact redirect URIs, incremental least-privilege scopes.
- **Inputs:** Pydantic validation everywhere; uploads checked by content sniffing; SSRF guard; randomized
  storage keys; short-TTL signed URLs.
- **Secrets only in `.env`**, loaded with pydantic-settings and gitignored. `gitleaks` runs in CI and a
  pre-commit hook. `.env.example` contains no real values.
- **Audit log:** append-only (a Postgres trigger blocks UPDATE and DELETE). Records actor, action, entity,
  before/after diff, IP and user agent.
- **Supply chain and runtime:** `pip-audit`, `npm audit`, `bandit`, pinned lockfiles; non-root containers;
  HSTS and CSP headers through Caddy and Next.js.
- **API:** per-IP and per-user rate limits (Redis); personal API tokens are hashed and scoped.

### 4.10 Observability and operations
- `structlog` JSON logs with `request_id`, `publication_id` and `account_id` attached throughout.
- `/health` (liveness) and `/health/ready` (DB, Redis, storage, worker and beat heartbeats).
  Optional Prometheus `/metrics`. Optional Sentry through `SENTRY_DSN`.
- An **autopilot health panel** shows the last dispatcher tick, worker heartbeats, queue depths, accounts
  needing attention, deferred posts with reasons, and runway per account.
- Optional heartbeat ping to an external uptime monitor, so you learn when the server itself is down.
- `scripts/backup.sh` (`pg_dump`, optional media sync, optional encryption) and `scripts/restore.sh`.
  Settings export/import as JSON covers workspaces, queues, slots, rules, templates and voice, **never tokens**.
- **Deployment:** one VPS (2 vCPU / 4 GB is plenty without Whisper) + domain + Caddy + R2.
  A public HTTPS domain is required anyway for OAuth redirects and TikTok domain verification.
  Cloudflare Tunnel is documented as an alternative.

---

## 5. Data model (SQLAlchemy + Alembic)

All tables have `id` (UUIDv7), `created_at` and `updated_at`. `ws` = `workspace_id` foreign key. Encrypted fields end in `_enc`.

| Table | Key columns |
|---|---|
| `users` | email (unique), password_hash, totp_secret_enc, totp_enabled, recovery_codes_hash[], is_active, last_login_at |
| `sessions` | user_id, token_hash, ip, user_agent, expires_at, revoked_at |
| `workspaces` | name, slug, timezone (default America/Los_Angeles), approval_required, kill_switch, guardrails JSON, brand_voice JSON |
| `memberships` | user_id, ws, role (owner/editor/approver/viewer); unique(user, ws) |
| `social_accounts` | ws, platform, external_id, handle, display_name, avatar_url, timezone (nullable override), status (active/needs_reauth/paused/disabled), mode (dry_run/live/inbox), access_token_enc, refresh_token_enc, access_expires_at, refresh_expires_at, scopes[], quota_scope_key, platform_meta JSON (IG user id, uploads playlist, TikTok creator_info cache, audit state), autopilot_settings JSON (TikTok privacy and toggles + consent timestamp), daily_minimum (default 3), warn_above (default 5); unique(platform, external_id, ws) |
| `media_assets` | ws, kind (video/image), status (uploading/uploaded/processing/ready/failed), storage_key, sha256 (indexed), size, duration_ms, width, height, fps, codecs, loudness_lufs, probe JSON, source (upload/url/gdrive/dropbox/s3/local/api), source_ref |
| `media_renditions` | asset_id, profile (yt_short/ig_reel/ig_carousel/tt_video/tt_photo/slideshow), storage_key, sha256, spec JSON, status; unique(asset, profile) |
| `thumbnails` | asset_id, time_ms, storage_key, selected |
| `posts` | ws, status (draft/approved/scheduled/publishing/published/failed, derived), kind (video/carousel), title_internal, tags[], campaign, evergreen_eligible, source, created_by, approved_by, approved_at, ai_generated, batch_id (groups a bulk or agent change so it can be undone) |
| `post_media` | post_id, asset_id, position |
| `post_variants` | post_id, platform, social_account_id (nullable, per-account override), title, caption, hashtags[], mentions[], first_comment, options JSON (YT category/madeForKids/tags; IG share_to_feed/cover/collaborators; TikTok privacy/toggles/disclosure/aigc) |
| `publications` | post_id, social_account_id, variant_id, generation, scheduled_at (UTC), state, sub_state, phase, checkpoint JSON, idempotency_key (unique), attempt_count, next_attempt_at, lease_owner, lease_expires_at, remote_id, remote_container_id, remote_url, published_at, verified_at, last_error_code, last_error_message, dry_run, queue_item_id; unique(post, account, generation); index(state, next_attempt_at) |
| `publish_attempts` | publication_id, attempt_no, started_at, finished_at, phase_reached, outcome, error_class, error_detail, http_status, platform_request_id |
| `queues` | ws, name, timezone, paused, offsets JSON {account_id: minutes} |
| `queue_targets` | queue_id, social_account_id |
| `queue_slots` | queue_id, weekday (0–6), local_time |
| `queue_items` | queue_id, post_id, position (fractional index), assigned_at |
| `recurring_rules` | ws, name, rrule or cron, timezone, source_queue_id or evergreen, targets, active, next_fire_at |
| `evergreen_rules` | ws, platforms[], metric, min_percentile, maturity_days, cooldown_days, max_recycles (nullable = unlimited), active |
| `caption_templates` / `hashtag_groups` | ws, name, body / tags[], platforms[] |
| `quota_buckets` / `quota_ledger` | scope_key, bucket, window_start, window_end, limit, used, reserved / bucket_id, publication_id, kind (reserve/commit/release), units |
| `metric_snapshots` | publication_id, captured_at, views, likes, comments, shares, saves, watch_time_s, avg_view_s, reach, raw JSON |
| `account_snapshots` | social_account_id, captured_at, followers |
| `watch_sources` | ws, type (dropbox/gdrive/s3/local), config_enc, target_queue_id, auto_approve, ai_captions, cursor, last_polled_at |
| `notification_channels` | ws, type (email/slack/discord/webhook), config_enc, events[] |
| `notifications` | ws, channel_id, event, payload JSON, sent_at, status |
| `api_tokens` | user_id, ws, name, kind (personal/agent), token_hash, scopes[], last_used_at, expires_at |
| `audit_log` | ws, actor_type (user/system/api/agent), actor_id, action, entity_type, entity_id, before JSON, after JSON, ip, user_agent, at (append-only) |
| `app_state` | key, value JSON (global kill switch, dispatcher heartbeat, schema version) |

No table has a row-count cap. Every list endpoint uses cursor pagination, and calendar queries are windowed and indexed.

---

## 6. API design (FastAPI, `/api/v1`)

**Conventions:** JSON over REST; generated OpenAPI → typed TypeScript client (`openapi-typescript`);
RFC 7807 error bodies; cursor pagination; `ETag`/`If-Match` on mutable resources (safe concurrent drag and drop);
`Idempotency-Key` header honored on create, publish-now and ingest; authentication by session cookie
(UI) or `Authorization: Bearer pp_…` scoped token (automation); per-route rate limits; role checks via a
`require(perm)` dependency.

| Group | Endpoints |
|---|---|
| Auth | `POST /auth/login`, `POST /auth/2fa/verify`, `POST /auth/logout`, `GET /auth/me`, `POST /auth/2fa/{setup,enable,disable}`, `POST /auth/password/{forgot,reset}`, `GET/DELETE /auth/sessions[/{id}]` |
| Workspaces | `GET/POST /workspaces`, `GET/PATCH/DELETE /workspaces/{id}`, `GET/POST/PATCH/DELETE /workspaces/{id}/members[/{uid}]`, `POST /workspaces/{id}/kill-switch` |
| Accounts | `GET /accounts`, `POST /accounts/connect/{platform}` → auth URL, `GET /oauth/{platform}/callback`, `PATCH /accounts/{id}` (tz, mode, pause, autopilot settings), `POST /accounts/{id}/refresh`, `GET /accounts/{id}/creator-info` (TikTok), `DELETE /accounts/{id}` |
| Media | `POST /media/uploads` (start multipart), `POST /media/uploads/{id}/parts`, `POST /media/uploads/{id}/complete`, `POST /media/import` (url/gdrive/dropbox), `GET /media`, `GET/PATCH/DELETE /media/{id}`, `GET /media/{id}/thumbnails`, `POST /media/{id}/subtitles`, `POST /media/{id}/reprocess` |
| Posts | `GET/POST /posts`, `GET/PATCH/DELETE /posts/{id}`, `POST /posts/{id}/{submit,approve,reject}`, `POST /posts/{id}/schedule` (targets: account + at/queue/offset), `POST /posts/{id}/publish-now`, `POST /posts/bulk` (create + spread, `dry_run=true` preview), `GET /posts/{id}/preview/{platform}` |
| Publications | `GET /publications?from&to&state&account` (calendar feed), `PATCH /publications/{id}` (reschedule), `POST /publications/{id}/{pause,resume,skip,cancel,retry}`, `GET /publications/{id}/attempts`, `GET /publications/dead-letter` |
| Queues | `GET/POST /queues`, `GET/PATCH/DELETE /queues/{id}`, `PUT /queues/{id}/slots`, `GET /queues/{id}/items`, `POST /queues/{id}/items`, `POST /queues/{id}/reorder`, `GET /queues/{id}/runway` |
| Rules | `GET/POST/PATCH/DELETE /recurring-rules[/{id}]`, `/evergreen-rules[/{id}]`, `/caption-templates[/{id}]`, `/hashtag-groups[/{id}]` |
| AI | `POST /ai/captions` (post or asset + platforms → variants), `POST /ai/captions/batch` |
| Analytics | `GET /analytics/overview`, `/analytics/posts`, `/analytics/best-times`, `/analytics/platforms`, `/analytics/export.csv` |
| Automation | `GET/POST/PATCH/DELETE /watch-sources[/{id}]`, `POST /watch-sources/{id}/poll`, `POST /ingest` (token auth; files or bundle), `GET/POST/DELETE /api-tokens`, outgoing webhooks via `/notification-channels` |
| Notifications | `GET/POST/PATCH/DELETE /notification-channels[/{id}]`, `POST /notification-channels/{id}/test` |
| Agent (MCP) | `/mcp` (Streamable HTTP; the tools in section 3.2; bearer agent token, plus OAuth 2.1 for claude.ai in stage 8) |
| System | `GET /health`, `GET /health/ready`, `GET /metrics`, `GET /system/status` (autopilot panel), `GET /audit-log`, `GET /settings/export`, `POST /settings/import`, `POST /system/kill-switch` (global, Owner) |

**CLI (`postpilot`, every command takes `--json`):** `status`, `schedule`, `create-owner`, `push <path> --queue <name>`, `import-folder <dir>`, `seed-demo`,
`dispatch-once`, `backup`, `restore`, `export-settings`, `import-settings`, `buffer-import`.

---

## 7. Frontend (Next.js App Router, TypeScript strict, Tailwind, shadcn/ui)

Libraries: TanStack Query, react-hook-form + zod, **FullCalendar** (MIT standard plugins only: daygrid,
timegrid, interaction), **dnd-kit** (queue reordering), **Uppy** (S3 multipart), Recharts through shadcn charts.
The browser only talks to the API through a same-origin `/api` rewrite, so cookies stay first-party.

Pages: **Login/2FA** · **Dashboard** (autopilot health, next 24 h, failures, runway) · **Calendar**
(month/week/day, drag to reschedule, filters by account and state) · **Queues** (slot editor, offsets,
drag-to-reorder list, runway) · **Library** (uploads, imports, duplicates, renditions, thumbnail picker) ·
**Composer** (one tab per platform with counters and live previews, AI button, templates and hashtag groups,
TikTok compliance panel, target accounts and times) · **Bulk scheduler** (drop 50+ files → preview spread → commit) ·
**Approvals** · **Analytics** · **Accounts** (connect, token health, mode, TikTok autopilot settings, audit
status banners) · **Automation** (watch sources, recurring/evergreen rules, brand voice, API tokens, webhooks) ·
**Notifications** · **Workspace settings** (members and roles, time zone, guardrails, kill switch, export/import) ·
**Audit log** · **Dead letter**. Dry-run is always visible as a badge.

---

## 8. Testing strategy

| Layer | Tooling | What it covers |
|---|---|---|
| Unit | pytest, time-machine, hypothesis | slot math, DST, offsets, bulk spread, runway, state machine transitions, quota reservations, error classification, caption validators |
| Property | hypothesis | the scheduler never double-books an account slot; reorders keep every item; each publication has exactly one terminal outcome |
| Adapter contract | pytest + **respx** with recorded fixture payloads based on the docs | every adapter method, every documented error code, resumable upload interruption and resume, Instagram container states, TikTok status states, unaudited detection |
| **Crash safety** | parametrized tests | inject a crash at **every checkpoint boundary**, re-run the task, and assert exactly one remote publish call and a final state of published |
| Integration | pytest against **Postgres + Redis** (CI services), Celery eager and real-worker modes | dispatcher claims under concurrency (N workers, no double claim), reconciler, quota deferral to the next window, auth loss → pause → resume |
| Media | ffmpeg on generated test clips | each auto-fix path, loudness target, rejections, carousel renditions |
| Frontend unit | Vitest + Testing Library | counters, compliance panel rules (no default privacy), forms |
| E2E | **Playwright** against the dry-run stack | login + 2FA; upload → compose → schedule → calendar drag → dry-run publish → published with URL; queue reorder; bulk spread; approval flow |
| Load (stage 9) | Locust + synthetic seed | 1,000 accounts × 100 queued items; dispatcher tick latency; calendar API p95 |
| Agent interface | pytest against the MCP server in-process | tool schemas stable; **response size budgets** (for example `status` < 2 KB); preview == commit result; idempotent retries; scope enforcement; batch undo |
| Security (stage 9) | bandit, pip-audit, npm audit, gitleaks, `/security-review` | plus manual review of the authentication, OAuth, SSRF and upload paths |

Targets: ≥ 85% backend line coverage, 100% of state-machine transitions, CI green before every stage commit.
**No test ever calls a real platform.** Real-credential smoke scripts (`make smoke-youtube`, etc.) are run by
hand, in dry-run or `SELF_ONLY`/private mode.

---

## 9. Milestones (your build order, with exit criteria)

Each stage: explore → plan → implement → test → fix → commit → summary. The next stage starts only on green.

| # | Stage | Scope | Exit criteria |
|---|---|---|---|
| 1 | **Foundation** | `CLAUDE.md`, `DECISIONS.md`, `.env.example`; compose (postgres, redis, minio, mailpit, api, worker, beat, web); settings and crypto key ring; core models and the first Alembic migration; auth (password, TOTP, sessions, CSRF, rate limits); workspaces, memberships and the permission map; audit log; `/health`, `/health/ready`; structlog; mock adapter; Next.js shell with login and 2FA; CI (ruff, mypy, pytest with PG/Redis, eslint, tsc, vitest, gitleaks) | `docker compose up` shows every service healthy; `postpilot create-owner` → log in with 2FA in the UI; audit entries are written; CI green |
| 2 | **YouTube Shorts end to end** | OAuth framework and token vault (refresh, expiry tracking); YouTube adapter (resumable upload, publish, status, verify, delete, first comment); generic publish engine (state machine, checkpoints, attempts, reconcile); basic upload to storage; minimal composer with counters; **Post now** in dry-run and live mode; **MCP server and `--json` CLI** (first tools: `status`, `list_accounts`, `add_content`, `change_post`); `SETUP.md` and `KNOWN_LIMITS.md` YouTube sections | respx contract suite passes, including interrupted-upload resume; crash-at-every-checkpoint test passes; Post now in dry-run gives Published with a URL in the UI; **from a Claude session, I can post a dry-run Short through MCP**; `make smoke-youtube` ready for your credentials |
| 3 | **Scheduler, queue, calendar, retries, quotas** | dispatcher, reconciler, leases; queues, slots and offsets; recurring rules; bulk spread; calendar (month/week/day DnD) and queue reorder UI; pause, skip, cancel, kill switch; backoff, dead letter and one-click retry; quota tracker with YouTube buckets; missed-slot policy; **3/day default template, daily-minimum coverage check**, runway and frequency warnings; time zones and DST; failure emails; MCP `schedule` (with preview), `get_schedule`, `set_queue`, batch undo | property tests and DST tests pass; concurrency test (N workers, 0 double claims); quota-exhausted test defers to the next PT midnight; Playwright: schedule → drag → dry-run publish; **one MCP call fills a week at 3/day on all three platforms, and a short day is flagged** |
| 4 | **Media pipeline** | Uppy multipart (resumable); URL, Drive, Dropbox, S3 and local imports; **watch folders**; bundle and `caption.txt` import; `postpilot push`; ffprobe validation; per-platform auto-fix and renditions; loudness; thumbnails; duplicate detection; watermark; optional Whisper subtitles; carousel → slideshow Short (on by default for YouTube); `add_content` takes bundles, URLs and Drive/Dropbox links | every fixture clip passes or is fixed; this repo's `slides/day-01/` imports as a carousel **and** a YouTube slideshow; a watch folder picks up a new file and it reaches a queue slot in dry-run with no clicks |
| 5 | **Instagram Reels and carousels** | Instagram Login OAuth and 60-day refresh; container create/poll/publish; resumable upload or `video_url`; carousels (4:5 renditions); first comment; live publishing-limit tracking; pre-staged containers; setup and limits docs | contract suite covers every container status (FINISHED/ERROR/EXPIRED/PUBLISHED) and every limit response; crash tests pass; smoke script ready |
| 6 | **TikTok** | Login Kit OAuth with refresh; `creator_info` preflight; compliance UI and per-account autopilot settings; chunked FILE_UPLOAD; status polling; photo posts through PULL_FROM_URL on a verified domain; unaudited detection with guidance; inbox (draft) mode; setup and limits docs | contract suite covers every documented error (including unaudited and spam-risk); the UI has no default privacy (unit and e2e tested); a changed creator option holds the post and alerts |
| 7 | **Analytics** | metric sync schedule (+1h/+24h/+7d/+30d/weekly); account snapshots; dashboard (top posts, best days and times heatmap, platform comparison, trends); CSV export; weekly summary email; best-time suggestions; **evergreen recycling** and runway auto-fill; MCP `analytics` | aggregation tests on seeded data; best-time needs ≥ 20 posts with mature metrics, otherwise "not enough data"; evergreen respects cooldown and generation uniqueness |
| 8 | **AI, notifications, team roles** | Anthropic captions (structured outputs, prompt caching, batches, brand voice, keyframes and transcript); autopilot caption step; templates and hashtag groups; Slack, Discord, email and signed webhooks for every event; full approval workflow and role UI; workspace management; MCP `write_captions` (`auto`), `find`, `audit`, OAuth 2.1 so claude.ai can add PostPilot as a connector; `SKILL.md` for Claude sessions | AI path tested with a mocked SDK (validators, limit enforcement, fallback); permission matrix test covers every route × role; each notification channel has a test-send |
| 9 | **Hardening and docs** | security review and fixes (including agent token scopes and MCP auth); Locust load test with report; backup and restore scripts tested by a round trip; settings export/import; Buffer importer (API or CSV); demo seed; prod compose with Caddy; final `SETUP.md`, `KNOWN_LIMITS.md`, `USER_GUIDE.md` | restore on a clean stack reproduces the data; load targets met (dispatcher tick < 1 s for 1,000 due items; calendar p95 < 300 ms); no high-severity findings open |

**Start early, outside the code:** the platform reviews take weeks. Once stage 2 lands, I'll point you to the
`SETUP.md` steps for the **YouTube API audit** and **TikTok Content Posting audit**, so they run while stages 3–6 are built.

---

## 10. Risks and mitigations

| # | Risk | Impact | Mitigation |
|---|---|---|---|
| R1 | Platform gates: TikTok audit, YouTube API audit, Meta app review | Until approved, TikTok and new YouTube projects post **private only** | Clear detection and banners; dry-run, private and inbox modes keep everything testable; step-by-step `SETUP.md`; apply early |
| R2 | TikTok auditors may want per-post settings rather than account-level autopilot settings | Audit rejection, or a less hands-off TikTok flow | Compliant composer always available; autopilot settings need explicit consent and are checked again before each post; fallback toggle "confirm each TikTok post" or inbox mode |
| R3 | API, quota or metric changes (YouTube upload cost changed Dec 2025; Meta docs disagree on 50 vs 100; IG metric names changed in 2025) | Wrong deferrals or broken sync | Limits read live where an API exposes them; costs in config; self-correction from error responses; pinned Graph API version; contract fixtures updated per stage |
| R4 | Token expiry or revocation (Google testing mode = 7-day refresh tokens) | Silent posting stops | `SETUP.md` has you set the Google app to Production; automatic refresh; expiry alerts at 7 days and 1 day; pause and auto-resume |
| R5 | Duplicate posts from crashes or retries | Spam signals, embarrassment | Checkpoints, idempotency keys, reconcile before repeating, crash-at-every-checkpoint tests |
| R6 | Lost posts (Redis flush, worker death, downtime) | Missed content | DB is the source of truth; dispatcher catches up on boot; missed-slot policy; external heartbeat monitor |
| R7 | Reposting (evergreen) seen as unoriginal or duplicate content | Lower reach | Opt-in per platform, cooldowns, warnings; we do **not** alter media to dodge detection |
| R8 | Platforms must fetch media from public URLs (IG `video_url`, TikTok photos) | Fetch failures | Long-enough signed-URL TTL; R2 custom domain verified with TikTok; video falls back to direct resumable upload |
| R9 | Self-hosting needs to be up 24/7 with HTTPS | Missed slots | Prod compose with restart policies and Caddy; Cloudflare Tunnel option; health panel and alerts |
| R10 | ffmpeg or Whisper overload a small VPS | Slow processing | Separate `media` queue with low concurrency; Whisper optional, small model, GPU optional; renditions cached |
| R11 | Scope is very large | Long timeline | Strict stage gates; every stage is usable on its own; extras (perceptual hash, slideshow, Whisper) are optional |
| R12 | AI cost or bad captions | Spend, off-brand posts | Model configurable; caching and batches; deterministic validators; brand rules; optional approval for AI captions |
| R13 | SQLite and Postgres behave differently | Bugs only seen in production | Dialect-neutral compare-and-set claims; integration tests always run on Postgres in CI |
| R14 | An agent (me) makes a wrong bulk change | Bad schedule | Preview before commit; `batch_id` undo; scoped tokens; `confirm: true` for destructive actions; audit trail; kill switch stays with you |
| R15 | 3/day on 3 platforms needs about 21 new pieces a week per brand | Days below the minimum | Bulk slide import, automatic slideshow for YouTube, evergreen fill, runway alerts a few days ahead |

---

## 11. Defaults I'll use unless you say otherwise

| # | Decision | Default |
|---|---|---|
| D1 | Where the code lives | `postpilot/` in this repo; the existing slide tools are untouched; root `CLAUDE.md` |
| D2 | Photo carousels | **In scope:** Instagram carousels (stage 5) and TikTok photo posts (stage 6), plus the bundle importer for your slide folders and automatic carousel → slideshow for YouTube (stage 4) |
| D3 | Autopilot defaults | auto-approve on, AI captions on (when a key is set), media auto-fix on, evergreen off, slot auto-tuning off, everything dry-run until you switch an account to live |
| D4 | Instagram API flavor | Instagram API with Instagram Login (no Facebook Page needed) |
| D5 | Hosting | VPS + Docker Compose + Caddy + Cloudflare R2 (MinIO in dev) |
| D6 | AI model | `claude-opus-5-5` through `ANTHROPIC_MODEL` (switch to Sonnet or Haiku to cut cost) |
| D7 | Buffer migration | importer in stage 9 (Buffer API, CSV fallback) |
| D8 | Tenancy | one install, unlimited workspaces and users, no billing |
| D9 | Dispatcher cadence and missed-slot grace | 30 s tick; 60 min grace |
| D10 | Posting volume | minimum **3/day per platform per account** (filled or flagged); warning above 5/day; no PostPilot maximum |
| D11 | Primary operator | **Claude**, through MCP + JSON CLI + skill file; agent token scopes: content, schedule, analytics; web UI for checking and visual edits |

---

## 12. Sources checked for this plan
- YouTube quota costs and the Dec 2025 change: [quota calculator](https://developers.google.com/youtube/v3/determine_quota_cost), [revision history](https://developers.google.com/youtube/v3/revision_history), [videos.insert](https://developers.google.com/youtube/v3/docs/videos/insert), [audits](https://developers.google.com/youtube/data/guides/quota_and_compliance_audits)
- YouTube per-channel 24 h upload cap: [common uploading errors](https://support.google.com/youtubecreatorstudio/answer/10383400?hl=en)
- Instagram: [content publishing](https://developers.facebook.com/docs/instagram-platform/content-publishing/), [publishing limit](https://developers.facebook.com/docs/instagram-platform/instagram-graph-api/reference/ig-user/content_publishing_limit), [IG user media](https://developers.facebook.com/docs/instagram-platform/instagram-graph-api/reference/ig-user/media), [resumable uploads](https://developers.facebook.com/documentation/instagram-platform/content-publishing/resumable-uploads)
- TikTok: [Direct Post reference](https://developers.tiktok.com/doc/content-posting-api-reference-direct-post), [photo post reference](https://developers.tiktok.com/doc/content-posting-api-reference-photo-post), [content sharing guidelines](https://developers.tiktok.com/doc/content-sharing-guidelines), [get started](https://developers.tiktok.com/docs/en/content-posting-api-get-started)

Exact limits are checked again against live docs at the start of each platform stage and recorded in `KNOWN_LIMITS.md`.

---

**Approval requested.** Reply "approved" to start Stage 1, or tell me what to change (scope, defaults in section 11, order).
