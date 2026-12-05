# Known limits

PostPilot sets **no caps of its own**: workspaces, accounts, posts and queues are unlimited. The
limits below are the platforms' own. PostPilot tracks and respects them. When it hits one, the post
is **deferred** to the next allowed window rather than forced through.

Your goal is **3 posts per day per account** on each platform. That is well inside every maximum
below.

| Platform | Maximum per account per day (platform rule) | Notes |
|---|---|---|
| YouTube Shorts | ~100 uploads/day **per Google Cloud project** (shared by all channels on it), plus YouTube's own per-channel cap | Public uploads need the free API audit; before that, uploads are private |
| Instagram | ~50 posts per rolling 24 h (read live from the API) | Carousel = 1 post; needs a Business/Creator account |
| TikTok | ~15 posts/day per creator (TikTok's cap, shared with every app) | "Only me" until TikTok audits your app; Inbox mode posts publicly with one tap |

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

## Instagram (Reels, image posts, carousels)

- **Professional accounts only.** The Instagram API publishes to Business and Creator accounts.
  Switching a personal account is free (Instagram app → Settings → Account type). No Facebook Page
  is needed: PostPilot uses *Instagram API with Instagram Login*.
- **Posting limit:** Instagram allows a fixed number of API posts per account per moving 24 hours
  (50 at the time of writing; a carousel counts as one). PostPilot reads the live number from
  `content_publishing_limit` before every post and **defers** when it is used up. It never tries
  to get around it. **Maximum per day: about 50 per account**, far above the 3/day minimum.
- **Images must be at a public URL.** Instagram downloads images itself (it has no image upload).
  With local storage on `localhost`, image posts and carousels fail with
  `instagram_needs_public_media`; use S3/R2 (`STORAGE_BACKEND=s3`) or a public `PUBLIC_BASE_URL`.
  Videos without a public URL are sent by resumable upload instead, so Reels work either way.
- **No delete through the API.** Delete posts in the Instagram app.
- **No native scheduling.** PostPilot publishes at the slot time itself.
- **Caption:** at most 2,200 characters, 30 hashtags and 20 @mentions (checked before posting).
- **Carousels:** 2–10 items, images and videos mixed. Containers expire after 24 h; PostPilot
  recreates an expired one.
- **Tokens last 60 days** and have no refresh token. PostPilot renews them when they have under 10
  days left, both before posting and in a background job every 6 hours, so a quiet account
  doesn't lose access. A revoked token pauses the account until you reconnect it.
- **Insights** (views, reach, saves, shares) need `instagram_business_manage_insights`; without it
  only likes and comments are collected.
- **API version** is pinned by `INSTAGRAM_API_VERSION` (default `v25.0`). Meta retires versions
  about two years after release; bump it when they announce a deprecation.

## TikTok

- **Private until TikTok audits your app.** Apps that haven't passed TikTok's Direct Post audit can
  only post as **Only me**, and only 5 accounts per day can post through them. Your own account is
  one, so this is fine for you; apply for the audit (free) when you want public posts. Until then,
  **Inbox mode** is the alternative: PostPilot uploads the video as a draft to your TikTok inbox and
  you tap Post in the app (one tap per post, but posts are public).
- **Daily cap:** TikTok limits API posts per creator account per day (about **15**; the number is
  TikTok's and shared by every app posting to the account). PostPilot defers the post 4 hours when
  TikTok says the cap is reached, and never retries around it. **Maximum per day: about 15**, well
  above the 3/day minimum.
- **Your choices are required.** TikTok forbids default privacy settings: choose who can view,
  whether comments/Duet/Stitch are allowed, commercial-content disclosure, and agree to TikTok's
  Music Usage Confirmation (Accounts → TikTok settings). Without them live posts fail with
  `tiktok_settings_required`. Inbox drafts don't need them; you choose in the app.
- **Photo posts and URL video uploads pull from a verified domain.** Photo posts (up to 35) need
  public media storage on a domain verified in the TikTok developer portal. Videos are uploaded in
  chunks from the server, so they work everywhere.
- **No delete and no comments through the API.** First comments are skipped on TikTok.
- **Moderation delay.** A post can take minutes to become public; PostPilot keeps checking and
  fills in the link when TikTok publishes the video id. "Only me" posts have no public link.
- **Tokens:** access tokens last 24 h and are refreshed before posting; refresh tokens last a year
  and rotate on every refresh. A background job renews one that is near its end.
- **Metrics** (views, likes, comments, shares) need the `video.list` scope.

## Analytics

- Numbers come from each platform's API and lag the apps: YouTube's public counters update in
  batches, Instagram insights need `instagram_business_manage_insights`, TikTok needs `video.list`
  (and `user.info.stats` for followers). Without those scopes only some fields fill in.
- YouTube watch time needs the YouTube Analytics API, which isn't wired yet; views, likes and
  comments are.
- Best-time suggestions need 20 posts at least a week old per filter.

## AI captions

- Claude sees keyframes and slides, not the audio: there is no transcript step yet (Whisper is
  not built in). Put the gist in the title or tags, or give `instructions`.
- Captions are generated one post at a time (no Message Batches); fine for tens of posts a day.
- Without `ANTHROPIC_API_KEY` there are no server-side AI captions; Claude via MCP still works.

## PostPilot itself

- **Dry-run by default.** Nothing posts for real until both the account and `POSTPILOT_MODE` are
  live.
- **Exactly-once posting.** Each step is checkpointed and reconciled with the platform before
  repeating, so a crash or retry never posts twice. Reconciliation can't fix one case: the platform
  accepted an upload but never returned its id. YouTube's resumable upload returns the id in the
  final response, so PostPilot queries the upload session to recover it. On Instagram a container
  can be published only once and reports `PUBLISHED` afterwards, so a retry asks the container and
  finds the new post in the account's recent media instead of publishing again.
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
