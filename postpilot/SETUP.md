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

## Move from Buffer

**Settings → Move from Buffer**: upload Buffer's CSV export (or any sheet with Text, Media URL,
Scheduled At and Profile columns), or paste a Buffer access token. **Preview** shows what can
come over; **Import** downloads the media, keeps future Buffer times, and puts the rest into your
queue. Profiles for other networks (X, LinkedIn, ...) are listed as skipped. CLI:
`postpilot import-buffer --csv export.csv` (preview) then `--go`.

To clone a setup into another workspace or server: **Settings → Export settings**, then **Import**
there (queues, slots, rules, templates, brand voice; no posts or secrets).

## Production (HTTPS on your own server)

1. A Linux server with Docker, ports 80/443 open, and two DNS names pointing at it, e.g.
   `pp.example.com` (app) and `media.example.com` (public media for Instagram/TikTok).
2. `.env` (start from `.env.example`):
   ```
   DOMAIN=pp.example.com
   MEDIA_DOMAIN=media.example.com
   POSTGRES_PASSWORD=<long random>
   S3_ACCESS_KEY_ID=<random>  S3_SECRET_ACCESS_KEY=<long random>
   SECRET_KEY=...  TOKEN_ENCRYPTION_KEYS=...   # postpilot gen-key
   SMTP_HOST=...  SMTP_USER=...  SMTP_PASSWORD=...  SMTP_FROM=...
   STORAGE_BACKEND=s3
   ```
3. `make prod-up` (= `docker compose -f docker-compose.yml -f deploy/docker-compose.prod.yml up -d`).
   Caddy gets certificates automatically. Then create the owner:
   `docker compose exec api postpilot create-owner` (it asks for email and password).
4. Platform redirect URIs become `https://pp.example.com/api/v1/oauth/<platform>/callback`.

Want to look around first? `make seed-demo` adds demo accounts, sample clips and a queued week
(all dry-run).

## Run it on an old laptop (free)

A spare computer that stays plugged in works well, even a small one (tested target: Celeron
N3060, 4 GB RAM, 32 GB eMMC). It gets a free public HTTPS address from **Tailscale Funnel**: no
domain, no router changes.

