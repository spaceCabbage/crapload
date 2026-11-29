.PHONY: help setup hooks deps lint format format-check test test-coverage check

help:
	@echo "Crapload Framework Development"
	@echo ""
	@echo "  make setup          - Configure git hooks and sync pinned Python deps"
	@echo "  make hooks          - Activate .githooks via git config core.hooksPath"
	@echo "  make deps           - Sync Python environment via uv"
	@echo "  make lint           - Run ruff linter"
	@echo "  make format         - Format Python and frontend code"
	@echo "  make format-check   - Check Python and frontend formatting"
	@echo "  make test           - Run pytest test suite"
	@echo "  make test-coverage  - Run tests with coverage summary (if configured)"
	@echo "  make check          - Run git-hygiene checks, format check, lint, and pytest"

setup: hooks deps

hooks:
	@git config core.hooksPath .githooks
	@chmod +x .githooks/commit-msg .githooks/pre-commit
	@echo "✅ Git hooks activated (.githooks)"

deps:
	@uv sync
	@echo "✅ Python dependencies synced"

lint:
	@uv run ruff check packages tests

format:
	@uv run ruff format packages tests
	@uv run ruff check --fix packages tests
	@if [ -d packages/crapload-client/node_modules ]; then bun run --cwd packages/crapload-client format; fi

format-check:
	@uv run ruff format --check packages tests
	@if [ -d packages/crapload-client/node_modules ]; then bun run --cwd packages/crapload-client format:check; fi

test:
	@uv run pytest -v

test-coverage:
	@uv run pytest -v --tb=short

check:
	@test "$$(wc -c < AGENTS.md)" -lt 24000
	@test "$$(wc -c < packages/crapload/src/crapload/templates/AGENTS.md.tmpl)" -lt 24000
	@uv run ruff format --check packages tests
	@uv run ruff check packages tests
	@if [ -d packages/crapload-client/node_modules ]; then bun run --cwd packages/crapload-client format:check && bun run --cwd packages/crapload-client typecheck; fi
	@uv run pytest -v
	@echo "✅ All checks passed"
