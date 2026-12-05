# Known limits

PostPilot sets **no caps of its own**: workspaces, accounts, posts and queues are unlimited. The
limits below are the platforms' own. PostPilot tracks and respects them. When it hits one, the post
is **deferred** to the next allowed window rather than forced through.

Your goal is **3 posts per day per account** on each platform. That is well inside every maximum
below.

## YouTube Shorts

| Limit | Value | What PostPilot does |
|---|---|---|
| API quota per Google Cloud project | 10,000 units/day. Uploads have a separate bucket of **about 100 uploads/day**, shared by every channel connected through the project. You can request more with the audit form. | Defers to the reset at **midnight Pacific**. A deferral doesn't count as a failed attempt. |
| Per-channel upload cap | YouTube doesn't publish the number. It applies across web, mobile and API and shows up as `uploadLimitExceeded`. | Defers by 24 h. |
| Shorts length | ≤ 3 minutes, vertical or square | Rejects longer clips unless you set `allow_long` (posted as a regular video). Warns on landscape. |
| Title | 100 characters; `<` and `>` aren't allowed | Validated in the composer; angle brackets are replaced. |
| Description | 5,000 bytes | Validated. |
| Hashtags | More than 15 makes YouTube ignore all of them | Warning. |
| Unverified API project | Uploads are **locked private** until the project passes the YouTube API Services audit | Detected after upload; the post is flagged "locked private". |
| Consent screen in *Testing* | Refresh tokens expire after 7 days | Account goes to `needs_reauth`, posts pause, and they resume when you reconnect. Set the consent screen to *In production* (SETUP.md). |
| First comment | Needs the `youtube.force-ssl` scope | Skipped with a warning if the scope wasn't granted. |
| Scheduled publish time | The API can set `publishAt` only on private videos | By default PostPilot uploads at the slot time. The `publish_at` option uses YouTube's own scheduling instead (it uploads early as private). |

**Maximum per day:** whatever your project quota allows (default ~100 uploads/day across all your
channels) and whatever YouTube's per-channel cap allows. In practice that's well above 3/day per
channel.

## Instagram, TikTok

Added with their stages.

## PostPilot itself

- **Dry-run by default.** Nothing posts for real until both the account and `POSTPILOT_MODE` are
  live.
- **Exactly-once posting.** Each step is checkpointed and reconciled with the platform before
  repeating, so a crash or retry never posts twice. Reconciliation can't fix one case: the platform
  accepted an upload but never returned its id. YouTube's resumable upload returns the id in the
  final response, so PostPilot queries the upload session to recover it.
- **Media storage.** Local disk in dev. S3, R2 or MinIO arrive with the media stage. Instagram and
  TikTok pull media by URL, so they need public object storage.
- **Scheduling precision.** The dispatcher runs every 30 s, so a post goes out within about a
  minute of its slot. If PostPilot was down, queued posts more than an hour late move to the next
  slot, and exact-time posts go out late and are marked so.
- **Daily minimum depends on content.** PostPilot fills slots from your backlog, but it can't
  invent posts: with an empty backlog a day stays short and you get an email (and `status` /
  `get_schedule` show it to Claude).
- **URL import** (`add_content` with `url`) arrives with the media stage. Until then, upload or use
  server paths under `IMPORT_ROOTS`.