1. **Install Ubuntu Server 24.04, or Lubuntu 24.04 if you prefer a point-and-click installer** (wipes the machine). On another computer, write the ISO to a
   USB stick with balenaEtcher or Rufus; boot the laptop from it (Lenovo: F12 or Fn+F12 at power
   on; disable Secure Boot in the BIOS if the stick won't boot). Choose "Ubuntu Server
   (minimized)", use the whole disk, enable "Install OpenSSH server", connect Wi-Fi or Ethernet.
2. Log in and get PostPilot:
   ```
   git clone -b claude/postpilot-auto-poster-sa6bv5 https://github.com/animationsstudio2026-maker/drhome-slides.git
   cd drhome-slides/postpilot
   bash deploy/home-setup.sh
   ```
   It adds swap, keeps the laptop on with the lid closed, installs Docker and Tailscale (you log
   in once), creates `.env` with fresh secrets, builds and starts PostPilot (20-40 minutes the
   first time) and publishes it at `https://<machine>.<tailnet>.ts.net`.
3. `sudo docker compose exec api postpilot create-owner`, then open the address and log in.

Differences from a server: media lives on the local disk (signed links), video renders use a
faster preset, two jobs run at a time, and **files of posts finished more than 30 days ago are
deleted** to keep the disk free (`MEDIA_RETENTION_DAYS`; posts, links and stats stay). Backups
cover the database; the media volume isn't backed up. Platform redirect URIs use the ts.net
address: `https://<machine>.<tailnet>.ts.net/api/v1/oauth/<platform>/callback`.

## Google Drive -> PostPilot (hands-free)

If another tool or chat saves finished posts in a Google Drive folder (`<name>.mp4` + `<name>.txt`
side by side), PostPilot can pick them up automatically. Captions may use per-platform sections:
`TIKTOK CAPTION:`, `INSTAGRAM CAPTION:`, `YOUTUBE TITLE:`, `YOUTUBE DESCRIPTION:` (each platform
gets its own text, hashtags included), or the plain `Title:` / caption / `#tags` format.

1. **On the laptop:** `sudo apt install -y rclone`.
2. **Make a service account (a robot login that never expires).** In Google Cloud, in your
   PostPilot project: enable the **Google Drive API** (APIs & Services -> Library), then
   **IAM & Admin -> Service accounts -> Create service account** (name `drive-reader`, no roles),
   open it -> **Keys -> Add key -> Create new key -> JSON**. A file downloads.
3. **Share the Drive folder with it:** copy the service account's email
   (`drive-reader@<project>.iam.gserviceaccount.com`), open the Drive folder -> Share -> add that
   email as **Viewer**.
4. **Put the key on the laptop:** open the downloaded JSON in Notepad, copy everything, then on the
   laptop run `nano ~/drive-sa.json`, paste, save (Ctrl+O, Enter, Ctrl+X), and `chmod 600 ~/drive-sa.json`.
5. **Create the remote** (`<FOLDER_ID>` is the long id at the end of the folder's Drive URL):
   `rclone config create gdrive drive scope=drive.readonly service_account_file=$HOME/drive-sa.json root_folder_id=<FOLDER_ID>`
6. **Test it:** `rclone lsf gdrive:` lists the files; `DRIVE_FOLDER= deploy/drive-sync.sh` copies recent
   ones to `inbox/`.
7. **Add the watch folder once:** `sudo docker compose exec api postpilot watch add /data/inbox`.
8. **Run it every 5 minutes:** `crontab -e` and add
   `*/5 * * * * cd /home/duckarmy5678/drhome-slides/postpilot && DRIVE_FOLDER= deploy/drive-sync.sh`.

Nothing in Drive is changed or moved (read-only). Only files from the last 3 days are copied, and a
file is never imported twice. If an older tool also posts from this folder, turn its posting off
before PostPilot goes live, or every video posts twice.

## Self-heal (home server)

If the worker or beat stops ticking (it can hang after a database hiccup on a small machine),
`deploy/watchdog.sh` notices through `/health/ready` and restarts just those two containers (at most
once every 10 minutes; it never touches the database). Install it once, in root's crontab so it can
run docker:

```
(sudo crontab -l 2>/dev/null; echo '*/5 * * * * cd /home/duckarmy5678/drhome-slides/postpilot && deploy/watchdog.sh >> /var/log/postpilot-watchdog.log 2>&1') | sudo crontab -
```

Check it with `sudo crontab -l` and `sudo tail /var/log/postpilot-watchdog.log` (a line appears only
when it restarted something).

## Backups

`make backup` writes `backups/postpilot-<time>/` with the database (`pg_dump` custom format), a
checksum manifest and, with local storage, the media. Run it daily (cron:
`0 3 * * * cd /srv/postpilot && make backup`) and copy `backups/` off the server. With S3/R2/MinIO,
turn on bucket versioning or replication for the media.

**Keep `.env` safe separately**: without `TOKEN_ENCRYPTION_KEYS` the platform tokens in a backup
can't be decrypted (you would reconnect the accounts).

Restore: `make restore DIR=backups/postpilot-<time>`. It checks the checksums, stops the
writers, replaces the database and starts them again. The round trip is tested in CI
(`tests/test_backup.py`).

## Troubleshooting

| Symptom | Fix |
|---|---|
| `redirect_uri_mismatch` from Google | The URI in step 4 must match `PUBLIC_BASE_URL` exactly (scheme, host, port). |
| Account shows **needs_reauth** | The refresh token was revoked or expired (Testing mode expires it after 7 days). Click **Reconnect**. Its paused posts resume on their own. |
| Post is **deferred** with `quotaExceeded` | The project's daily quota is used up; it retries after midnight Pacific. |
| Post is **deferred** with `uploadLimitExceeded` | The channel's own 24 h upload cap; it retries in 24 h. |
| Nothing publishes | Check **Dashboard → health**: `worker` and `beat` must be running (`make logs`). |
