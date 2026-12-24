# PostPilot — notes for Claude

Self-hosted auto poster for YouTube Shorts, Instagram Reels/carousels and TikTok.
Official APIs only. The full design is in `PLAN.md`; decisions and defaults are in `DECISIONS.md`.
Users read `USER_GUIDE.md` (daily use), `SETUP.md` (install, keys, production, backups) and
`KNOWN_LIMITS.md` (platform maximums).

## Hard rules
- Never commit secrets. Secrets live only in `.env` (git-ignored). Never edit `.env`; change
  `.env.example` and tell the user what to set.
- Plan before touching more than 2 files: write the plan in your reply (or PLAN.md), then edit.
- Official platform APIs only. Never evade rate limits, quotas or spam detection; never fake
  engagement. When a limit is hit, defer to the next window — never retry around it.
- Dry-run by default (`POSTPILOT_MODE=dry_run`). Nothing posts for real until the user switches to
  live and connects real accounts. Tests never hit real platform APIs (mock adapters + respx).
- No duplicate or lost posts: every publish goes through the checkpointed state machine with an
  idempotency key. Reconcile with the platform before repeating any step.
- Every state change writes an audit-log row (`app/services/audit.py`). The audit log is append-only.

## Stack
- Backend: Python 3.12, FastAPI, SQLAlchemy 2, Alembic, Postgres (SQLite in dev/tests),
  Celery + Redis + beat, structlog, argon2, pyotp, cryptography (MultiFernet).
- Frontend: Next.js 16 (App Router, `cacheComponents`), React 19, TypeScript, Tailwind v4,
  TanStack Query, shadcn-style components in `src/components/ui`.
- Media: S3/R2/MinIO with signed URLs, ffmpeg. Infra: Docker Compose, GitHub Actions.

## Layout
```
backend/app/
  core/        config, crypto, security, logging, errors (RFC 7807), ratelimit, time
  db/          Base, UTCDateTime, EncryptedText, models/, session
  services/    business logic (auth, workspaces, tokens, audit, system, ...)
  api/         deps.py (auth, CSRF, workspace, require(perm)), schemas.py, routes/
  media/       platform_specs.yaml, validation rules, ffmpeg (sandboxed) and image renditions
  storage/     local disk or S3/R2/MinIO (presigned URLs, multipart)
  platforms/   base.py (adapter Protocol + typed errors), mock.py, registry.py, <platform>.py
  workers/     celery_app.py, tasks/
  agent/       ops.py (task-shaped operations) + mcp_server.py (MCP at /mcp)
  services/    ... analytics, evergreen, ai (Claude captions), notify, library, oauth_provider
  cli.py       `postpilot` Typer CLI (`--json` everywhere)
backend/alembic/versions/   migrations (autogenerate, then review)
backend/loadtest/           bench.py (1,000 accounts x 100 items) + locustfile.py; report in LOAD_TEST.md
deploy/                     prod compose + Caddyfile (HTTPS), backup.sh / restore.sh (tested round trip)
skills/postpilot/SKILL.md   how a Claude session operates PostPilot
frontend/src/app/(auth)     login, 2FA setup, password reset
frontend/src/app/(app)      authenticated pages (AppShell guard)
frontend/e2e/               Playwright specs (start API on SQLite + next dev)
```

## Commands
Backend (from `backend/`; venv at `.venv`, created with `uv sync --extra dev`):
```
.venv/bin/pytest -q                       # tests (SQLite)
TEST_DATABASE_URL=postgresql+psycopg://... .venv/bin/pytest -q   # same tests on Postgres
.venv/bin/ruff check . && .venv/bin/ruff format --check .
.venv/bin/mypy app
.venv/bin/alembic revision --autogenerate -m "msg"   # then review the file
.venv/bin/alembic upgrade head
.venv/bin/uvicorn app.main:app --reload   # API on :8000, docs at /docs
.venv/bin/celery -A app.workers.celery_app worker -l info
.venv/bin/celery -A app.workers.celery_app beat -l info
.venv/bin/postpilot --json config          # CLI
```
Frontend (from `frontend/`):
```
npm run dev            # :3000, proxies /api /health /mcp to API_INTERNAL_URL (default :8000)
npm run lint && npm run typecheck && npm test
npm run test:e2e       # Playwright; boots its own API (SQLite) on :8010 and web on :3010
npm run build
```
Whole stack: `cp .env.example .env && docker compose up --build`.

## Conventions
- IDs are UUIDv7 (`app.core.ids.uuid7`). Datetimes are timezone-aware UTC in the DB
  (`UTCDateTime`); convert to the workspace time zone only at the edges.
- Tokens/secrets at rest use `EncryptedText` (MultiFernet, `TOKEN_ENCRYPTION_KEYS`).
- Errors: raise `Problem(status, code, detail, hint=...)`; clients get problem+json with a
  machine `code` and a human `hint`. Never leak stack traces or secrets.
- Permissions: `Depends(require(Perm.X))`; roles Owner/Editor/Approver/Viewer; API and agent
  tokens carry scopes intersected with the user's role (`app/permissions.py`).
- Platform code: adapters implement `PlatformAdapter`; raise `TransientError`,
  `RateLimitedError(retry_at=...)`, `AuthError` or `PermanentError` — the engine decides retries.
  Call `save(phase, data)` after each remote side effect so a crash can resume.
- New tables need an Alembic migration; keep `alembic check` clean.
- Frontend: client components fetch through `src/lib/api.ts` (adds CSRF + workspace headers).
  Pages using `useSearchParams` need a `<Suspense>` boundary (cacheComponents).
- Tests: every bug fix gets a test. Mock platforms with `MockAdapter` scenarios or respx.
- Python: ruff (line length 100), mypy strict-ish on `app/`. TS: eslint + tsc clean.

## Operating PostPilot as an agent
- The full playbook is `skills/postpilot/SKILL.md` (copy it into `~/.claude/skills/` to use it in
  any Claude session).
- Prefer the MCP server (`/mcp`, bearer agent token) or `postpilot --json ...` over raw HTTP.
- Writes are preview-then-commit; bulk changes return a `batch_id` you can undo.
- Limits are enforced server-side; a `rate_limited` / `quota_exhausted` answer means "scheduled
  for the next window", not "try again now".

## Git
- Work on the branch you were given; commit per stage with a clear message.
- Never commit `.env`, databases (`*.db`, `*.sqlite3`), media, or `node_modules`.
