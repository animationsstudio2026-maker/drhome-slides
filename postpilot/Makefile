.PHONY: up down logs test lint e2e smoke-youtube agent-token prod-up home-up backup restore seed-demo bench

up:            ## whole stack in Docker (dry-run until you switch to live)
	docker compose up --build -d

down:
	docker compose down

logs:
	docker compose logs -f api worker beat

test:          ## backend + frontend unit tests
	cd backend && .venv/bin/pytest -q
	cd frontend && npm test

lint:
	cd backend && .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/mypy app
	cd frontend && npm run lint && npm run typecheck

e2e:
	cd frontend && npx playwright test --trace off

# Real YouTube check (read-only). Add CLIP=path/to/short.mp4 to also upload it PRIVATE,
# verify it, and delete it again.
smoke-youtube:
	docker compose exec api postpilot --json smoke youtube $(if $(CLIP),--upload $(CLIP),)

agent-token:   ## full-access token for Claude (MCP/CLI); EMAIL=you@example.com
	docker compose exec api postpilot --json create-agent-token $(EMAIL)

prod-up:       ## production with HTTPS (Caddy); needs DOMAIN, MEDIA_DOMAIN, ... in .env
	docker compose -f docker-compose.yml -f deploy/docker-compose.prod.yml up -d --build

home-up:       ## spare computer at home behind Tailscale Funnel (see deploy/home-setup.sh)
	docker compose -f docker-compose.yml -f deploy/docker-compose.home.yml up -d --build

backup:        ## database + manifest into ./backups (keep .env's keys somewhere safe too)
	deploy/backup.sh ./backups

restore:       ## DIR=backups/postpilot-... (stops writers first)
	docker compose stop api worker beat
	deploy/restore.sh $(DIR)
	docker compose start api worker beat

seed-demo:     ## demo accounts + sample posts + a queued week, all dry-run
	docker compose exec api postpilot --json seed-demo

bench:         ## load benchmark against DATABASE_URL (see LOAD_TEST.md)
	cd backend && .venv/bin/python -m loadtest.bench
