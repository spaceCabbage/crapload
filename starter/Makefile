ifneq (,$(wildcard .env))
  include .env
  export
endif

PROJECT_NAME ?= crapload-starter
ENVIRONMENT ?= development
DOMAIN ?= localhost
BIND_IP ?= 127.0.0.1
SERVER_PORT ?= 8000
CLIENT_PORT ?= 5173
CADDY_HTTP_PORT ?= 80
CADDY_HTTPS_PORT ?= 443
CADDY_TS_PORT ?= 8080
TS_HTTPS_PORT ?= 443
STACK_NAME ?= crapload-starter
REPLICAS ?= server=2
APP_VERSION := $(shell tr -d '\n\r ' < VERSION 2>/dev/null || echo 0.1.0)

ifeq ($(ENVIRONMENT),production)
  COMPOSE_FILES := -f docker-compose.yml
else
  COMPOSE_FILES := -f docker-compose.yml -f docker-compose.dev.yml
endif

COMPOSE := docker compose $(COMPOSE_FILES)
OPS_DIR := $(shell if [ -d ops ]; then echo ops; else echo ../ops; fi)
CRAPLOAD_CLI := $(shell if [ -x .venv/bin/crapload ]; then echo .venv/bin/crapload; elif [ -x ../.venv/bin/crapload ]; then echo ../.venv/bin/crapload; elif command -v crapload >/dev/null 2>&1; then echo crapload; else echo "uv run crapload"; fi)
FILTER_FLAGS := for f in $${FLAGS}; do case "$$f" in server|client|valkey|caddy|worker|postgres|ssr) SERVICES="$${SERVICES} $$f" ;; *) case "$$f" in *s*) SERVICES="$${SERVICES} server";; esac; case "$$f" in *c*) SERVICES="$${SERVICES} client";; esac; case "$$f" in *r*) SERVICES="$${SERVICES} valkey";; esac; case "$$f" in *d*) SERVICES="$${SERVICES} caddy";; esac; case "$$f" in *w*) SERVICES="$${SERVICES} worker";; esac; case "$$f" in *p*) SERVICES="$${SERVICES} postgres";; esac; case "$$f" in *b*) SERVICES="$${SERVICES} ssr";; esac ;; esac; done; [ -n "$${SERVICES}" ]

.PHONY: help setup setup-prod deps up down restart restart-all build build-clean logs status urls dev shell cli routes schema deploy swarm-up swarm-up-ts swarm-dev swarm-down swarm-init swarm-join-cmd swarm-status scale sync-secrets makemigrations migrations migrate rollback superuser seed pull-bugs backup verify-backup restore purge doctor lint format typecheck check test

.DEFAULT_GOAL := help

GOALS := $(filter-out help setup setup-prod deps up down restart restart-all build build-clean logs status urls dev shell cli routes schema deploy swarm-up swarm-up-ts swarm-dev swarm-down swarm-init swarm-join-cmd swarm-status scale sync-secrets makemigrations migrations migrate rollback superuser seed pull-bugs backup verify-backup restore purge doctor lint format typecheck check test,$(MAKECMDGOALS))
ifneq ($(GOALS),)
$(eval $(GOALS):;@:)
endif

