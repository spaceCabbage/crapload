.PHONY: help setup hooks deps lint format format-check typecheck test test-coverage check up down status logs site

GOALS := $(filter-out help setup hooks deps lint format format-check typecheck test test-coverage check up down status logs site,$(MAKECMDGOALS))
ifneq ($(GOALS),)
$(eval $(GOALS):;@:)
endif

help:
	@echo "Crapload Framework Development"
	@echo ""
	@echo "  make setup          - Configure git hooks and sync pinned Python deps"
	@echo "  make hooks          - Activate .githooks via git config core.hooksPath"
	@echo "  make deps           - Sync Python environment via uv"
	@echo "  make lint           - Run ruff linter across packages, site, starter, and tests"
	@echo "  make format         - Format Python and frontend code"
	@echo "  make format-check   - Check Python and frontend formatting"
	@echo "  make typecheck      - Run vue-tsc and Python static type check (ty/pyright/mypy if installed)"
	@echo "  make test           - Run pytest test suite"
	@echo "  make test-coverage  - Run tests with coverage summary (if configured)"
	@echo "  make check          - Run git-hygiene checks, format check, lint, typecheck, and pytest"
	@echo ""
	@echo "Starter App & Docs Hub:"
	@echo "  make up [ts|lan]    - Start starter Compose stack (delegates to starter/Makefile)"
	@echo "  make down           - Stop starter Compose stack & Tailscale serve"
	@echo "  make status         - Show starter container status & active URLs"
	@echo "  make logs [flags]   - Follow starter container logs (e.g. 'make logs s w')"
	@echo "  make site           - Run local docs & showcase hub (site/)"

setup: hooks deps

hooks:
	@git config core.hooksPath .githooks
	@chmod +x .githooks/commit-msg .githooks/pre-commit
	@echo "✅ Git hooks activated (.githooks)"

deps:
	@uv sync
	@echo "✅ Python dependencies synced"

lint:
	@uv run ruff check packages tests site starter/server

format:
	@uv run ruff format packages tests site starter/server
	@uv run ruff check --fix packages tests site starter/server
	@if [ -d packages/crapload-client/node_modules ]; then bun run --cwd packages/crapload-client format; fi

format-check:
	@uv run ruff format --check packages tests site starter/server
	@if [ -d packages/crapload-client/node_modules ]; then bun run --cwd packages/crapload-client format:check; fi

typecheck:
	@if command -v ty >/dev/null 2>&1; then ty check packages/crapload/src; \
	elif command -v pyright >/dev/null 2>&1; then pyright packages/crapload/src; \
	elif command -v mypy >/dev/null 2>&1; then mypy packages/crapload/src; \
	else echo "ℹ️  No Python typechecker binary installed locally (runs uvx ty check in CI)"; fi
	@if [ -d packages/crapload-client/node_modules ]; then bun run --cwd packages/crapload-client typecheck; fi

test:
	@uv run pytest -v

test-coverage:
	@uv run pytest -v --tb=short

check:
	@test "$$(wc -c < AGENTS.md)" -lt 24000
	@test "$$(wc -c < packages/crapload/src/crapload/templates/AGENTS.md.tmpl)" -lt 24000
	@test "$$(wc -c < starter/AGENTS.md)" -lt 24000
	@uv run ruff format --check packages tests site starter/server
	@uv run ruff check packages tests site starter/server
	@uv run crapload doctor --json >/dev/null
	@if [ -d packages/crapload-client/node_modules ]; then bun run --cwd packages/crapload-client format:check && bun run --cwd packages/crapload-client typecheck && bun run --cwd packages/crapload-client test; fi
	@uv run pytest -v
	@echo "✅ All checks passed"

up:
	@$(MAKE) -C starter up $(GOALS)

down:
	@$(MAKE) -C starter down

status:
	@$(MAKE) -C starter status

logs:
	@$(MAKE) -C starter logs $(GOALS)

site:
	@uv run uvicorn --app-dir site server.app:app --reload
