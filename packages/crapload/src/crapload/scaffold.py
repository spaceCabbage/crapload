"""Project, vertical-slice app, and fullstack resource scaffolder."""

from __future__ import annotations

import keyword
import os
import re
import secrets
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

_VALID_PROJECT_NAME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_-]*$")
_VALID_IDENT_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_CAMEL_1 = re.compile(r"(.)([A-Z][a-z]+)")
_CAMEL_2 = re.compile(r"([a-z0-9])([A-Z])")

_DEFAULT_AGENTS_TMPL = """# AGENTS.md — {{PROJECT_NAME}} App Developer & AI Guide

This project runs on **Crapload** (async Python 3.13+ backend + Vue 3 / TypeScript / Tailwind v4).

- Domain: `{{DOMAIN}}`
- Run `uv run crapload doctor --json`, `uv run crapload routes --json`, `uv run crapload schema --json`.
"""


class ScaffoldError(ValueError):
    """Raised when scaffold inputs or target directories are invalid."""


def _to_snake(raw: str) -> str:
    s1 = _CAMEL_1.sub(r"\1_\2", raw.strip().replace("-", "_"))
    snake = _CAMEL_2.sub(r"\1_\2", s1).lower()
    snake = re.sub(r"[^a-z0-9_]+", "_", snake).strip("_")
    if not snake or not _VALID_IDENT_RE.match(snake) or keyword.iskeyword(snake):
        raise ScaffoldError(f"Invalid Python identifier name: {raw!r}")
    return snake


def _to_pascal(snake: str) -> str:
    return "".join(part.capitalize() for part in snake.split("_") if part)


def _pluralize(snake: str) -> str:
    if snake.endswith(("s", "x", "z", "ch", "sh")):
        return f"{snake}es"
    if snake.endswith("y") and len(snake) > 1 and snake[-2] not in "aeiou":
        return f"{snake[:-1]}ies"
    return f"{snake}s"


def parse_field_specs(specs: Sequence[str]) -> list[tuple[str, str]]:
    """Parse CLI field arguments of the form ``name:type`` into validated tuples."""
    parsed: list[tuple[str, str]] = []
    for spec in specs:
        if ":" not in spec:
            raise ScaffoldError(f"Field spec {spec!r} must use 'name:type' format")
        raw_name, raw_type = spec.split(":", 1)
        fname = _to_snake(raw_name)
        ftype = raw_type.strip().lower()
        if not ftype:
            raise ScaffoldError(f"Empty field type in spec {spec!r}")
        parsed.append((fname, ftype))
    return parsed


def _load_agents_template(project_name: str, domain: str = "localhost") -> str:
    tmpl_path = Path(__file__).resolve().parent / "templates" / "AGENTS.md.tmpl"
    raw = tmpl_path.read_text(encoding="utf-8") if tmpl_path.is_file() else _DEFAULT_AGENTS_TMPL
    return raw.replace("{{PROJECT_NAME}}", project_name).replace("{{DOMAIN}}", domain)


