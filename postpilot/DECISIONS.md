# Decisions

Short records of choices made while building PostPilot: what, why, and what would change it.
Newest at the bottom of each section. Defaults D1–D11 are in `PLAN.md` §11 and apply unless
changed here.

## Product

- **Approved plan, autonomous build (2026-12-04).** The owner approved PLAN.md and asked for the
  whole build without check-ins ("never ask me again unless very risky"). Each stage is committed and
  pushed when its tests pass.
- **Agent token scopes default to full access (`["*"]`).** Changes D11 (which proposed
  content/schedule/analytics only). The owner wants Claude to run everything. Scopes are still
  intersected with the creating user's role, tokens can be narrowed at creation, and every agent
  action is audited with actor type `agent`. Revisit if more than one human uses the install.
- **Minimum 3 posts/day per platform per account; no PostPilot maximum.** Warn above 5/day
  (spam-signal risk), and let platform limits (YouTube quota, Instagram's live
  `content_publishing_limit`, TikTok's per-creator cap) defer posts to the next window.

## Backend

- **DB is the source of truth for schedules; no Celery ETA tasks.** A beat-driven dispatcher
  claims due rows with compare-and-set (and `FOR UPDATE SKIP LOCKED` on Postgres). ETA tasks are
  lost on broker flushes and can't be edited or listed reliably.
- **Checkpointed publish state machine + idempotency keys.** Every remote side effect saves a
  checkpoint so a crash resumes or reconciles instead of re-posting.
- **Audit log is append-only twice over:** an ORM `before_flush` guard and a Postgres trigger.
  `audit_log.workspace_id` has no foreign key, so deleting a workspace never needs to rewrite audit
  rows.
- **UUIDv7 primary keys** (time-ordered, index-friendly, safe to expose).
- **Server-side sessions, not JWTs.** httpOnly `pp_session` cookie + CSRF double-submit
  (`pp_csrf` cookie echoed in `X-CSRF-Token`). Sessions can be listed and revoked.
- **Owners must enable TOTP 2FA** (`REQUIRE_2FA_FOR_OWNERS=true`). TOTP codes cannot be replayed
  (last accepted step is stored); recovery codes are hashed and single-use.
- **Tokens at rest use MultiFernet** with a key ring (`TOKEN_ENCRYPTION_KEYS`): first key
  encrypts, all decrypt; `postpilot rotate-keys` re-encrypts. Outside prod a dev key is derived from
  `SECRET_KEY` so first runs work; prod refuses to start without real keys.
- **Bearer tokens** look like `pp_<prefix>_<secret>`; only a SHA-256 hash is stored.
- **Errors are RFC 7807 problem+json** with a machine `code` and a human `hint`, so agents can act
  on them without parsing prose.
- **`CORS_ORIGINS` accepts a comma list or JSON list** (`NoDecode`), because people write both.
- **Demo accounts instead of failing without credentials.** "Connect" with no platform keys in
  `.env` creates a demo account bound to the mock adapter, so the whole flow works on day one.
  Demo accounts can never go live. In `POSTPILOT_MODE=live` a missing key is an error instead.
- **New real accounts start in dry-run.** Going live takes two deliberate switches (account mode
  and `POSTPILOT_MODE`); a publication is real only when both are live and the account isn't a demo.
- **Follow-up runner for verify and first comment.** A crash after the platform accepted the post
  used to lose the verify/comment steps. `needs_followup` marks them, and the dispatcher re-runs
  them (max 10 tries) without touching the publish itself.
- **YouTube resumable uploads reconcile by querying the session** (`Content-Range: bytes */N`)
  before re-sending. A 404/410 session starts a fresh upload, and only from the `session_created`
  checkpoint, never after an id was returned.
- **MCP over Streamable HTTP at `/mcp`, stateless JSON.** Mounted as a Starlette route in the API
  process behind a bearer-token ASGI wrapper (same `pp_` tokens as the REST API), so there is one
  thing to deploy and one auth system. Tools are task-shaped (`status`, `add_content`,
  `write_captions`, `change_post`, ...). They return compact JSON with 10-character short ids, and
  errors come back as `{error, detail, hint}`.
- **One operations layer (`app/agent/ops.py`) for MCP and CLI.** Both call the same functions, so
  the agent sees identical behaviour, permissions and audit rows either way. The CLI acts as a
  workspace member (`--as`, default: first owner) and can publish in-process (`--inline`) when no
  worker is running.
- **`postpilot smoke youtube` is read-only by default.** `--upload` uploads a private clip,
  verifies it, and deletes it. It never runs against demo accounts.

- **Scheduling: weekly slot templates per queue, offsets per platform.** Default queue: weekdays
  07:30/13:00/18:30, weekends 09:30/13:30/18:30, in the workspace time zone, with TikTok +0,
  Instagram +15, YouTube +30 minutes, so the 3/day minimum is met out of the box and platforms
  never post in the same minute. Offsets can be set per platform or per account.
- **DST: wall-clock times are kept.** A slot inside the spring-forward gap moves to the first valid
  minute (02:30 → 03:00); an ambiguous fall-back time uses the first occurrence. Property-tested
  across 8 zones.
- **Preview, then commit in one transaction with a `batch_id`.** Planning is pure, so a preview
  and its commit produce the same times. Undo cancels the batch's publications that haven't
  started; published ones are kept and reported.
- **Queued vs pinned publications.** Queue placements are recomputed when items are reordered or
  removed (only rows not yet started and more than 2 minutes out). A manual reschedule (drag in
  the calendar, `reschedule` action) pins the publication so recomputes leave it alone.
- **Optimistic concurrency on reschedule.** `PATCH /publications/{id}` needs `If-Match` with the
  ETag (`"<updated_at ms>"`); a stale edit gets 412 `edit_conflict`.
- **Daily minimum is a coverage target, not a cap.** Hourly `schedule.coverage` counts planned +
  published per account per local day for the next 7 days, fills short days from the backlog
  (approved posts never scheduled to that account), then emails owners about days still short
  and runway under 3 days. Alerts are deduped for 24 h and audited (`alert.*`).
- **Frequency warnings never block.** Above `warn_above` (default 5/day) PostPilot warns; the
  platforms' own limits decide the maximum.
- **Missed slots:** queued posts more than 60 minutes late (e.g. the server was down) move to the
  next free slot; posts pinned to an exact time still go out, marked "posted late".
- **Quotas are reserved before publishing and settled after.** Buckets per platform scope (for
  YouTube, the Google Cloud project; window is the Pacific day). A full bucket or a
  `quotaExceeded` answer defers the post to the window reset without counting an attempt.
  Dry-run skips quotas.
- **Media: one video rendition serves every platform.** The render target (1080×1920 H.264
  High, CFR 23–60 fps, AAC 48 kHz stereo, ≤12 Mbps, +faststart, −14 LUFS) is inside YouTube's,
  Instagram's and TikTok's rules, so a video is rendered once, not three times. Images get
  per-platform renditions (Instagram 4:5, TikTok 9:16). Rules live in
  `app/media/platform_specs.yaml`.
- **Renditions are cached by a hash of every input** (source SHA-256, render spec, loudness,
  watermark, slide timing; `renditions.VERSION` bumps all). They're made by the `media.prepare`
  task for posts due within 6 hours and, failing that, just before publishing, *before* the
  publish lease is claimed so a long render can never outlive the lease.
- **Never cut silently.** Too long / too short / too many slides are reported (`media-check`,
  `cant_post_to` in `add_content`, the scheduler's `skipped`) and fail with `media_invalid`;
  everything else is fixed automatically. Output length is always the source length (`-t`):
  ffmpeg's `apad` + `-shortest` inside `filter_complex` never ends, which we hit in testing.
- **Carousels become slideshow Shorts on YouTube** (on by default, 3 s per slide with a short
  fade, silent unless a soundtrack is given in the bundle or settings).
- **The file's bytes decide its type**, not the client's Content-Type (magic-number sniffing).
- **ffmpeg sandbox:** `-protocol_whitelist file` on every input, a wall-clock timeout, CPU-time
  and output-size rlimits, `nice 10`, non-root container user, `media` Celery queue.
- **URL import pins the checked IP.** Every hop (max 5 redirects) is resolved and refused if any
  address is private/loopback/link-local/reserved; the request then goes to that exact IP with
  the original Host header and SNI, so DNS rebinding can't swap the target. Drive/Dropbox share
  links are rewritten to direct downloads.
- **Watch folders are DB-tracked** (`watched_files`: folder, name, size+mtime fingerprint), so a
  file is imported once and a changed file is imported again. A file must be unchanged for
  `WATCH_SETTLE_S` (or a bundle can contain `.ready`); `*.part`/`*.crdownload` are skipped.
- **Browser uploads use a small built-in multipart client** (`src/lib/multipart.ts`) instead of
  Uppy: presigned part URLs, 4 parallel parts with retries, resume via `list_parts` and
  localStorage. Same protocol Uppy's S3 plugin uses, three fewer dependencies.
- **Instagram uses "Instagram API with Instagram Login"** (graph.instagram.com), not the Facebook
  Login flavour: no Facebook Page to link, one OAuth hop, and it covers Reels, images, carousels,
  comments and insights. Business/Creator accounts only (an API rule).
- **Instagram's posting limit is read live** (`content_publishing_limit`) in preflight instead of
  hard-coding 50/24 h, and a used-up limit is a deferral (`RateLimitedError`), never a failure.
- **Instagram checkpoints:** `children` (per carousel item) → `container_created` →
  `publish_requested` → `published`. A container can be published once, so recovery asks the
  container's `status_code`; `PUBLISHED` means "find the media by caption and time", never
  "publish again". Expired containers (24 h) are recreated; `ERROR` is permanent.
- **Per-adapter token refresh margin.** Google tokens refresh 5 minutes before expiry; Instagram's
  60-day tokens refresh with 10 days left, and `system.refresh_tokens` (every 6 h) renews tokens of
  accounts that aren't posting.
- **Instagram videos: URL when public, upload otherwise.** Video containers use `video_url` when
  the storage URL is public (S3/R2), else `upload_type=resumable` to rupload.facebook.com with the
  local file. Images have no upload option, so they need public storage.
- **TikTok settings live on the account, chosen by the user.** TikTok's Direct Post guidelines
  forbid defaults for privacy and interactions. Since posts go out unattended from a queue, the user
  picks them once per account in a form that shows the live `creator_info` (privacy options,
  disabled interactions) with the commercial-content disclosure and Music Usage consent; a post's
  own `options` override them. No choice → `tiktok_settings_required`, never a silent default.
- **TikTok checks `creator_info` before each post** (privacy option still offered, max length) and
  maps `spam_risk_too_many_posts` / `reached_active_user_cap` / `rate_limit_exceeded` to
  deferrals.
- **TikTok videos upload from the server in chunks** (FILE_UPLOAD) by default, so no verified
  domain is needed. Resume asks TikTok for `uploaded_bytes` before sending anything, and an upload
  that finished is never re-initialised, so a crash between the last chunk and the checkpoint can't
  post twice. A stale upload URL (>55 min) with an incomplete upload starts a fresh init; the old
  one can't publish because it never completed.
- **TikTok remote id:** the `publish_id` until moderation exposes the public video id; verification
  then swaps in the public id and URL (`Verification.raw["remote_id"]`).
- **Background token refresh renews only what would die:** long-lived access tokens inside their
  adapter's margin (Instagram) and refresh tokens within 30 days of expiry (TikTok's rotate). Short
  access tokens are refreshed on demand before a post.
- **Metrics are read at +1h, +24h, +7d, +30d, then weekly until 180 days** (`analytics.sync`
  every 10 min). Each reading is a `post_metrics` row; the latest also lives on the publication
  for fast reports. Dry-run posts get simulated numbers flagged `simulated`; reports drop them as
  soon as real numbers exist for the period, and the UI labels simulated data.
- **Best times use relative performance:** each post's views divided by its account's median, so a
  big account doesn't drown out a small one. Only posts at least a week old count, and it needs 20
  of them (otherwise "not enough data"). Slot auto-tuning stays off; suggestions only.
- **Evergreen is opt-in and conservative:** off by default; rules pick the top N% of an account's
  mature posts; cooldown at least 7 days (default 60), default max 3 reposts; a repost is a new
  `generation` so the unique key keeps it exactly-once; media is never altered. Backlog content
  always goes first; evergreen only fills what's still short. Percentile = rank / (n - 1).
- **Weekly summary email** goes out Monday after 08:00 workspace time, once per ISO week
  (`analytics_settings.weekly_summary`, default on).
- **CSV export escapes leading `= + - @`** so titles can't run as spreadsheet formulas.
- **AI captions use Claude through the official Anthropic SDK** (`messages.parse` with a Pydantic
  schema = structured outputs; effort `low`; model from `ANTHROPIC_MODEL`, default
  `claude-opus-5-5`). The system prompt is frozen text + the brand voice, cached with
  `cache_control`. Our own validators clamp every limit afterwards. Autopilot captions posts that
  arrive with no text at all, once (`posts.ai_status`); posts with any text are left alone.
  Keyframes (10/50/90%) or the first 4 slides are sent as images; no audio transcript yet.
- **Notifications fan out from `alerts.alert`**, so every alert reaches Slack/Discord/email/webhook
  channels without callers changing; plus `post_published` (live only) and `post_needs_approval`.
  Delivery is a Celery task with backoff retries; webhook targets are resolved and pinned to a
  public IP at send time (same SSRF guard as URL import). Webhooks are signed
  `t=<unix>,v1=HMAC-SHA256(secret, "<t>.<body>")`, Stripe-style.
- **OAuth 2.1 for claude.ai** reuses agent tokens: an OAuth access token *is* a 1-hour agent
  token with the user's role, so permissions and audit need nothing new. Public clients only,
  PKCE S256 required, codes single-use (10 min), refresh tokens rotate and reuse revokes the grant.
  Only owners can approve a connector (`tokens:manage`).
- **Approvals:** `approval_required` makes new posts wait; reject sends a post back with a reason
  and cancels anything scheduled for it. A permission-matrix test checks every guarded route for
  every role.
- **Calendar reads columns, not ORM rows** (found by the load test): full rows decoded JSON and
  decrypted account tokens per item, and labels lazy-loaded variants (N+1). Coverage counts all
  accounts with one query. A test pins the calendar's query count.
- **Backups are pg_dump custom format + a sha256 manifest**; restore refuses a damaged backup.
  `.env` is deliberately not in the backup (it holds the encryption keys).
- **Buffer migration reads Buffer's REST API or any CSV** with loose header matching; posts for
  other networks are skipped with a reason, never posted "everywhere". Future Buffer times are
  kept; the rest goes to the backlog for queue slots.
- **Settings export/import merges by name** and never deletes; account-specific ids and webhook
  URLs are left out so a file is safe to share.
- **Production: Caddy in front** (automatic HTTPS), API/MCP/OAuth paths routed straight to the API
  with streaming on, everything else to the web app; MinIO served on its own media domain so
  Instagram/TikTok can fetch presigned URLs.
- **Home server profile** (`deploy/docker-compose.home.yml`): Tailscale Funnel for free HTTPS on
  a residential connection, local storage instead of MinIO (saves RAM; signed `/api/v1/files`
  links have no Host-dependent signature to break behind the tunnel), worker concurrency 2,
  `veryfast` x264 preset, Postgres/Redis memory capped, and media retention on (30 days).
- **Media retention** is off by default; when on, it deletes only files of posts whose every
  publication finished more than N days ago, never shared media still needed, never evergreen
  posts or any post of a workspace with evergreen fill on. Purged assets can't be reused.

## Frontend

- **Next.js 16.5 with `cacheComponents` and `partialPrefetching`.** All authenticated pages are
  client components behind `AppShell` (the API is the only auth authority). The shell always
  renders its children (hidden until the session is confirmed) so Next's instant-navigation
  validation can render every segment.
- **The browser only talks to its own origin.** Next rewrites `/api`, `/health` and `/mcp` to the
  API (`API_INTERNAL_URL`, resolved at build time), so cookies stay first-party and no CORS is
  needed in production.
- **Tailwind v4 via `@tailwindcss/turbopack`**, system fonts (no Google Fonts fetch at build).
- **Calendar uses native HTML5 drag and drop** (no DnD library). Dropping on another day keeps the
  local time of day; time math goes through `src/lib/time.ts` (`zonedToUtc`, same DST rules as
  the backend). Pages that read the clock while rendering sit inside `<Suspense>`
  (`cacheComponents` prerendering).

## Infra and tooling

- **Docker Hub rate limits in this build environment:** images were pulled from
  `mirror.gcr.io/library/*` / `public.ecr.aws/docker/library/*` and re-tagged locally. Compose files
  keep the standard names (`postgres:16-alpine`, `redis:7-alpine`, ...).
- **uv for Python dependencies** (`backend/uv.lock`), npm for the frontend (`package-lock.json`).
- **E2E tests run the real API on SQLite** (fresh DB per run, owner bootstrapped from env) plus
  `next dev`; TOTP codes are computed in the test.