help:
	@if [ -z "$(MAKECMDGOALS)" ] || [ "$(firstword $(MAKECMDGOALS))" = "help" ]; then \
		echo "Crapload App v$(APP_VERSION) — Dev (Compose + Tailscale) & Prod (Swarm)"; \
		echo "==================================================================="; \
		echo "Lifecycle & Stack:"; \
		echo "  make setup            Generate .env (chmod 600, CSPRNG keys), init dirs & sync deps"; \
		echo "  make setup-prod       Generate production .env (ENVIRONMENT=production)"; \
		echo "  make deps             Sync local Python (.venv) & client (bun) dependencies"; \
		echo "  make up [ts|lan]      Start dev stack (loopback, 'ts' for Tailscale :443, 'lan' for LAN)"; \
		echo "  make down             Stop Compose stack & tear down active Tailscale serve"; \
		echo "  make restart [flags]  Restart all or selected services (e.g. 'make restart sc')"; \
		echo "  make restart-all      Full down + up restart (including Postgres and Valkey)"; \
		echo "  make build [flags]    Build Docker images (e.g. 'make build s', add 'clean')"; \
		echo "  make build-clean      Build all Docker images without cache"; \
		echo "  make logs [flags]     Follow container logs ('make logs sw', 'make logs h' for flags)"; \
		echo "  make status           Show running containers & /api/health probe"; \
		echo "  make urls             Print active local / Tailscale / /admin URLs"; \
		echo "  make dev              Run local ASGI + Vite dev servers via crapload dev"; \
		echo "  make purge            DANGER: stop stack & wipe Docker volumes (5s countdown)"; \
		echo ""; \
		echo "Database, CLI & QA:"; \
		echo "  make shell            Launch interactive Crapload Python shell"; \
		echo "  make cli <cmd>        Pass-through to crapload <cmd>"; \
		echo "  make doctor           Run architecture & environment health diagnostics"; \
		echo "  make routes / schema  Print registered HTTP/WS routes or ORM schema"; \
		echo "  make makemigrations   Generate ORM migrations (alias: make migrations)"; \
		echo "  make migrate          Apply ORM migrations in running server container"; \
		echo "  make rollback         Roll back latest ORM migration in server container"; \
		echo "  make superuser        Create admin user interactively"; \
		echo "  make seed             Run registered database seeders"; \
		echo "  make pull-bugs        Export in-app bug reports, console traces & logs to data/bugs_export/"; \
		echo "  make test             Run pytest suite"; \
		echo "  make lint             Run ruff lint checks"; \
		echo "  make format           Format server & client code"; \
		echo "  make typecheck        Run client vue-tsc type check"; \
		echo "  make check            Run format check, lint, doctor & client typecheck"; \
		echo ""; \
		echo "Backups & Docker Swarm:"; \
		echo "  make backup           Create encrypted Postgres + media backup"; \
		echo "  make verify-backup    Verify latest encrypted backup integrity without restoring"; \
		echo "  make restore F=<path> Decrypt & restore backup"; \
		echo "  make swarm-up         Init single-node Swarm, push to registry, deploy docker-stack.yml"; \
		echo "  make swarm-up-ts      Init Swarm on Tailscale interface"; \
		echo "  make swarm-dev        Deploy hot-reload Swarm stack"; \
		echo "  make swarm-down       Remove Swarm stack"; \
		echo "  make swarm-join-cmd   Print copy-paste worker VPS provision + Swarm join commands"; \
		echo "  make swarm-status     Inspect Swarm nodes and service replicas"; \
		echo "  make scale            Scale services (e.g. make scale REPLICAS='server=3 worker=2')"; \
		echo "  make sync-secrets     Sync .env credentials into Docker Swarm secrets"; \
		echo "  make deploy           Zero-downtime rolling Swarm deploy with rollback"; \
		echo ""; \
		echo "Service flags: s=server  c=client  r=valkey  d=caddy  w=worker  p=postgres  b=ssr"; \
	fi

_init_data_dirs:
	@mkdir -p data/logs data/mediafiles data/staticfiles data/caddy_data data/caddy_config data/backups data/bugs
	@chmod 750 data/logs data/mediafiles data/staticfiles data/caddy_data data/caddy_config data/backups data/bugs 2>/dev/null || true

deps:
	@uv sync
	@if [ -d client ] && command -v bun >/dev/null 2>&1; then bun install --cwd client; fi