def _write_file(path: Path, content: str, *, executable: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    if executable:
        path.chmod(0o755)


DEFAULT_GITHUB_REPO = "https://github.com/benploni/crapload.git"


def scaffold_project(
    name: str,
    target_dir: Path | str | None = None,
    *,
    with_git: bool = True,
    repo_url: str | None = None,
    from_git: bool = True,
) -> Path:
    """Scaffold a runnable fullstack Crapload project directory."""
    cleaned = name.strip()
    if not cleaned or not _VALID_PROJECT_NAME_RE.match(cleaned):
        raise ScaffoldError(
            f"Invalid project name {name!r}; use letters, digits, '-' or '_' starting with a letter."
        )

    slug = cleaned.lower().replace("-", "_")
    base_parent = Path(target_dir).resolve() if target_dir is not None else Path.cwd().resolve()
    root = base_parent / cleaned

    if root.exists() and any(root.iterdir()):
        raise ScaffoldError(f"Target directory already exists and is not empty: {root}")
    root.mkdir(parents=True, exist_ok=True)

    secret_key = secrets.token_urlsafe(48)

    env_example = f"""PROJECT_NAME={cleaned}
ENVIRONMENT=development
DEBUG=true
DOMAIN=localhost
SECRET_KEY=replace-with-32-plus-char-random-secret

# Network & Port Overrides (default private loopback; use BIND_IP=<tailscale-ip> for Tailnet)
BIND_IP=127.0.0.1
SERVER_HOST=127.0.0.1
SERVER_PORT=8000
CLIENT_HOST=127.0.0.1
CLIENT_PORT=5173
SSR_PORT=4173
POSTGRES_HOST=127.0.0.1
POSTGRES_PORT=5432
POSTGRES_HOST_PORT=5432
POSTGRES_DB={slug}
POSTGRES_USER={slug}
POSTGRES_PASSWORD={slug}
REDIS_HOST=127.0.0.1
REDIS_PORT=6379
REDIS_HOST_PORT=6379
CADDY_HTTP_PORT=80
CADDY_HTTPS_PORT=443

# Single-Node -> Multi-Node Swarm Scale-Out
DEPLOY_TARGET=swarm
STACK_NAME={cleaned}
REGISTRY_HOST=127.0.0.1
REGISTRY_PORT=5000
REGISTRY_USER=crapload
REGISTRY_PASSWORD=
IMAGE_TAG=latest
SERVER_REPLICAS=1
WORKER_REPLICAS=1
SSR_REPLICAS=1
UVICORN_WORKERS=1
SWARM_AGENT_URL=http://swarm-agent:9099
SWARM_AGENT_TOKEN=
"""

    agent_token = secrets.token_urlsafe(32)
    env_local = env_example.replace(
        "SECRET_KEY=replace-with-32-plus-char-random-secret",
        f"SECRET_KEY={secret_key}",
    ).replace(
        "SWARM_AGENT_TOKEN=",
        f"SWARM_AGENT_TOKEN={agent_token}",
    )

    resolved_repo = (repo_url or os.environ.get("CRAPLOAD_REPO") or DEFAULT_GITHUB_REPO).strip()
    uv_sources_block = (
        f'\n[tool.uv.sources]\ncrapload = {{ git = "{resolved_repo}" }}\n'
        if from_git and resolved_repo
        else ""
    )

    pyproject = f"""[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[project]
name = "{cleaned}"
version = "0.1.0"
description = "Crapload fullstack application"
requires-python = ">=3.13"
dependencies = [
  "crapload>=0.1.0",
]
{uv_sources_block}
[tool.pytest.ini_options]
testpaths = ["tests"]
asyncio_mode = "auto"

[tool.ruff]
target-version = "py313"
line-length = 100
src = ["."]

[tool.ruff.lint]
select = ["E", "F", "I", "UP", "B", "SIM"]
ignore = ["E501"]
"""

    compose_yml = f"""services:
  postgres:
    image: postgres:17-alpine
    restart: unless-stopped
    environment:
      POSTGRES_DB: ${{POSTGRES_DB:-{slug}}}
      POSTGRES_USER: ${{POSTGRES_USER:-{slug}}}
      POSTGRES_PASSWORD: ${{POSTGRES_PASSWORD:-{slug}}}
    ports:
      - "${{BIND_IP:-127.0.0.1}}:${{POSTGRES_HOST_PORT:-5432}}:5432"
    volumes:
      - postgres_data:/var/lib/postgresql/data
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U ${{POSTGRES_USER:-{slug}}}"]
      interval: 5s
      timeout: 5s
      retries: 10

  valkey:
    image: valkey/valkey:8-alpine
    restart: unless-stopped
    ports:
      - "${{BIND_IP:-127.0.0.1}}:${{REDIS_HOST_PORT:-6379}}:6379"
    volumes:
      - valkey_data:/data
    healthcheck:
      test: ["CMD", "valkey-cli", "ping"]
      interval: 5s
      timeout: 3s
      retries: 10

  server:
    image: ${{REGISTRY_HOST:-127.0.0.1}}:${{REGISTRY_PORT:-5000}}/{cleaned}-server:${{IMAGE_TAG:-latest}}
    build:
      context: .
      dockerfile: Dockerfile
    restart: unless-stopped
    env_file:
      - .env
    environment:
      POSTGRES_HOST: postgres
      REDIS_HOST: valkey
    ports:
      - "${{BIND_IP:-127.0.0.1}}:${{SERVER_PORT:-8000}}:${{SERVER_PORT:-8000}}"
    depends_on:
      postgres:
        condition: service_healthy
      valkey:
        condition: service_healthy
    volumes:
      - ./data:/app/data

  ssr:
    image: ${{REGISTRY_HOST:-127.0.0.1}}:${{REGISTRY_PORT:-5000}}/{cleaned}-ssr:${{IMAGE_TAG:-latest}}
    build:
      context: .
      dockerfile: Dockerfile.ssr
    restart: unless-stopped

  caddy:
    image: ${{REGISTRY_HOST:-127.0.0.1}}:${{REGISTRY_PORT:-5000}}/{cleaned}-caddy:${{IMAGE_TAG:-latest}}
    build:
      context: .
      dockerfile: Dockerfile.caddy
    restart: unless-stopped

volumes:
  postgres_data:
  valkey_data:
"""

    stack_yml = f"""services:
  registry:
    image: registry:2
    environment:
      REGISTRY_STORAGE_DELETE_ENABLED: "true"
      REGISTRY_AUTH: htpasswd
      REGISTRY_AUTH_HTPASSWD_REALM: Crapload Swarm Registry
      REGISTRY_AUTH_HTPASSWD_PATH: /auth/htpasswd
    ports:
      - target: 5000
        published: ${{REGISTRY_PORT:-5000}}
        protocol: tcp
        mode: host
    volumes:
      - registry_data:/var/lib/registry
      - ./data/registry:/auth:ro
    networks:
      - internal
    deploy:
      replicas: 1
      placement:
        constraints:
          - node.labels.crapload.registry == true

  postgres:
    image: postgres:17-alpine
    environment:
      POSTGRES_DB: ${{POSTGRES_DB:-{slug}}}
      POSTGRES_USER: ${{POSTGRES_USER:-{slug}}}
      POSTGRES_PASSWORD: ${{POSTGRES_PASSWORD:-{slug}}}
    volumes:
      - postgres_data:/var/lib/postgresql/data
    networks:
      - internal
    deploy:
      replicas: 1
      placement:
        constraints:
          - node.labels.crapload.data == true

  valkey:
    image: valkey/valkey:8-alpine
    volumes:
      - valkey_data:/data
    networks:
      - internal
    deploy:
      replicas: 1
      placement:
        constraints:
          - node.labels.crapload.data == true

  swarm-agent:
    image: ${{REGISTRY_HOST:-127.0.0.1}}:${{REGISTRY_PORT:-5000}}/{cleaned}-server:${{IMAGE_TAG:-latest}}
    command: ["uv", "run", "crapload", "swarm-agent", "--host", "0.0.0.0", "--port", "9099"]
    environment:
      SWARM_AGENT_TOKEN: ${{SWARM_AGENT_TOKEN:-}}
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock:ro
    networks:
      - internal
    deploy:
      replicas: 1
      placement:
        constraints:
          - node.role == manager

  server:
    image: ${{REGISTRY_HOST:-127.0.0.1}}:${{REGISTRY_PORT:-5000}}/{cleaned}-server:${{IMAGE_TAG:-latest}}
    user: "10001:10001"
    cap_drop:
      - ALL
    env_file:
      - .env
    environment:
      POSTGRES_HOST: postgres
      REDIS_HOST: valkey
      SERVER_HOST: 0.0.0.0
      SERVER_PORT: ${{SERVER_PORT:-8000}}
      SWARM_AGENT_URL: http://swarm-agent:9099
      SWARM_AGENT_TOKEN: ${{SWARM_AGENT_TOKEN:-}}
    command: >
      sh -c 'exec uv run uvicorn server.app:app --host 0.0.0.0 --port ${{SERVER_PORT:-8000}} --workers ${{UVICORN_WORKERS:-1}} --proxy-headers'
    volumes:
      - ./data:/app/data
    networks:
      - internal
    deploy:
      replicas: ${{SERVER_REPLICAS:-1}}
      update_config:
        parallelism: 1
        delay: 5s
        order: start-first
        failure_action: rollback

  worker:
    image: ${{REGISTRY_HOST:-127.0.0.1}}:${{REGISTRY_PORT:-5000}}/{cleaned}-server:${{IMAGE_TAG:-latest}}
    user: "10001:10001"
    cap_drop:
      - ALL
    env_file:
      - .env
    environment:
      POSTGRES_HOST: postgres
      REDIS_HOST: valkey
    command: ["uv", "run", "crapload", "worker"]
    volumes:
      - ./data:/app/data
    networks:
      - internal
    deploy:
      replicas: ${{WORKER_REPLICAS:-1}}

  cron:
    image: ${{REGISTRY_HOST:-127.0.0.1}}:${{REGISTRY_PORT:-5000}}/{cleaned}-server:${{IMAGE_TAG:-latest}}
    user: "10001:10001"
    cap_drop:
      - ALL
    env_file:
      - .env
    environment:
      POSTGRES_HOST: postgres
      REDIS_HOST: valkey
    command: ["uv", "run", "crapload", "worker", "--cron"]
    volumes:
      - ./data:/app/data
    networks:
      - internal
    deploy:
      replicas: 1
      placement:
        constraints:
          - node.labels.crapload.data == true

  ssr:
    image: ${{REGISTRY_HOST:-127.0.0.1}}:${{REGISTRY_PORT:-5000}}/{cleaned}-ssr:${{IMAGE_TAG:-latest}}
    user: "1000:1000"
    cap_drop:
      - ALL
    networks:
      - internal
    deploy:
      replicas: ${{SSR_REPLICAS:-1}}

  caddy:
    image: ${{REGISTRY_HOST:-127.0.0.1}}:${{REGISTRY_PORT:-5000}}/{cleaned}-caddy:${{IMAGE_TAG:-latest}}
    cap_drop:
      - ALL
    cap_add:
      - NET_BIND_SERVICE
    environment:
      DOMAIN: ${{DOMAIN:-localhost}}
      SERVER_PORT: ${{SERVER_PORT:-8000}}
    ports:
      - target: 80
        published: ${{CADDY_HTTP_PORT:-80}}
        protocol: tcp
        mode: host
      - target: 443
        published: ${{CADDY_HTTPS_PORT:-443}}
        protocol: tcp
        mode: host
    volumes:
      - caddy_data:/data
      - caddy_config:/config
    networks:
      - internal
    deploy:
      replicas: 1
      placement:
        constraints:
          - node.labels.crapload.edge == true

volumes:
  registry_data:
  postgres_data:
  valkey_data:
  caddy_data:
  caddy_config:

networks:
  internal:
    driver: overlay
    attachable: true
    driver_opts:
      encrypted: "true"
"""

    stack_dev_yml = """services:
  postgres:
    ports:
      - "${BIND_IP:-127.0.0.1}:${POSTGRES_HOST_PORT:-5432}:5432"

  valkey:
    ports:
      - "${BIND_IP:-127.0.0.1}:${REDIS_HOST_PORT:-6379}:6379"

  server:
    command: >
      uv run uvicorn server.app:app --host 0.0.0.0 --port ${SERVER_PORT:-8000} --reload
    ports:
      - "${BIND_IP:-127.0.0.1}:${SERVER_PORT:-8000}:${SERVER_PORT:-8000}"
    volumes:
      - ./server:/app/server
      - ./data:/app/data
    deploy:
      replicas: 1
      placement:
        constraints:
          - node.role == manager

  worker:
    volumes:
      - ./server:/app/server
      - ./data:/app/data
    deploy:
      replicas: 1
      placement:
        constraints:
          - node.role == manager
"""

    dockerfile = """FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN groupadd --gid 10001 app && useradd --uid 10001 --gid app --create-home app && pip install --no-cache-dir uv==0.6.14
WORKDIR /app
COPY pyproject.toml uv.lock* ./
RUN uv sync --no-dev
COPY server ./server
RUN mkdir -p /app/data/logs /app/data/mediafiles /app/data/staticfiles && chown -R app:app /app
USER app
EXPOSE 8000
"""

    caddy_dockerfile = """FROM oven/bun:1.2-alpine AS assets
WORKDIR /app/client
COPY client/package.json client/bun.lock* ./
RUN bun install
COPY client ./
RUN bun run build

FROM caddy:2-alpine
COPY Caddyfile /etc/caddy/Caddyfile
COPY --from=assets /app/client/dist /srv/static
"""

    ssr_dockerfile = """FROM oven/bun:1.2-alpine
WORKDIR /app/client
COPY client/package.json client/bun.lock* ./
RUN bun install
COPY client ./
RUN bun run build || true
USER 1000:1000
EXPOSE 4173
CMD ["bun", "run", "dev"]
"""

    caddyfile = """{
\tauto_https disable_redirects
}

{$DOMAIN:localhost} {
\tencode zstd gzip
\thandle /assets/* {
\t\troot * /srv/static
\t\tfile_server
\t}
\thandle {
\t\treverse_proxy server:{$SERVER_PORT:8000}
\t}
}
"""

    makefile = f""".PHONY: setup up up-ts dev down swarm-init swarm-join-cmd swarm-status scale sync-secrets logs migrations migrate rollback superuser seed generate test lint format check

setup:
\t@test -f .env || cp .env.example .env
\t@git config core.hooksPath .githooks || true
\t@uv sync

up:
\t@uv run crapload swarm up --stack {cleaned}

up-ts:
\t@uv run crapload swarm up --ts --stack {cleaned}

dev:
\t@uv run crapload swarm up --dev --stack {cleaned}

down:
\t@uv run crapload swarm down --stack {cleaned}

swarm-init:
\t@uv run crapload swarm init --stack {cleaned}

swarm-join-cmd:
\t@uv run crapload swarm join-command --role worker

swarm-status:
\t@uv run crapload swarm status

scale:
\t@uv run crapload swarm scale server=2

sync-secrets:
\t@uv run crapload swarm sync-secrets

logs:
\t@docker service logs -f --tail=100 {cleaned}_server

migrations:
\t@uv run crapload migrations

migrate:
\t@uv run crapload migrate

rollback:
\t@uv run crapload rollback

superuser:
\t@uv run crapload superuser

seed:
\t@uv run crapload seed

generate:
\t@uv run crapload generate

test:
\t@uv run pytest -v

lint:
\t@uv run ruff check server tests

format:
\t@uv run crapload format

check:
\t@uv run crapload format --check
\t@uv run crapload doctor --json >/dev/null
\t@uv run pytest -v
"""

    gitignore = """.env
.env.*
!.env.example
.venv/
__pycache__/
*.pyc
data/
node_modules/
client/dist/
.pytest_cache/
.ruff_cache/
"""

    pre_commit = """#!/usr/bin/env bash
set -euo pipefail
staged="$(git diff --cached --name-only --diff-filter=ACMR)"
for file in $staged; do
  case "$file" in
    .env|.env.*)
      if [ "$file" != ".env.example" ]; then
        echo "ERROR: Refusing to commit env file: $file" >&2
        exit 1
      fi
      ;;
  esac
done
"""

    commit_msg = """#!/usr/bin/env bash
set -euo pipefail
subject="$(head -n 1 "${1:?missing commit msg file}" | tr -d '\\r')"
pattern='^(feat|fix|docs|style|refactor|perf|test|build|ci|chore|ops|revert)(\\([a-z0-9._-]+\\))?!?: .{3,}$'
if [[ ! "$subject" =~ $pattern ]]; then
  echo "ERROR: Expected Conventional Commit subject (e.g. feat(api): add items)" >&2
  exit 1
fi
"""

    server_settings = """\"\"\"Application settings loader.\"\"\"

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from crapload.config import Settings

BASE_DIR = Path(__file__).resolve().parent.parent


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    \"\"\"Load and validate project Settings from .env files and environment.\"\"\"
    return Settings.from_env(base_dir=BASE_DIR)
"""

    server_models = """\"\"\"Project ORM models registry.\"\"\"

from __future__ import annotations

# Import app models here so migrations and schema introspection discover them.
"""

    server_views = f"""\"\"\"Core project views.\"\"\"

from __future__ import annotations

from typing import Any

from crapload.cbv import AllowAny, APIView
from crapload.http import JSONResponse, Request
from crapload.inertia import HeadMeta, PageView


class HomePageView(PageView):
    \"\"\"Root SSR/Inertia home page.\"\"\"

    permission_classes = (AllowAny,)
    component = "HomePage"

    async def get_props(self, request: Request, **kwargs: Any) -> dict[str, Any]:
        return {{"appName": "{cleaned}", "status": "ready"}}

    async def get_head(self, request: Request, props: dict[str, Any]) -> HeadMeta:
        return HeadMeta(title="{cleaned} — Crapload", description="Built with Crapload")


class StatusAPIView(APIView):
    \"\"\"Simple public status endpoint.\"\"\"

    permission_classes = (AllowAny,)

    async def get(self, request: Request, **kwargs: Any) -> JSONResponse:
        return JSONResponse({{"app": "{cleaned}", "ok": True}})
"""

    server_routes = """\"\"\"Explicit project URL routing.\"\"\"

from __future__ import annotations

from crapload.http import Router

from server.views import HomePageView, StatusAPIView

router = Router()
router.path("/", HomePageView.as_view(), name="home", methods=["GET"])
router.path("/api/status", StatusAPIView.as_view(), name="status", methods=["GET"])

# CRAPLOAD_SCAFFOLD_ROUTES
"""

    server_app = """\"\"\"ASGI application entrypoint.\"\"\"

from __future__ import annotations

from crapload.http import CraploadApp

import server.models  # noqa: F401
from server.routes import router
from server.settings import get_settings


def create_app() -> CraploadApp:
    \"\"\"Construct the configured CraploadApp instance.\"\"\"
    settings = get_settings()
    return CraploadApp(settings=settings, router=router)


app = create_app()
"""

    client_pkg = f"""{{
  "name": "{cleaned}-client",
  "private": true,
  "version": "0.1.0",
  "type": "module",
  "scripts": {{
    "dev": "vite",
    "build": "vite build",
    "format": "prettier --write src/",
    "format:check": "prettier --check src/",
    "typecheck": "vue-tsc --noEmit"
  }},
  "dependencies": {{
    "@crapload/client": "0.1.0",
    "@phosphor-icons/vue": "2.2.1",
    "@tailwindcss/vite": "4.3.5",
    "tailwindcss": "4.3.5",
    "vue": "3.5.46"
  }},
  "devDependencies": {{
    "@vitejs/plugin-vue": "6.0.11",
    "prettier": "3.10.1",
    "typescript": "6.0.3",
    "vite": "8.4.0",
    "vue-tsc": "3.3.14"
  }}
}}
"""

    client_html = f"""<!doctype html>
<html lang="en">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <title>{cleaned}</title>
  </head>
  <body>
    <div id="app"></div>
    <script type="module" src="/src/main.ts"></script>
  </body>
</html>
"""

    client_tsconfig = """{
  "compilerOptions": {
    "target": "ES2022",
    "module": "ESNext",
    "moduleResolution": "bundler",
    "strict": true,
    "jsx": "preserve",
    "resolveJsonModule": true,
    "isolatedModules": true,
    "noEmit": true,
    "paths": {
      "@/*": ["./src/*"],
      "@backend": ["./src/generated/backend.ts"]
    }
  },
  "include": ["src/**/*.ts", "src/**/*.vue"]
}
"""

    client_vite = """import { fileURLToPath, URL } from 'node:url'
import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import tailwindcss from '@tailwindcss/vite'

const host = process.env.CLIENT_HOST || '127.0.0.1'
const port = Number(process.env.CLIENT_PORT || 5173)
const serverHost = process.env.SERVER_HOST || '127.0.0.1'
const serverPort = Number(process.env.SERVER_PORT || 8000)

export default defineConfig({
  plugins: [vue(), tailwindcss()],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
      '@backend': fileURLToPath(new URL('./src/generated/backend.ts', import.meta.url)),
    },
  },
  server: {
    host,
    port,
    proxy: {
      '/api': `http://${serverHost}:${serverPort}`,
      '/_crapload': `http://${serverHost}:${serverPort}`,
    },
  },
})
"""

    client_css = """@import "tailwindcss";
"""

    client_main = """import { createCraploadApp } from '@crapload/client'
import './style.css'
import App from './App.vue'

const pages = import.meta.glob('./pages/**/*.vue')
createCraploadApp({ rootComponent: App, pages }).mount('#app')
"""

    client_app_vue = """<template>
  <slot />
</template>
"""

    client_home_vue = """<script setup lang="ts">
import { Card } from '@crapload/client'

defineProps<{
  appName: string
  status: string
}>()
</script>

<template>
  <main class="mx-auto max-w-3xl p-6">
    <Card>
      <h1 class="text-2xl font-bold">{{ appName }}</h1>
      <p class="mt-2 text-sm opacity-80">Crapload app status: {{ status }}</p>
    </Card>
  </main>
</template>
"""

    client_backend_ts = """/* Auto-generated by `crapload generate`. */
export function createBackend() {
  return {} as const
}
"""

    test_app_py = f"""\"\"\"Smoke tests for {cleaned} ASGI application.\"\"\"

from __future__ import annotations

import pytest
from crapload.testing import TestClient

from server.app import create_app


@pytest.mark.asyncio
async def test_status_endpoint() -> None:
    app = create_app()
    async with TestClient(app) as client:
        resp = await client.get("/api/status")
        assert resp.status_code == 200
        assert resp.json()["ok"] is True
"""

    _write_file(root / ".env.example", env_example)
    _write_file(root / ".env", env_local)
    _write_file(root / ".gitignore", gitignore)
    _write_file(root / "pyproject.toml", pyproject)
    _write_file(root / "docker-compose.yml", compose_yml)
    _write_file(root / "docker-stack.yml", stack_yml)
    _write_file(root / "docker-stack.dev.yml", stack_dev_yml)
    _write_file(root / "Dockerfile", dockerfile)
    _write_file(root / "Dockerfile.caddy", caddy_dockerfile)
    _write_file(root / "Dockerfile.ssr", ssr_dockerfile)
    _write_file(root / "Caddyfile", caddyfile)
    _write_file(root / "Makefile", makefile)
    _write_file(root / "AGENTS.md", _load_agents_template(cleaned))

    for ops_name in ("provision.sh", "deploy.sh", "backup.sh", "swarm.sh"):
        for candidate in (
            Path(__file__).resolve().parent / "templates" / "ops" / ops_name,
            Path(__file__).resolve().parents[4] / "ops" / ops_name,
        ):
            if candidate.is_file():
                _write_file(
                    root / "ops" / ops_name,
                    candidate.read_text(encoding="utf-8"),
                    executable=True,
                )
                break
    agent_plugin_json = """{
  "name": "crapload-app",
  "description": "Crapload stdio MCP server and workflow integration for this application."
}
"""
    agent_mcp_json = """{
  "mcpServers": {
    "crapload": {
      "command": "uv",
      "args": ["run", "crapload", "mcp"]
    }
  }
}
"""
    _write_file(root / ".agents" / "plugins" / "crapload-app" / "plugin.json", agent_plugin_json)
    _write_file(root / ".agents" / "plugins" / "crapload-app" / "mcp_config.json", agent_mcp_json)
    _write_file(root / ".githooks" / "pre-commit", pre_commit, executable=True)
    _write_file(root / ".githooks" / "commit-msg", commit_msg, executable=True)

    _write_file(root / "server" / "__init__.py", "")
    _write_file(root / "server" / "settings.py", server_settings)
    _write_file(root / "server" / "models.py", server_models)
    _write_file(root / "server" / "views.py", server_views)
    _write_file(root / "server" / "routes.py", server_routes)
    _write_file(root / "server" / "app.py", server_app)
    _write_file(root / "server" / "apps" / "__init__.py", "")

    _write_file(root / "client" / "package.json", client_pkg)
    _write_file(root / "client" / "index.html", client_html)
    _write_file(root / "client" / "tsconfig.json", client_tsconfig)
    _write_file(root / "client" / "vite.config.ts", client_vite)
    _write_file(root / "client" / "src" / "style.css", client_css)
    _write_file(root / "client" / "src" / "main.ts", client_main)
    _write_file(root / "client" / "src" / "App.vue", client_app_vue)
    _write_file(root / "client" / "src" / "pages" / "HomePage.vue", client_home_vue)
    _write_file(root / "client" / "src" / "generated" / "backend.ts", client_backend_ts)

    _write_file(root / "tests" / "__init__.py", "")
    _write_file(root / "tests" / "test_app.py", test_app_py)

    if with_git:
        git_bin = shutil.which("git")
        if git_bin:
            subprocess.run([git_bin, "init", "-q"], cwd=root, check=False)
            subprocess.run(
                [git_bin, "config", "core.hooksPath", ".githooks"],
                cwd=root,
                check=False,
            )

    return root


def scaffold_app(app_name: str, root_dir: Path | str = ".") -> Path:
    """Create a modular vertical-slice app under ``server/apps/<app_name>/``."""
    snake = _to_snake(app_name)
    pascal = _to_pascal(snake)
    root = Path(root_dir).resolve()
    app_dir = root / "server" / "apps" / snake
    if app_dir.exists() and any(app_dir.iterdir()):
        raise ScaffoldError(f"App directory already exists and is not empty: {app_dir}")

    _write_file(root / "server" / "apps" / "__init__.py", "")
    _write_file(app_dir / "__init__.py", f'"""{pascal} application slice."""\n')
    _write_file(
        app_dir / "models.py",
        '"""ORM models for '
        + snake
        + '."""\n\nfrom __future__ import annotations\n\nfrom crapload.orm import BaseModel, Field\n',
    )
    _write_file(
        app_dir / "schemas.py",
        '"""Request and response schemas for '
        + snake
        + '."""\n\nfrom __future__ import annotations\n\nfrom crapload.cbv import Schema\n',
    )
    _write_file(
        app_dir / "services.py",
        '"""Domain services and transactional use-cases for '
        + snake
        + '.\n\nKeep business logic here so views stay thin and cross-slice imports remain clean.\n"""\n\nfrom __future__ import annotations\n',
    )
    _write_file(
        app_dir / "views.py",
        '"""Thin class-based views for '
        + snake
        + ' delegating domain logic to services."""\n\nfrom __future__ import annotations\n\nfrom crapload.cbv import ResourceView\n',
    )
    _write_file(
        app_dir / "routes.py",
        '"""URL routes for '
        + snake
        + '."""\n\nfrom __future__ import annotations\n\nfrom crapload.http import Router\n\nrouter = Router()\n',
    )
    _write_file(
        app_dir / "admin.py",
        '"""Admin registration for '
        + snake
        + '."""\n\nfrom __future__ import annotations\n\nfrom crapload.admin import ModelAdmin, admin_site\n',
    )
    _write_file(
        app_dir / "tests.py",
        f'"""Tests for {snake} app."""\n\nfrom __future__ import annotations\n',
    )
    return app_dir


_FIELD_DEFINITIONS: dict[str, dict[str, Any]] = {
    "str": {
        "py_type": "str",
        "orm_expr": "Field(max_length=255)",
        "schema_in": "str",
        "schema_out": "str",
        "imports": (),
        "sample_val": '"Sample value"',
        "ts_input": "text",
    },
    "text": {
        "py_type": "str",
        "orm_expr": 'Field(default="")',
        "schema_in": 'str = ""',
        "schema_out": "str",
        "imports": (),
        "sample_val": '"Sample text"',
        "ts_input": "textarea",
    },
    "slug": {
        "py_type": "str",
        "orm_expr": "Field(max_length=160, unique=True, index=True)",
        "schema_in": "str",
        "schema_out": "str",
        "imports": (),
        "sample_val": '"sample-slug"',
        "ts_input": "text",
    },
    "email": {
        "py_type": "str",
        "orm_expr": "EmailField(unique=True)",
        "schema_in": "EmailStr",
        "schema_out": "str",
        "imports": ("EmailField",),
        "sample_val": '"user@example.com"',
        "ts_input": "email",
    },
    "int": {
        "py_type": "int",
        "orm_expr": "Field(default=0)",
        "schema_in": "int = 0",
        "schema_out": "int",
        "imports": (),
        "sample_val": "1",
        "ts_input": "number",
    },
    "float": {
        "py_type": "float",
        "orm_expr": "Field(default=0.0)",
        "schema_in": "float = 0.0",
        "schema_out": "float",
        "imports": (),
        "sample_val": "1.0",
        "ts_input": "number",
    },
    "bool": {
        "py_type": "bool",
        "orm_expr": "Field(default=False)",
        "schema_in": "bool = False",
        "schema_out": "bool",
        "imports": (),
        "sample_val": "True",
        "ts_input": "checkbox",
    },
    "json": {
        "py_type": "dict[str, Any]",
        "orm_expr": "JSONField(default_factory=dict)",
        "schema_in": "dict[str, Any] | None = None",
        "schema_out": "dict[str, Any]",
        "imports": ("JSONField",),
        "sample_val": "{}",
        "ts_input": "json",
    },
    "vector": {
        "py_type": "list[float] | None",
        "orm_expr": "VectorField(dimensions=1536, nullable=True)",
        "schema_in": "list[float] | None = None",
        "schema_out": "list[float] | None",
        "imports": ("VectorField",),
        "sample_val": "None",
        "ts_input": "json",
    },
    "fts": {
        "py_type": "str",
        "orm_expr": "SearchVectorField()",
        "schema_in": 'str = ""',
        "schema_out": "str",
        "imports": ("SearchVectorField",),
        "sample_val": '""',
        "ts_input": "text",
    },
    "datetime": {
        "py_type": "datetime.datetime | None",
        "orm_expr": "Field(nullable=True, default=None)",
        "schema_in": "datetime.datetime | None = None",
        "schema_out": "datetime.datetime | None",
        "imports": (),
        "sample_val": "None",
        "ts_input": "text",
    },
}


def _wire_resource_into_project(root: Path, slice_name: str, plural: str) -> None:
    """Register newly scaffolded app models and routes into project entrypoints if present."""
    server_models = root / "server" / "models.py"
    if server_models.is_file():
        import_line = f"from server.apps.{slice_name}.models import *  # noqa: F401,F403\n"
        text = server_models.read_text(encoding="utf-8")
        if import_line.strip() not in text:
            server_models.write_text(text.rstrip() + "\n" + import_line, encoding="utf-8")

    server_routes = root / "server" / "routes.py"
    if server_routes.is_file():
        text = server_routes.read_text(encoding="utf-8")
        router_alias = f"{slice_name}_router"
        import_stmt = f"from server.apps.{slice_name}.routes import router as {router_alias}"
        include_stmt = f'router.include("/api/{plural}", {router_alias}, namespace="{plural}")'
        if import_stmt not in text:
            lines = text.splitlines()
            if "# CRAPLOAD_SCAFFOLD_IMPORTS" in lines:
                imp_idx = lines.index("# CRAPLOAD_SCAFFOLD_IMPORTS")
                lines.insert(imp_idx, import_stmt)
            else:
                insert_at = next(
                    (i for i, ln in enumerate(lines) if ln.startswith("from server.")),
                    next((i for i, ln in enumerate(lines) if ln.startswith("router = ")), 0),
                )
                lines.insert(insert_at, import_stmt)
            if "# CRAPLOAD_SCAFFOLD_ROUTES" in lines:
                idx = lines.index("# CRAPLOAD_SCAFFOLD_ROUTES")
                lines.insert(idx, include_stmt)
            else:
                lines.append(include_stmt)
            server_routes.write_text("\n".join(lines) + "\n", encoding="utf-8")


def scaffold_resource(
    name: str,
    fields: Sequence[tuple[str, str]],
    root_dir: Path | str = ".",
    *,
    soft_delete: bool = False,
) -> dict[str, Path]:
    """Generate ORM model, Admin, ResourceView, Schemas, Vue page, and pytest test."""
    snake = _to_snake(name)
    pascal = _to_pascal(snake)
    plural = _pluralize(snake)
    root = Path(root_dir).resolve()

    app_dir = root / "server" / "apps" / snake
    app_dir.mkdir(parents=True, exist_ok=True)
    _write_file(root / "server" / "apps" / "__init__.py", "")

    base_model = "SoftDeleteModel" if soft_delete else "BaseModel"
    orm_imports: set[str] = {base_model, "Field"}
    needs_model_datetime = False
    needs_any = False
    needs_email_str = False
    needs_user_fk = False

    model_lines: list[str] = []
    schema_in_lines: list[str] = []
    schema_out_lines: list[str] = [
        "    id: str",
        "    created_at: datetime.datetime",
        "    updated_at: datetime.datetime",
    ]
    sample_kwargs: list[str] = []
    form_fields: list[tuple[str, str]] = []

    for fname, ftype in fields:
        if ftype == "fk":
            orm_imports.add("ForeignKey")
            needs_user_fk = True
            model_lines.append(f'    {fname}: User = ForeignKey(User, on_delete="CASCADE")')
            schema_in_lines.append(f"    {fname}_id: str")
            schema_out_lines.append(f"    {fname}_id: str")
            sample_kwargs.append(f'"{fname}_id": user.pk')
            form_fields.append((f"{fname}_id", "text"))
            continue

        spec = _FIELD_DEFINITIONS.get(ftype)
        if spec is None:
            valid = ", ".join(sorted([*_FIELD_DEFINITIONS.keys(), "fk"]))
            raise ScaffoldError(f"Unsupported field type {ftype!r} (valid: {valid})")

        for imp in spec["imports"]:
            orm_imports.add(imp)
        if ftype == "datetime":
            needs_model_datetime = True
        if ftype == "json":
            needs_any = True
        if ftype == "email":
            needs_email_str = True

        model_lines.append(f"    {fname}: {spec['py_type']} = {spec['orm_expr']}")
        schema_in_lines.append(f"    {fname}: {spec['schema_in']}")
        schema_out_lines.append(f"    {fname}: {spec['schema_out']}")
        sample_kwargs.append(f'"{fname}": {spec["sample_val"]}')
        form_fields.append((fname, spec["ts_input"]))

    if not model_lines:
        model_lines.append("    name: str = Field(max_length=255)")
        schema_in_lines.append("    name: str")
        schema_out_lines.append("    name: str")
        sample_kwargs.append('"name": "Sample item"')
        form_fields.append(("name", "text"))

    # 1. models.py
    model_header_lines = [
        f'"""ORM model for {pascal}."""',
        "",
        "from __future__ import annotations",
        "",
    ]
    if needs_model_datetime:
        model_header_lines.append("import datetime")
    if needs_any:
        model_header_lines.append("from typing import Any")
    if needs_model_datetime or needs_any:
        model_header_lines.append("")
    model_header_lines.append(f"from crapload.orm import {', '.join(sorted(orm_imports))}")
    if needs_user_fk:
        model_header_lines.append("from crapload.rbac import User")
    model_header_lines.extend(
        ["", "", f"class {pascal}({base_model}):", f'    """Persisted {pascal} record."""', ""]
    )
    models_py = "\n".join([*model_header_lines, *model_lines, ""])

    # 2. schemas.py
    schema_header = [
        f'"""Validation schemas for {pascal}."""',
        "",
        "from __future__ import annotations",
        "",
        "import datetime",
    ]
    if needs_any:
        schema_header.append("from typing import Any")
    cbv_imports = ["EmailStr", "Schema"] if needs_email_str else ["Schema"]
    schema_header.extend(["", f"from crapload.cbv import {', '.join(cbv_imports)}"])
    schemas_py = "\n".join(
        [
            *schema_header,
            "",
            "",
            f"class {pascal}In(Schema):",
            f'    """Input payload for creating or updating {pascal}."""',
            "",
            *schema_in_lines,
            "",
            "",
            f"class {pascal}Out(Schema):",
            f'    """Serialized output representation of {pascal}."""',
            "",
            *schema_out_lines,
            "",
        ]
    )

    # 3. services.py (thin-view domain logic boundary)
    services_py = f'''"""Domain services for {pascal} (keeps views thin and slices decoupled)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from server.apps.{snake}.models import {pascal}

if TYPE_CHECKING:
    from crapload.db.pool import DatabasePool


async def create_{snake}(data: dict[str, Any], *, db: DatabasePool | None = None) -> {pascal}:
    """Validate and persist a new {pascal} record via service layer."""
    return await {pascal}.objects.create(db=db, **data)


async def delete_{snake}(instance: {pascal}, *, db: DatabasePool | None = None) -> None:
    """Delete (or soft-delete) a {pascal} record via service layer."""
    await instance.delete(db=db)
'''

    # 4. views.py (thin HTTP / CBV controller delegating to services.py)
    views_py = f'''"""Thin API ResourceView for {pascal} delegating domain mutations to services."""

from __future__ import annotations

from typing import Any

from crapload.cbv import IsAuthenticated, ResourceView

from server.apps.{snake}.models import {pascal}
from server.apps.{snake}.schemas import {pascal}In, {pascal}Out
from server.apps.{snake}.services import create_{snake}, delete_{snake}


class {pascal}View(ResourceView):
    """RESTful collection and detail view for {pascal}."""

    model = {pascal}
    input_schema = {pascal}In
    output_schema = {pascal}Out
    permission_classes = (IsAuthenticated,)
    invalidate_channels = ("{plural}",)

    async def perform_create(self, data: dict[str, Any]) -> {pascal}:
        return await create_{snake}(data, db=self.get_db())

    async def perform_destroy(self, instance: {pascal}) -> None:
        await delete_{snake}(instance, db=self.get_db())
'''

    # 4. routes.py
    routes_py = f'''"""URL routes for {pascal}."""

from __future__ import annotations

from crapload.http import Router

from server.apps.{snake}.views import {pascal}View

router = Router()
router.path("/", {pascal}View.as_view(), name="{plural}-list", methods=["GET", "POST"])
router.path(
    "/<ulid:pk>",
    {pascal}View.as_view(),
    name="{plural}-detail",
    methods=["GET", "PUT", "PATCH", "DELETE"],
)
'''

    # 5. admin.py
    display_cols = [f'"{f[0]}"' for f in form_fields[:4]]
    admin_py = f'''"""Admin configuration for {pascal}."""

from __future__ import annotations

from crapload.admin import ModelAdmin, admin_site

from server.apps.{snake}.models import {pascal}


@admin_site.register({pascal})
class {pascal}Admin(ModelAdmin):
    """Admin console settings for {pascal}."""

    list_display = ("id", {", ".join(display_cols)}, "created_at")
'''

    # 6. Vue 3 Page component
    def _ts_default(kind: str) -> str:
        if kind == "checkbox":
            return "false"
        if kind == "number":
            return "0"
        return "''"

    ts_form_defaults = "\n".join(f"  {fname}: {_ts_default(kind)}," for fname, kind in form_fields)
    vue_inputs = "\n".join(
        f"""        <div class="flex flex-col gap-1">
          <label class="text-xs font-medium uppercase tracking-wide">{fname}</label>
          <Input v-model="form.{fname}" placeholder="{fname}" />
        </div>"""
        for fname, _ in form_fields
    )
    vue_page = f"""<script setup lang="ts">
import {{ reactive }} from 'vue'
import {{ Button, Card, Input, Spinner, useMutation, useQuery }} from '@crapload/client'
import {{ createBackend }} from '@backend'

const backend = createBackend() as Record<string, any>
const resource = backend.{plural}

const {{ data, isLoading, refetch }} = useQuery(
  ['{plural}', 'list'],
  () => (resource?.list ? resource.list() : Promise.resolve({{ items: [] }})),
)

const form = reactive({{
{ts_form_defaults}
}})

const createItem = useMutation(
  (payload: Record<string, unknown>) =>
    resource?.create ? resource.create(payload) : Promise.resolve(payload),
  {{
    onSuccess: async () => {{
      await refetch()
    }},
  }},
)

function submit() {{
  createItem.mutate({{ ...form }})
}}
</script>

<template>
  <main class="mx-auto max-w-4xl space-y-6 p-6">
    <header class="flex items-center justify-between">
      <h1 class="text-2xl font-bold">{pascal}s</h1>
      <Button @click="refetch">Refresh</Button>
    </header>

    <Card>
      <form class="space-y-4" @submit.prevent="submit">
{vue_inputs}
        <Button type="submit" :disabled="createItem.isLoading.value">
          Create {pascal}
        </Button>
      </form>
    </Card>

    <Card>
      <div v-if="isLoading" class="flex justify-center py-6">
        <Spinner />
      </div>
      <ul v-else class="divide-y">
        <li
          v-for="item in (data?.items ?? [])"
          :key="item.id"
          class="py-3 text-sm"
        >
          {{ item }}
        </li>
      </ul>
    </Card>
  </main>
</template>
"""

    # 7. Pytest stub
    test_py = f'''"""Unit and ASGI tests for {pascal}."""

from __future__ import annotations

import pytest
from crapload.testing import ModelFactory, TestClient

from server.app import create_app
from server.apps.{snake}.models import {pascal}


class {pascal}Factory(ModelFactory[{pascal}]):
    """Deterministic test factory for {pascal}."""

    model = {pascal}


def test_{snake}_factory_build() -> None:
    instance = {pascal}Factory.build()
    assert isinstance(instance, {pascal})
    assert instance.pk is not None


@pytest.mark.asyncio
async def test_{snake}_requires_auth() -> None:
    app = create_app()
    async with TestClient(app) as client:
        resp = await client.get("/api/{plural}/")
        assert resp.status_code in {{401, 403}}
'''

    models_path = app_dir / "models.py"
    schemas_path = app_dir / "schemas.py"
    services_path = app_dir / "services.py"
    views_path = app_dir / "views.py"
    routes_path = app_dir / "routes.py"
    admin_path = app_dir / "admin.py"
    vue_path = root / "client" / "src" / "pages" / f"{pascal}Page.vue"
    test_path = root / "tests" / f"test_{snake}.py"

    _write_file(app_dir / "__init__.py", f'"""{pascal} resource slice."""\n')
    _write_file(models_path, models_py)
    _write_file(schemas_path, schemas_py)
    _write_file(services_path, services_py)
    _write_file(views_path, views_py)
    _write_file(routes_path, routes_py)
    _write_file(admin_path, admin_py)
    _write_file(vue_path, vue_page)
    _write_file(test_path, test_py)

    _wire_resource_into_project(root, snake, plural)

    return {
        "models": models_path,
        "schemas": schemas_path,
        "services": services_path,
        "views": views_path,
        "routes": routes_path,
        "admin": admin_path,
        "vue": vue_path,
        "test": test_path,
    }


__all__ = [
    "ScaffoldError",
    "parse_field_specs",
    "scaffold_app",
    "scaffold_project",
    "scaffold_resource",
]
