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

## Frontend

- **Next.js 16.5 with `cacheComponents` and `partialPrefetching`.** All authenticated pages are
  client components behind `AppShell` (the API is the only auth authority). The shell always
  renders its children (hidden until the session is confirmed) so Next's instant-navigation
  validation can render every segment.
- **The browser only talks to its own origin.** Next rewrites `/api`, `/health` and `/mcp` to the
  API (`API_INTERNAL_URL`, resolved at build time), so cookies stay first-party and no CORS is
  needed in production.
- **Tailwind v4 via `@tailwindcss/turbopack`**, system fonts (no Google Fonts fetch at build).

## Infra and tooling

- **Docker Hub rate limits in this build environment:** images were pulled from
  `mirror.gcr.io/library/*` / `public.ecr.aws/docker/library/*` and re-tagged locally. Compose files
  keep the standard names (`postgres:16-alpine`, `redis:7-alpine`, ...).
- **uv for Python dependencies** (`backend/uv.lock`), npm for the frontend (`package-lock.json`).
- **E2E tests run the real API on SQLite** (fresh DB per run, owner bootstrapped from env) plus
  `next dev`; TOTP codes are computed in the test.