setup: _init_data_dirs
	@python3 -c 'import pathlib, re, secrets; \
		p = pathlib.Path(".env"); \
		t = p.read_text() if p.exists() else pathlib.Path(".env.example").read_text(); \
		sk = secrets.token_urlsafe(48); \
		tk = secrets.token_urlsafe(32); \
		rk = secrets.token_urlsafe(24); \
		fk = secrets.token_urlsafe(32); \
		t = re.sub(r"^SECRET_KEY=crapload-insecure-dev-key-change-me.*$$", f"SECRET_KEY={sk}", t, flags=re.M); \
		t = re.sub(r"^SWARM_AGENT_TOKEN=$$", f"SWARM_AGENT_TOKEN={tk}", t, flags=re.M); \
		t = re.sub(r"^REGISTRY_PASSWORD=$$", f"REGISTRY_PASSWORD={rk}", t, flags=re.M); \
		t = re.sub(r"^FIELD_ENCRYPTION_KEY=$$", f"FIELD_ENCRYPTION_KEY={fk}", t, flags=re.M); \
		p.write_text(t); \
		p.chmod(0o600)'
	@$(MAKE) --no-print-directory deps
	@echo "✅ .env configured (chmod 600), data directories initialized, and deps synced."

setup-prod: setup
	@python3 -c 'import pathlib, re; \
		p = pathlib.Path(".env"); \
		t = p.read_text(); \
		t = re.sub(r"^ENVIRONMENT=.*$$", "ENVIRONMENT=production", t, flags=re.M); \
		t = re.sub(r"^DEBUG=.*$$", "DEBUG=false", t, flags=re.M); \
		t = re.sub(r"^CADDY_HTTP_BIND=.*$$", "CADDY_HTTP_BIND=0.0.0.0", t, flags=re.M); \
		t = re.sub(r"^CADDY_HTTPS_BIND=.*$$", "CADDY_HTTPS_BIND=0.0.0.0", t, flags=re.M); \
		p.write_text(t)'
	@echo "✅ Production .env mode set (update DOMAIN & POSTGRES_PASSWORD before 'make up')."

up: _init_data_dirs
	@if [ ! -f .env ]; then $(MAKE) --no-print-directory setup; fi
	@if echo " $(GOALS) " | grep -q " ts "; then \
		if [ "$(ENVIRONMENT)" != "development" ]; then echo "ERROR: 'make up ts' is for ENVIRONMENT=development."; exit 1; fi; \
		TS_HOST=$$(tailscale status --json 2>/dev/null | python3 -c 'import json,sys; d=json.load(sys.stdin); print((d.get("Self") or {}).get("DNSName","").rstrip("."))' 2>/dev/null || true); \
		if [ -z "$$TS_HOST" ]; then echo "ERROR: Tailscale MagicDNS host not found. Is tailscaled running?"; exit 1; fi; \
		TS_SERVE_HOST="$$TS_HOST" python3 -c "import os,pathlib,re; p=pathlib.Path('.env'); t=p.read_text(); h=os.environ['TS_SERVE_HOST']; t=re.sub(r'^TS_SERVE_HOST=.*$$', f'TS_SERVE_HOST={h}', t, flags=re.M) if 'TS_SERVE_HOST=' in t else t+f'\nTS_SERVE_HOST={h}\n'; p.write_text(t)"; \
		TS_SERVE_HOST="$$TS_HOST" CADDY_HTTP_BIND=127.0.0.1 CADDY_HTTPS_BIND=127.0.0.1 $(COMPOSE) up -d --remove-orphans; \
		tailscale serve --https=$(TS_HTTPS_PORT) off >/dev/null 2>&1 || sudo tailscale serve --https=$(TS_HTTPS_PORT) off >/dev/null 2>&1 || true; \
		tailscale serve --bg --https=$(TS_HTTPS_PORT) http://127.0.0.1:$(CADDY_TS_PORT) 2>/dev/null || sudo tailscale serve --bg --https=$(TS_HTTPS_PORT) http://127.0.0.1:$(CADDY_TS_PORT); \
	elif echo " $(GOALS) " | grep -q " lan "; then \
		if [ -z "$(LAN_HOST)" ]; then echo "ERROR: Set LAN_HOST=<ip-or-hostname> in .env first."; exit 1; fi; \
		CADDY_HTTP_BIND="$(LAN_HOST)" CADDY_HTTPS_BIND="$(LAN_HOST)" $(COMPOSE) up -d --remove-orphans; \
	else \
		if command -v tailscale >/dev/null 2>&1 && tailscale serve status 2>/dev/null | grep -q "http://127.0.0.1:$(CADDY_TS_PORT)"; then \
			tailscale serve --https=$(TS_HTTPS_PORT) off >/dev/null 2>&1 || sudo tailscale serve --https=$(TS_HTTPS_PORT) off >/dev/null 2>&1 || true; \
		fi; \
		$(COMPOSE) up -d --remove-orphans; \
	fi
	@$(MAKE) --no-print-directory urls

