# Load test report

Run: `DATABASE_URL=postgresql+psycopg://... .venv/bin/python -m loadtest.bench` (from `backend/`).
It seeds **1,000 accounts × 100 queued items (100,000 publications)** across 10 workspaces, makes
1,000 of them due now, then measures the dispatcher tick and the calendar API in-process.
`loadtest/locustfile.py` drives a running stack over HTTP with Locust for soak testing.

## Result (Postgres 16, one dev container, 2026-12-05)

| Measure | Target | Result |
|---|---|---|
| Dispatcher tick, 1,000 due items (DB work; Redis enqueue stubbed) | < 1 s | **0.023 s median, 0.131 s max** |
| Calendar API, busiest workspace week (2,079 items, 100 accounts) | p95 < 300 ms | **p50 112 ms, p95 239 ms** |

## What the first run found and fixed

| First run | Cause | Fix |
|---|---|---|
| Dispatcher 3.2 s | Fresh bulk load: Postgres had no table statistics yet | Bench runs `ANALYZE` after seeding (production tables always have statistics); the dispatcher query itself is 25 ms |
| Calendar p95 1.8 s | N+1: every item lazily loaded its post's variants for a label | Label from `title_internal` first; variants batch-loaded only for untitled posts |
| Calendar p95 650 ms | Full ORM rows: per-row JSON decoding and account-token decryption; coverage ran one query per account | Column-only query; coverage counts every account with one query |
