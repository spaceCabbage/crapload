ifneq (,$(wildcard .env))
include .env
export
endif

BIND_IP ?= 127.0.0.1
SERVER_PORT ?= 8000
CLIENT_PORT ?= 5173
ENV ?= staging

.PHONY: help setup up up-ts down logs dev migrate makemigrations superuser seed format typecheck check test deploy backup restore doctor

help:
	@echo "Crapload Starter Commands (.env overrides active)"
	@echo "  make setup          - Generate .env with CSPRNG SECRET_KEY and sync dependencies"
	@echo "  make up             - Start full Docker Compose stack bound to BIND_IP=$(BIND_IP)"
	@echo "  make up-ts          - Start stack bound strictly to Tailscale interface IP"
	@echo "  make down           - Stop Docker Compose services"
	@echo "  make logs           - Follow Docker Compose service logs"
	@echo "  make dev            - Run local ASGI reload server + Vite dev client"
	@echo "  make makemigrations - Generate reversible SQL migrations"
	@echo "  make migrate        - Apply pending database migrations"
	@echo "  make superuser      - Create an initial superuser account"
	@echo "  make seed           - Run idempotent starter database seeders"
	@echo "  make format         - Format Python (ruff) and Vue/TS (prettier)"
	@echo "  make check          - Verify AGENTS.md size, ruff, vue-tsc, prettier, and pytest"
	@echo "  make test           - Run pytest test suite"
	@echo "  make deploy         - Deploy to ENV=$(ENV) with pre-deploy snapshot & health gate"
	@echo "  make backup         - Run encrypted Postgres + media backup to S3/R2"
	@echo "  make restore        - Restore Postgres + media from encrypted backup"
	@echo "  make doctor         - Inspect runtime, config, and security posture"

setup:
	@if [ ! -f .env ]; then cp .env.example .env; fi
	@python3 -c 'import pathlib, secrets; p = pathlib.Path(".env"); txt = p.read_text(); p.write_text(txt.replace("crapload-insecure-dev-key-change-me", secrets.token_urlsafe(48)))'
	@uv sync
	@if [ -f client/package.json ] && command -v bun >/dev/null 2>&1; then bun install --cwd client; fi
	@echo "✅ Starter setup complete"

up:
	@docker compose up -d --build

up-ts:
	@TS_IP="$$(tailscale ip -4 2>/dev/null | head -n1)"; \
	if [ -z "$$TS_IP" ]; then echo "❌ Tailscale IPv4 not found"; exit 1; fi; \
	BIND_IP="$$TS_IP" docker compose up -d --build

down:
	@docker compose down

logs:
	@docker compose logs -f --tail=100

dev:
	@docker compose -f docker-compose.yml -f docker-compose.dev.yml up --build

makemigrations:
	@uv run crapload makemigrations

migrate:
	@uv run crapload migrate

superuser:
	@uv run crapload superuser

seed:
	@uv run crapload seed

format:
	@uv run ruff format server
	@uv run ruff check --fix server
	@if [ -d client/node_modules ]; then bun run --cwd client format; fi

typecheck:
	@if command -v uvx >/dev/null 2>&1; then uvx ty check server || true; fi
	@if [ -d client/node_modules ]; then bun run --cwd client typecheck; fi

check:
	@test "$$(wc -c < AGENTS.md)" -lt 24000
	@uv run ruff format --check server
	@uv run ruff check server
	@uv run crapload doctor --json >/dev/null
	@if [ -d client/node_modules ]; then bun run --cwd client format:check && bun run --cwd client typecheck; fi
	@uv run pytest -v

test:
	@uv run pytest -v

deploy:
	@uv run crapload deploy --env $(ENV)

backup:
	@uv run crapload backup

restore:
	@uv run crapload restore

doctor:
	@uv run crapload doctor --json