down:
	@if command -v tailscale >/dev/null 2>&1 && tailscale serve status 2>/dev/null | grep -q "http://127.0.0.1:$(CADDY_TS_PORT)"; then \
		tailscale serve --https=$(TS_HTTPS_PORT) off >/dev/null 2>&1 || sudo tailscale serve --https=$(TS_HTTPS_PORT) off >/dev/null 2>&1 || true; \
	fi
	@$(COMPOSE) down

restart:
	@FLAGS="$(strip $(filter-out $@,$(MAKECMDGOALS)))"; SERVICES=""; \
	if [ -z "$$FLAGS" ]; then \
		$(COMPOSE) restart; \
	else \
		$(FILTER_FLAGS) || { echo "ERROR: Unknown flags: $$FLAGS (use s c r d w p b; run 'make logs h' for help)" >&2; exit 1; }; \
		$(COMPOSE) restart $$SERVICES; \
	fi

restart-all: down up

build:
	@RAW="$(strip $(filter-out $@,$(MAKECMDGOALS)))"; FLAGS=""; NO_CACHE=""; SERVICES=""; \
	for f in $$RAW; do case "$$f" in clean|--no-cache) NO_CACHE="--no-cache" ;; *) FLAGS="$$FLAGS $$f" ;; esac; done; \
	FLAGS="$$(echo $$FLAGS)"; \
	if [ -z "$$FLAGS" ]; then \
		$(COMPOSE) build $$NO_CACHE; \
	else \
		$(FILTER_FLAGS) || { echo "ERROR: Unknown flags: $$FLAGS (use s c r d w p b; add 'clean' for --no-cache)" >&2; exit 1; }; \
		$(COMPOSE) build $$NO_CACHE $$SERVICES; \
	fi

build-clean:
	@$(COMPOSE) build --no-cache

logs:
	@FLAGS="$(strip $(filter-out $@,$(MAKECMDGOALS)))"; SERVICES=""; \
	if [ -z "$$FLAGS" ]; then \
		$(COMPOSE) logs -f --tail=150; \
	elif [ "$$FLAGS" = "h" ] || [ "$$FLAGS" = "help" ] || [ "$$FLAGS" = "-h" ] || [ "$$FLAGS" = "--help" ]; then \
		echo "Usage: make logs [FLAGS]"; \
		echo "  make logs        All services"; \
		echo "  make logs s      Server only"; \
		echo "  make logs sw     Server + Worker (combined or space-separated: 'make logs s w')"; \
		echo "Flags: s=server  c=client  r=valkey  d=caddy  w=worker  p=postgres  b=ssr"; \
	else \
		$(FILTER_FLAGS) || { echo "ERROR: Unknown flags: $$FLAGS (use s c r d w p b; run 'make logs h' for help)" >&2; exit 1; }; \
		$(COMPOSE) logs -f --tail=150 $$SERVICES; \
	fi

status:
	@$(COMPOSE) ps
	@echo ""
	@echo "Health probe:"
	@curl -fsS "http://127.0.0.1:$(SERVER_PORT)/api/health" 2>/dev/null || echo "server not reachable yet"
	@echo ""
	@$(MAKE) --no-print-directory urls

