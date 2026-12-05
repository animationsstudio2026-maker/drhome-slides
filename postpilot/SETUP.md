# Setting up PostPilot

PostPilot runs in **dry-run** until you choose otherwise: every part works, nothing is posted for
real, and published links look like `dryrun://youtube/...`. Set up in this order:

1. Run it locally in dry-run (10 minutes).
2. Connect Claude (MCP or CLI).
3. Add real platform credentials, one platform at a time.
4. Switch the account, then the server, to live.

Secrets go **only in `.env`** (git-ignored). Never commit them.

---

## 1. Run it (dry-run)

Requirements: Docker with Compose v2. Without Docker you need Python 3.12, `uv`, Node 22 and ffmpeg
(see `CLAUDE.md` for the dev commands).

```bash
cd postpilot
cp .env.example .env
```

Edit `.env` and set:

| Key | How |
|---|---|
| `SECRET_KEY` | `python -c "import secrets;print(secrets.token_urlsafe(48))"` |
| `TOKEN_ENCRYPTION_KEYS` | `python -c "from cryptography.fernet import Fernet;print(Fernet.generate_key().decode())"` |
| `OWNER_EMAIL`, `OWNER_PASSWORD` | your sign-in (the first owner is created on start) |

```bash
docker compose up --build -d      # or: make up
```

Open http://localhost:3000, sign in and set up 2FA (any authenticator app). Then:

- **Accounts** → *Add demo* on YouTube (demo accounts simulate posting).
- **Compose** → upload a vertical clip, write the title, click **Post now**.
- **Posts** shows the result with a `dryrun://` link; **Audit log** shows every step.
- **Add demo** on Instagram and TikTok too, then in **Compose** use **Add to queue**. The default
  queue posts 3 times a day per platform; **Calendar** shows the week (drag a post to move it),
  **Queue** edits the time slots and shows how many days of content you have lined up.

Services: web `:3000`, API `:8000` (docs at `/docs`), Mailpit `:8025` (emails), MinIO console `:9001`.

### Hands-free intake (watch folder)

Put files in `postpilot/inbox/` on the host (mounted at `/data/inbox`), then add the folder once
in **Settings → Watch folders** (`/data/inbox`) or with
`docker compose exec api postpilot watch add /data/inbox`. Every minute PostPilot imports:

- a video file → one post (text from a `<same name>.txt` beside it, if present);
- a folder → one post: a video, or images as a carousel, with `caption.txt` (caption, hashtags on
  the last line, optional first line `Title: ...`) and optional `meta.json`
  (`title`, `caption`, `hashtags`, `platforms`, `slide_seconds`, per-platform overrides) and an
  audio file (slideshow soundtrack for YouTube).

New posts go straight into the queue. This repo's `slides/day-01/` is a valid bundle.

## 2. Connect Claude

Create a full-access agent token (shown once): **Settings → API & agent tokens → Create token**, or

```bash
make agent-token EMAIL=you@example.com
```

**MCP (recommended).** The server is at `{PUBLIC_BASE_URL}/mcp` (Streamable HTTP, bearer token):

```bash
claude mcp add --transport http postpilot http://localhost:8000/mcp \
  --header "Authorization: Bearer pp_xxxxxxxx_..."
```

Then ask things like "what's posting today?" or "post ~/clips/day1.mp4 to YouTube now with the
title 'Day 1'". Tools: `status`, `list_accounts`, `add_content`, `write_captions`, `change_post`,
`get_post` (more arrive with the scheduler).

**CLI.** Inside the API container (or `backend/.venv/bin/postpilot` locally), every command takes
`--json`:

```bash
docker compose exec api postpilot --json status
docker compose cp clip.mp4 api:/tmp/clip.mp4
docker compose exec api postpilot --json push /tmp/clip.mp4 --title "Day 1" --caption "..." --post-now
docker compose exec api postpilot --json post-now <post-id>
```

## 3. YouTube Shorts

You need a Google Cloud project with the YouTube Data API v3 and an OAuth client. It is free.

