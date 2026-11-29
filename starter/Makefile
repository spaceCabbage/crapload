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

.PHONY: help setup setup-prod up down restart build logs status urls deploy swarm-up swarm-up-ts swarm-dev swarm-down swarm-init swarm-join-cmd swarm-status scale sync-secrets makemigrations migrate rollback superuser seed pull-bugs backup verify-backup restore purge doctor format typecheck check test

.DEFAULT_GOAL := help

GOALS := $(filter-out help setup setup-prod up down restart build logs status urls deploy swarm-up swarm-up-ts swarm-dev swarm-down swarm-init swarm-join-cmd swarm-status scale sync-secrets makemigrations migrate rollback superuser seed pull-bugs backup verify-backup restore purge doctor format typecheck check test,$(MAKECMDGOALS))
ifneq ($(GOALS),)
$(eval $(GOALS):;@:)
endif

map_service = $(if $(filter s,$(1)),server,$(if $(filter c,$(1)),client,$(if $(filter r,$(1)),valkey,$(if $(filter d,$(1)),caddy,$(if $(filter w,$(1)),worker,$(if $(filter p,$(1)),postgres,$(if $(filter b,$(1)),ssr,$(1))))))))
KNOWN_SERVICES := server client valkey caddy worker postgres ssr s c r d w p b
SERVICE_ARGS := $(foreach g,$(filter $(KNOWN_SERVICES),$(GOALS)),$(call map_service,$(g)))

help:
	@echo "Crapload App v$(APP_VERSION) — Dev (Compose + Tailscale) & Prod (Swarm)"
	@echo "==================================================================="
	@echo "  make setup            Generate .env (chmod 600, CSPRNG keys) & create data dirs"
	@echo "  make setup-prod       Generate production .env (ENVIRONMENT=production)"
	@echo "  make up [ts|lan]      Start dev stack (loopback only; add 'ts' for Tailscale :443, 'lan' for LAN)"
	@echo "  make down             Stop Compose stack & tear down active Tailscale serve"
	@echo "  make restart [flags]  Restart services (flags: s=server c=client r=valkey d=caddy w=worker p=postgres b=ssr)"
	@echo "  make build [flags]    Build Docker images (add 'clean' for --no-cache)"
	@echo "  make logs [flags]     Follow container logs (e.g. 'make logs s w')"
	@echo "  make status           Show running containers & /api/health probe"
	@echo "  make urls             Print active local / Tailscale / /admin URLs"
	@echo "  make migrate          Apply ORM migrations in running server container"
	@echo "  make makemigrations   Generate ORM migrations"
	@echo "  make superuser        Create admin user interactively"
	@echo "  make pull-bugs        Export in-app bug reports, console traces & logs to data/bugs_export/"
	@echo "  make backup           Create encrypted Postgres + media backup"
	@echo "  make verify-backup    Verify latest encrypted backup integrity without restoring"
	@echo "  make restore F=<path> Decrypt & restore backup"
	@echo "  make purge            DANGER: stop stack & wipe Docker volumes"
	@echo ""
	@echo "Docker Swarm Scale-Out:"
	@echo "  make swarm-up         Init single-node Swarm, push to registry, deploy docker-stack.yml"
	@echo "  make swarm-up-ts      Init Swarm on Tailscale interface"
	@echo "  make swarm-dev        Deploy hot-reload Swarm stack"
	@echo "  make swarm-down       Remove Swarm stack"
	@echo "  make swarm-status     Inspect Swarm nodes and service replicas"
	@echo "  make scale            Scale services (e.g. make scale REPLICAS='server=3 worker=2')"
	@echo "  make deploy           Zero-downtime rolling Swarm deploy with rollback"

_init_data_dirs:
	@mkdir -p data/logs data/mediafiles data/staticfiles data/caddy_data data/caddy_config data/backups data/bugs
	@chmod 777 data/logs data/mediafiles data/staticfiles data/caddy_data data/caddy_config data/backups data/bugs 2>/dev/null || true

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
	@echo "✅ .env configured (chmod 600) and data directories initialized."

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
		TS_SERVE_HOST="$$TS_HOST" CADDY_HTTP_BIND=127.0.0.1 CADDY_HTTPS_BIND=127.0.0.1 $(COMPOSE) up -d --remove-orphans $(SERVICE_ARGS); \
		tailscale serve --https=$(TS_HTTPS_PORT) off >/dev/null 2>&1 || sudo tailscale serve --https=$(TS_HTTPS_PORT) off >/dev/null 2>&1 || true; \
		tailscale serve --bg --https=$(TS_HTTPS_PORT) http://127.0.0.1:$(CADDY_TS_PORT) 2>/dev/null || sudo tailscale serve --bg --https=$(TS_HTTPS_PORT) http://127.0.0.1:$(CADDY_TS_PORT); \
	elif echo " $(GOALS) " | grep -q " lan "; then \
		if [ -z "$(LAN_HOST)" ]; then echo "ERROR: Set LAN_HOST=<ip-or-hostname> in .env first."; exit 1; fi; \
		CADDY_HTTP_BIND="$(LAN_HOST)" CADDY_HTTPS_BIND="$(LAN_HOST)" $(COMPOSE) up -d --remove-orphans $(SERVICE_ARGS); \
	else \
		if command -v tailscale >/dev/null 2>&1 && tailscale serve status 2>/dev/null | grep -q "http://127.0.0.1:$(CADDY_TS_PORT)"; then \
			tailscale serve --https=$(TS_HTTPS_PORT) off >/dev/null 2>&1 || sudo tailscale serve --https=$(TS_HTTPS_PORT) off >/dev/null 2>&1 || true; \
		fi; \
		$(COMPOSE) up -d --remove-orphans $(SERVICE_ARGS); \
	fi
	@$(MAKE) --no-print-directory urls

down:
	@if command -v tailscale >/dev/null 2>&1 && tailscale serve status 2>/dev/null | grep -q "http://127.0.0.1:$(CADDY_TS_PORT)"; then \
		tailscale serve --https=$(TS_HTTPS_PORT) off >/dev/null 2>&1 || sudo tailscale serve --https=$(TS_HTTPS_PORT) off >/dev/null 2>&1 || true; \
	fi
	@$(COMPOSE) down

restart:
	@$(COMPOSE) restart $(SERVICE_ARGS)

build:
	@NO_CACHE=""; \
	if echo " $(GOALS) " | grep -q " clean "; then NO_CACHE="--no-cache"; fi; \
	$(COMPOSE) build $$NO_CACHE $(SERVICE_ARGS)

logs:
	@$(COMPOSE) logs -f --tail=150 $(SERVICE_ARGS)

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
	echo "  Features:     https://localhost:$(CADDY_HTTPS_PORT)/features"; \
	echo "  Bug Triage:   https://localhost:$(CADDY_HTTPS_PORT)/bugs"; \
	if [ -n "$$TS_HOST" ]; then \
		echo "  Tailscale:    https://$$TS_HOST$$TS_SUFFIX/"; \
		echo "  TS Features:  https://$$TS_HOST$$TS_SUFFIX/features"; \
		echo "  TS /admin:    https://$$TS_HOST$$TS_SUFFIX/admin"; \
	fi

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
	@$(COMPOSE) down -v --remove-orphans

doctor:
	@$(CRAPLOAD_CLI) doctor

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