urls:
	@TS_HOST=$$(grep -E '^TS_SERVE_HOST=' .env 2>/dev/null | cut -d '=' -f2 | tr -d '[:space:]'); \
	TS_SUFFIX=""; [ "$(TS_HTTPS_PORT)" != "443" ] && TS_SUFFIX=":$(TS_HTTPS_PORT)"; \
	echo "--- Crapload v$(APP_VERSION) Access URLs ($(ENVIRONMENT)) ---"; \
	echo "  Local API:    http://127.0.0.1:$(SERVER_PORT)/api/health"; \
	echo "  Local Web:    https://localhost:$(CADDY_HTTPS_PORT)/"; \
	echo "  Admin:        https://localhost:$(CADDY_HTTPS_PORT)/admin"; \
	echo "  Features:     https://localhost:$(CADDY_HTTPS_PORT)/features"; \
	echo "  Bug Triage:   https://localhost:$(CADDY_HTTPS_PORT)/bugs"; \
	if [ -n "$$TS_HOST" ]; then \
		echo "  Tailscale:    https://$$TS_HOST$$TS_SUFFIX/"; \
		echo "  TS Features:  https://$$TS_HOST$$TS_SUFFIX/features"; \
		echo "  TS /admin:    https://$$TS_HOST$$TS_SUFFIX/admin"; \
	fi

dev:
	@$(CRAPLOAD_CLI) dev

shell:
	@$(CRAPLOAD_CLI) shell

cli:
	@$(CRAPLOAD_CLI) $(GOALS)

routes:
	@$(CRAPLOAD_CLI) routes

schema:
	@$(CRAPLOAD_CLI) schema

swarm-up:
	@$(CRAPLOAD_CLI) swarm up --stack $(STACK_NAME)

swarm-up-ts:
	@$(CRAPLOAD_CLI) swarm up --ts --stack $(STACK_NAME)

swarm-dev:
	@$(CRAPLOAD_CLI) swarm up --dev --stack $(STACK_NAME)

swarm-down:
	@$(CRAPLOAD_CLI) swarm down --stack $(STACK_NAME)

swarm-init:
	@$(CRAPLOAD_CLI) swarm init --stack $(STACK_NAME)

swarm-join-cmd:
	@$(CRAPLOAD_CLI) swarm join-command --role worker

swarm-status:
	@$(CRAPLOAD_CLI) swarm status

scale:
	@$(CRAPLOAD_CLI) swarm scale $(REPLICAS)

sync-secrets:
	@$(CRAPLOAD_CLI) swarm sync-secrets

deploy:
	@bash $(OPS_DIR)/deploy.sh

makemigrations:
	@$(COMPOSE) exec server python -m crapload makemigrations

migrations: makemigrations

migrate:
	@$(COMPOSE) exec server python -m crapload migrate

rollback:
	@$(COMPOSE) exec server python -m crapload rollback

superuser:
	@$(COMPOSE) exec server python -m crapload superuser

seed:
	@$(COMPOSE) exec server python -m crapload seed

pull-bugs:
	@if docker ps --format '{{.Names}}' | grep -q "$(PROJECT_NAME).*server"; then \
		$(COMPOSE) exec -T server python -m crapload pull-bugs; \
	else \
		$(CRAPLOAD_CLI) pull-bugs; \
	fi

backup:
	@bash $(OPS_DIR)/backup.sh backup

verify-backup:
	@bash $(OPS_DIR)/backup.sh verify $(F)

restore:
	@bash $(OPS_DIR)/backup.sh restore $(F)

purge:
	@echo "WARNING: This will stop the stack and wipe all Docker volumes! Ctrl+C within 5s to cancel..."
	@sleep 5
	@$(COMPOSE) down -v --remove-orphans

doctor:
	@$(CRAPLOAD_CLI) doctor

lint:
	@uv run ruff check server

format:
	@uv run ruff format server
	@uv run ruff check --fix server
	@if [ -d client/node_modules ]; then bun run --cwd client format; fi

typecheck:
	@if [ -d client/node_modules ]; then bun run --cwd client typecheck; fi

check:
	@test "$$(wc -c < AGENTS.md)" -lt 24000
	@uv run ruff format --check server
	@uv run ruff check server
	@$(CRAPLOAD_CLI) doctor --json >/dev/null
	@if [ -d client/node_modules ]; then bun run --cwd client format:check && bun run --cwd client typecheck; fi

test:
	@uv run pytest -v
