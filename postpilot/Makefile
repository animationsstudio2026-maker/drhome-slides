.PHONY: up down logs test lint e2e smoke-youtube agent-token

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