1. **Project.** Go to https://console.cloud.google.com/, create a project (e.g. "PostPilot").
2. **API.** *APIs & Services → Library* → enable **YouTube Data API v3**.
3. **Consent screen.** *Google Auth Platform* (or *APIs & Services → OAuth consent screen*):
   - User type **External**. App name, support email, developer email.
   - Scopes: `youtube.upload`, `youtube.readonly`, and `youtube.force-ssl` if you want first
     comments.
   - **Audience → Publishing status: In production.** While it is in *Testing*, Google expires
     refresh tokens after **7 days** and you would have to reconnect every week. For your own
     channels you don't need Google's app verification. You will see an "unverified app" screen
     when connecting; click *Advanced → Go to PostPilot*.
4. **Client.** *Clients → Create client → Web application*. Add this **Authorized redirect URI**,
   exactly:
   ```
   {PUBLIC_BASE_URL}/api/v1/oauth/youtube/callback
   ```
   Locally that is `http://localhost:8000/api/v1/oauth/youtube/callback`. On a server it is
   `https://your-domain/api/v1/oauth/youtube/callback`.
5. **Keys.** Copy the client ID and secret into `.env`:
   ```
   GOOGLE_CLIENT_ID=....apps.googleusercontent.com
   GOOGLE_CLIENT_SECRET=...
   ```
   Restart: `docker compose up -d`.
6. **Connect.** **Accounts → YouTube → Connect**, pick the channel's Google account and allow access.
   The account arrives in **dry-run**.
7. **Check it.** `make smoke-youtube` refreshes the token and reads the channel (read-only).
   `make smoke-youtube CLIP=/tmp/test.mp4` (after `docker compose cp test.mp4 api:/tmp/`) also uploads that clip as **private**, verifies it, and
   deletes it.
8. **Public uploads need Google's audit.** Videos uploaded through an API project that hasn't
   passed the *YouTube API Services audit* are locked to **private**. PostPilot detects this and
   flags the post ("locked private"). Apply with the *YouTube API Services – Audit and Quota
   Extension Form*. It's free and usually takes a few weeks. Until then, posts land as private
   and you can make them public in YouTube Studio. See `KNOWN_LIMITS.md`.

## 4. Going live

Two switches, both deliberate:

