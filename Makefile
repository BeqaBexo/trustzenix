# TrustZenix commands (spec §14.2, §16.2). On Windows without make, run the right-hand commands directly.
PY ?= .venv/bin/python
ifeq ($(OS),Windows_NT)
PY := .venv/Scripts/python
endif

.PHONY: help venv keys migrate seed reset run dev test test-fast smoke lint fmt audit web-dev web-build web-test down logs

help:          ## list commands
	@grep -E '^[a-z-]+:.*##' Makefile | sed 's/:.*##/ —/'

venv:          ## create .venv with pinned dependencies
	python -m venv .venv && $(PY) -m pip install -r requirements-dev.lock -r requirements.lock

keys:          ## Ed25519 keys for the owner and merchants (keys/ is git-ignored)
	$(PY) -m scripts.keys

migrate:       ## apply database migrations (as DATABASE_OWNER_URL, the schema owner)
	$(PY) -m alembic upgrade head

seed:          ## demo mandate, merchants and 560 GEL already spent
	$(PY) -m scripts.seed

reset:         ## wipe and re-seed (DEMO_MODE only)
	$(PY) -m scripts.seed --reset

run:           ## everything in Docker: UI :4200, API :8000/docs, MockTBC :8100
	docker compose up --build

down:          ## stop the stack
	docker compose down

logs:          ## follow control-plane logs
	docker compose logs -f control-plane

dev:           ## control plane only, with reload (needs db + merchants + mock running)
	$(PY) -m uvicorn control_plane.main:app --reload --port 8000

test:          ## full test suite (PostgreSQL starts automatically via testcontainers)
	$(PY) -m pytest

test-fast:     ## unit tests only, no database
	$(PY) -m pytest -m "not db"

smoke:         ## end-to-end check of the RUNNING stack (resets demo data): full cycle + Attack Lab 5/5
	$(PY) -m scripts.smoke

lint:          ## ruff lint + format check
	$(PY) -m ruff check . && $(PY) -m ruff format --check .

fmt:           ## auto-format
	$(PY) -m ruff format . && $(PY) -m ruff check --fix .

audit:         ## known-vulnerability scan of pinned dependencies (spec §11.2)
	$(PY) -m pip_audit -r requirements.lock

web-dev:       ## Angular dev server on :4200 proxying /api to :8000
	cd web && npm start

web-build:     ## production build of the UI
	cd web && npm run build

web-test:      ## UI unit tests (headless)
	cd web && npm test
