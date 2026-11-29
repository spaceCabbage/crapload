ifneq (,$(wildcard .env))
include .env
export
endif

BIND_IP ?= 127.0.0.1
SERVER_PORT ?= 8000
CLIENT_PORT ?= 5173
ENV ?= staging
STACK_NAME ?= crapload-starter
REPLICAS ?= server=2

.PHONY: help setup up up-ts down logs dev makemigrations migrate superuser seed format typecheck check test deploy backup restore doctor swarm-init swarm-join-cmd swarm-status scale sync-secrets

help:
	@echo "Crapload Starter Commands (.env overrides active)"
	@echo "  make setup          - Generate .env (SECRET_KEY, REGISTRY_PASSWORD, SWARM_AGENT_TOKEN) & sync"
	@echo "  make up             - Init 1-node Swarm, build/push to private registry, deploy stack"
	@echo "  make up-ts          - Init/deploy single-node Swarm strictly on Tailscale IP"
	@echo "  make dev            - Deploy Swarm stack with live hot-reload override (Uvicorn + Vite)"
	@echo "  make down           - Remove Swarm stack"
	@echo "  make logs           - Follow Swarm service logs"
	@echo "  make swarm-status   - Inspect Swarm nodes, services, and tasks"
	@echo "  make swarm-join-cmd - Print worker join + provision + registry commands for node #2"
	@echo "  make scale          - Scale services (e.g. make scale REPLICAS='server=3 worker=2')"
	@echo "  make sync-secrets   - Sync .env secrets into versioned Docker Swarm secrets"
	@echo "  make deploy         - Build, push, run migrations, rolling-update Swarm with health rollback"
	@echo "  make backup         - Run encrypted Postgres + media backup to S3/R2"
	@echo "  make restore        - Restore Postgres + media from encrypted backup"
	@echo "  make doctor         - Inspect runtime, config, pool budget, and security posture"

setup:
	@if [ ! -f .env ]; then cp .env.example .env; fi
	@python3 -c 'import pathlib, secrets; p = pathlib.Path(".env"); txt = p.read_text(); txt = txt.replace("crapload-insecure-dev-key-change-me", secrets.token_urlsafe(48)); p.write_text(txt)'
	@uv sync
	@if [ -f client/package.json ] && command -v bun >/dev/null 2>&1; then bun install --cwd client; fi
	@echo "✅ Starter setup complete"

up:
	@uv run crapload swarm up --stack $(STACK_NAME)

up-ts:
	@uv run crapload swarm up --ts --stack $(STACK_NAME)

down:
	@uv run crapload swarm down --stack $(STACK_NAME)

logs:
	@docker service logs -f --tail=100 $(STACK_NAME)_server

dev:
	@uv run crapload swarm up --dev --stack $(STACK_NAME)

swarm-init:
	@uv run crapload swarm init --stack $(STACK_NAME)

swarm-join-cmd:
	@uv run crapload swarm join-command --role worker

swarm-status:
	@uv run crapload swarm status

scale:
	@uv run crapload swarm scale $(REPLICAS)

sync-secrets:
	@uv run crapload swarm sync-secrets --env $(ENV)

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