1. Per account: **Accounts → Mode → Live** (demo accounts can't go live).
2. Server: `POSTPILOT_MODE=live` in `.env`, then `docker compose up -d`.

A post goes out for real only when **both** are live. The **kill switch** (Settings) halts every
publish immediately. Queued posts wait and nothing is lost.

## Instagram

PostPilot uses **Instagram API with Instagram Login**: no Facebook Page needed. The account must be
**Business or Creator** (Instagram app → Settings → Account type and tools → Switch to professional
account; free).

1. **App.** Go to https://developers.facebook.com/apps → *Create app* → use case **Manage messaging
   & content on Instagram** (type *Business*).
2. **Instagram product.** In the app: *Instagram → API setup with Instagram login*.
   - Note the **Instagram app ID** and **Instagram app secret** (not the Facebook app ID).
   - *Set up Instagram business login* → **Redirect URL**, exactly:
     ```
     {PUBLIC_BASE_URL}/api/v1/oauth/instagram/callback
     ```
     Meta only accepts `https://` redirect URLs. Locally, put PostPilot behind a tunnel (for example
     `cloudflared tunnel --url http://localhost:8000`) and set `PUBLIC_BASE_URL` to the tunnel URL.
3. **Roles.** While the app is in *Development* mode only people with a role on the app can connect.
   *App roles → Roles → Add people → Instagram tester*, then accept the invite in the Instagram app
   (Settings → Website permissions → Tester invites). For your own accounts that is all you need;
   App Review is only required to let other people's accounts connect.
4. **Keys** in `.env`:
   ```
   INSTAGRAM_APP_ID=...
   INSTAGRAM_APP_SECRET=...
   ```
   Then `docker compose up -d`.
5. **Media must be reachable by Instagram.** Instagram downloads images from a URL. Use S3/R2
   (`STORAGE_BACKEND=s3`, see Media storage) or run PostPilot at a public `PUBLIC_BASE_URL`. Reels
   work without it (they go up by resumable upload). `INSTAGRAM_UPLOAD_MODE=auto|url|resumable`
   overrides the choice for videos.
6. **Connect.** **Accounts → Instagram → Connect** and allow access. Tick *first comment* to also
   request `instagram_business_manage_comments`. The account arrives in **dry-run**; switch it to
   live as in "Going live".

## TikTok

1. **Developer account and app.** https://developers.tiktok.com/ → *Manage apps → Connect an app*.
   Fill in the app name, icon, category, description, terms and privacy URLs (your PostPilot URL is
   fine).
2. **Products:** add **Login Kit** and **Content Posting API**. In Content Posting API turn on
   **Direct Post**.
3. **Scopes:** `user.info.basic`, `user.info.profile`, `video.publish`, `video.upload`, and
   `video.list` if you want views and likes.
4. **Redirect URI** (Login Kit → Web), exactly:
   ```
   {PUBLIC_BASE_URL}/api/v1/oauth/tiktok/callback
   ```
   TikTok requires `https`; locally use a tunnel as for Instagram.
5. **Keys** in `.env`, then `docker compose up -d`:
   ```
   TIKTOK_CLIENT_KEY=...
   TIKTOK_CLIENT_SECRET=...
   ```
6. **Sandbox / review.** Add your TikTok account as a *target user* in the app's Sandbox, or submit
   the app for review. Until TikTok audits the app for Direct Post, posts are **Only me**; see
   `KNOWN_LIMITS.md` for Inbox mode, which posts publicly with one tap in the app.
7. **Connect.** **Accounts → TikTok → Connect**. Then open **TikTok settings** on the account,
   pick who can view your posts, the interaction switches and the disclosure, and agree to the
   Music Usage Confirmation. PostPilot posts only after this.
8. **Photo posts (optional).** TikTok pulls photos by URL from a verified domain: verify your media
   domain (for example your R2 custom domain) under *URL properties* in the developer portal and use
   S3/R2 storage. `TIKTOK_VIDEO_SOURCE=url` makes videos go by URL too; the default uploads them.

## AI captions (optional)

1. Get an API key at https://console.anthropic.com/ → *API keys*.
2. In `.env`: `ANTHROPIC_API_KEY=sk-ant-...` (and optionally `ANTHROPIC_MODEL`). Restart.
3. **Settings → AI captions and brand voice**: describe the brand, audience and tone. With
   *Autopilot* on, posts that arrive with no caption (watch folder, bulk imports) get one within a
   couple of minutes. In Compose, **Write with AI** fills the caption fields for you to edit.

Without a key, Claude can still write captions for you through MCP (`write_captions`).

## Notifications

**Settings → Notifications → Add channel**: Slack (incoming webhook URL), Discord (webhook URL),
email, or your own HTTPS webhook (you get a signing secret; verify `X-PostPilot-Signature`).
Pick events or leave them empty for all, then **Send test**. Workspace owners also get alert
emails as before.

## Use PostPilot from claude.ai

claude.ai → Settings → Connectors → **Add custom connector** → URL `https://your-domain/mcp`.
claude.ai registers itself and opens PostPilot's consent page; sign in as an owner and click
**Allow**. PostPilot must be reachable over HTTPS from the internet for this (Caddy in
`deploy/` does that). For Claude Desktop or Claude Code, an agent token (Settings → API tokens)
works without OAuth. Copy `skills/postpilot/SKILL.md` into `~/.claude/skills/postpilot/` so
Claude knows the workflows.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `redirect_uri_mismatch` from Google | The URI in step 4 must match `PUBLIC_BASE_URL` exactly (scheme, host, port). |
| Account shows **needs_reauth** | The refresh token was revoked or expired (Testing mode expires it after 7 days). Click **Reconnect**. Its paused posts resume on their own. |
| Post is **deferred** with `quotaExceeded` | The project's daily quota is used up; it retries after midnight Pacific. |
| Post is **deferred** with `uploadLimitExceeded` | The channel's own 24 h upload cap; it retries in 24 h. |
| Nothing publishes | Check **Dashboard → health**: `worker` and `beat` must be running (`make logs`). |
