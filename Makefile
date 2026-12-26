# Requires uv, pnpm, and Docker or Podman. For Podman: make up CONTAINER_ENGINE=podman
.DEFAULT_GOAL := help
CONTAINER_ENGINE ?= $(shell command -v docker >/dev/null 2>&1 && echo docker || echo podman)
export CONTAINER_ENGINE
UV := cd backend && uv run --frozen
PNPM := pnpm --dir frontend

.PHONY: help setup check check-backend check-frontend test test-backend test-frontend format generate dev-api dev-ui up down e2e

help: ## Show the commands
	@grep -E '^[a-z0-9-]+:.*## ' $(MAKEFILE_LIST) | sed -E 's/^([a-z0-9-]+):.*## /\1|/' | awk -F'|' '{printf "  %-16s %s\n", $$1, $$2}'

setup: ## Install locked dependencies and git hooks
	cd backend && uv sync --locked
	$(PNPM) install --frozen-lockfile
	$(UV) pre-commit install --hook-type pre-commit --hook-type commit-msg

check: check-backend check-frontend ## Lint, type-check and enforce import boundaries

check-backend:
	$(UV) ruff format --check . ../examples ../deploy
	$(UV) ruff check . ../examples ../deploy
	$(UV) mypy
	$(UV) mypy --strict tests
	$(UV) mypy --strict ../examples/customers/run.py
	$(UV) mypy --strict ../deploy/sandbox/runner.py ../deploy/sandbox/test_host.py ../deploy/sandbox/image/entry.py
	$(UV) mypy --strict ../deploy/sandbox/image/screenshot.py
	$(UV) lint-imports

check-frontend:
	$(PNPM) lint
	$(PNPM) check

test: test-backend test-frontend ## Run the tests (starts a disposable PostgreSQL)

test-backend:
	./scripts/test-backend.sh

test-frontend:
	$(PNPM) test

format: ## Format everything
	$(UV) ruff format . ../examples ../deploy
	$(UV) ruff check --fix . ../examples ../deploy
	$(PNPM) format

generate: ## Regenerate the API schema and the typed client
	$(UV) python -m consuly.api.openapi > ../frontend/openapi.json
	$(PNPM) generate

dev-api: ## Run the API with reload (needs CONSULY_DATABASE_URL)
	$(UV) uvicorn --factory consuly.api.main:app --reload

dev-ui: ## Run the UI with reload; it proxies to the API
	$(PNPM) dev

up: ## Build and start Consuly on http://127.0.0.1:8000
	$(CONTAINER_ENGINE) build -t consuly:local -f Containerfile .
	@if $(CONTAINER_ENGINE) compose config --services | grep -qx downloader; then \
	  $(CONTAINER_ENGINE) build -t consuly-downloader:local --target downloader -f Containerfile .; fi
	$(CONTAINER_ENGINE) compose up -d --no-build --wait app

down: ## Stop Consuly and keep its data
	$(CONTAINER_ENGINE) compose down

e2e: ## Test the running app in a browser (after make up)
	$(PNPM) e2e
