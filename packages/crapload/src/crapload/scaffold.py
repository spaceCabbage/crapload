"""Project, vertical-slice app, and fullstack resource scaffolder."""

from __future__ import annotations

import json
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


DEFAULT_GITHUB_REPO = "https://github.com/spaceCabbage/crapload.git"


def _resolve_client_pkg_source() -> Path:
    """Locate the bundled ``@crapload/client`` template or monorepo source directory."""
    pkg_dir = Path(__file__).resolve().parent
    candidates = [
        pkg_dir / "templates" / "client_pkg",
        pkg_dir.parents[3] / "packages" / "crapload-client",
    ]
    for candidate in candidates:
        if (candidate / "package.json").is_file() and (candidate / "src").is_dir():
            return candidate
    raise ScaffoldError("Bundled @crapload/client package source was not found")


def _client_release_url(tag: str, repo_url: str | None = None) -> str:
    cleaned_tag = tag.strip()
    if not cleaned_tag:
        raise ScaffoldError("Release tag cannot be empty")
    normalized_tag = cleaned_tag if cleaned_tag.startswith("v") else f"v{cleaned_tag}"
    ver = normalized_tag.lstrip("v")
    base_repo = (repo_url or DEFAULT_GITHUB_REPO).rstrip("/")
    if base_repo.endswith(".git"):
        base_repo = base_repo[:-4]
    return f"{base_repo}/releases/download/{normalized_tag}/crapload-client-{ver}.tgz"


def vendor_client_package(dest_dir: Path | str) -> Path:
    """Copy the bundled ``@crapload/client`` runtime & UI kit into ``dest_dir``."""
    source = _resolve_client_pkg_source()
    target = Path(dest_dir).resolve()
    target.mkdir(parents=True, exist_ok=True)

    for fname in ("package.json", "tsconfig.json", "vite.config.ts"):
        src_file = source / fname
        if src_file.is_file():
            shutil.copy2(src_file, target / fname)

    src_tree = source / "src"
    dest_tree = target / "src"
    if dest_tree.exists():
        shutil.rmtree(dest_tree)
    shutil.copytree(
        src_tree,
        dest_tree,
        ignore=shutil.ignore_patterns("node_modules", "dist", ".DS_Store"),
    )
    return target


def upgrade_client_package(
    project_root: Path | str = ".",
    *,
    release: str | None = None,
    repo_url: str | None = None,
) -> dict[str, str]:
    """Upgrade ``@crapload/client`` in an app project (re-vendor from wheel or pin a Release URL)."""
    root = Path(project_root).resolve()
    pkg_json_path = root / "client" / "package.json"
    if not pkg_json_path.is_file():
        raise ScaffoldError(f"client/package.json not found in {root}")

    data = json.loads(pkg_json_path.read_text(encoding="utf-8"))
    deps = data.setdefault("dependencies", {})
    if release:
        target_spec = _client_release_url(release, repo_url=repo_url)
        deps["@crapload/client"] = target_spec
        mode = "release"
        location = target_spec
    else:
        vendor_dir = root / "client" / "vendor" / "crapload-client"
        vendor_client_package(vendor_dir)
        deps["@crapload/client"] = "file:./vendor/crapload-client"
        mode = "vendored"
        location = str(vendor_dir)

    pkg_json_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return {"mode": mode, "spec": deps["@crapload/client"], "location": location}


def scaffold_project(
    name: str,
    target_dir: Path | str | None = None,
    *,
    with_git: bool = True,
    repo_url: str | None = None,
    from_git: bool = True,
    client_release: str | None = None,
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
    agent_token = secrets.token_urlsafe(32)
    reg_password = secrets.token_urlsafe(24)
    field_enc_key = secrets.token_urlsafe(32)

    env_example = f"""PROJECT_NAME={cleaned}
ENVIRONMENT=development
DEBUG=true
DOMAIN=localhost
SECRET_KEY=replace-with-32-plus-char-random-secret

# Network & Port Overrides (default private loopback; 'make up ts' serves over Tailscale)
BIND_IP=127.0.0.1
CADDY_HTTP_BIND=127.0.0.1
CADDY_HTTPS_BIND=127.0.0.1
SERVER_HOST=0.0.0.0
SERVER_PORT=8000
CLIENT_HOST=0.0.0.0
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
CADDY_TS_PORT=8080
TS_HTTPS_PORT=443
TS_SERVE_HOST=
LAN_HOST=
TUNNEL_HOST=

# Feature Toggles & Gemini AI Service Layer (opt out of multi-tenancy with false)
MULTI_TENANCY_ENABLED=true
AUTH_ALLOW_REGISTRATION=true
AUTH_ALLOW_PASSWORD_RESET=true
AI_PROVIDER=gemini
AI_MODEL=
GEMINI_API_KEY=
FIELD_ENCRYPTION_KEY=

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

    env_local = (
        env_example.replace(
            "SECRET_KEY=replace-with-32-plus-char-random-secret",
            f"SECRET_KEY={secret_key}",
        )
        .replace("SWARM_AGENT_TOKEN=", f"SWARM_AGENT_TOKEN={agent_token}")
        .replace("REGISTRY_PASSWORD=", f"REGISTRY_PASSWORD={reg_password}")
        .replace("FIELD_ENCRYPTION_KEY=", f"FIELD_ENCRYPTION_KEY={field_enc_key}")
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

[dependency-groups]
dev = [
  "pytest==9.2.0",
  "pytest-asyncio==1.5.0",
  "ruff==0.17.6",
]
{uv_sources_block}
[tool.hatch.build.targets.wheel]
packages = ["server"]

[tool.pytest.ini_options]
testpaths = ["tests"]
pythonpath = ["."]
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
    image: pgvector/pgvector:pg17
    restart: unless-stopped
    environment:
      POSTGRES_DB: ${{POSTGRES_DB:-{slug}}}
      POSTGRES_USER: ${{POSTGRES_USER:-{slug}}}
      POSTGRES_PASSWORD: ${{POSTGRES_PASSWORD:-{slug}}}
    volumes:
      - postgres_data:/var/lib/postgresql/data
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U $${{POSTGRES_USER:-{slug}}}"]
      interval: 5s
      timeout: 5s
      retries: 10

  valkey:
    image: valkey/valkey:8-alpine
    restart: unless-stopped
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
      SERVER_HOST: 0.0.0.0
      SERVER_PORT: ${{SERVER_PORT:-8000}}
      CRAPLOAD_AUTO_CONNECT: "1"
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
    environment:
      DOMAIN: ${{DOMAIN:-localhost}}
      ENVIRONMENT: ${{ENVIRONMENT:-production}}
      SERVER_PORT: ${{SERVER_PORT:-8000}}
      CLIENT_PORT: ${{CLIENT_PORT:-5173}}
      CADDY_TS_PORT: ${{CADDY_TS_PORT:-8080}}
    ports:
      - "${{CADDY_HTTP_BIND:-127.0.0.1}}:${{CADDY_HTTP_PORT:-80}}:80"
      - "${{CADDY_HTTPS_BIND:-127.0.0.1}}:${{CADDY_HTTPS_PORT:-443}}:443"
    volumes:
      - ./Caddyfile:/etc/caddy/Caddyfile:ro
      - ./data/logs:/data/logs

volumes:
  postgres_data:
  valkey_data:
"""

    compose_dev_yml = """services:
  postgres:
    ports:
      - "127.0.0.1:${POSTGRES_HOST_PORT:-5432}:5432"

  valkey:
    ports:
      - "127.0.0.1:${REDIS_HOST_PORT:-6379}:6379"

  server:
    pull_policy: build
    environment:
      DEBUG: "true"
      ENVIRONMENT: development
    command: >
      uv run uvicorn server.app:app --host 0.0.0.0 --port ${SERVER_PORT:-8000} --reload
    ports:
      - "127.0.0.1:${SERVER_PORT:-8000}:${SERVER_PORT:-8000}"
    volumes:
      - ./server:/app/server
      - ./VERSION:/app/VERSION:ro
      - ./data:/app/data

  ssr:
    pull_policy: build
    ports:
      - "127.0.0.1:${CLIENT_PORT:-5173}:${CLIENT_PORT:-5173}"
    environment:
      CLIENT_HOST: 0.0.0.0
      CLIENT_PORT: ${CLIENT_PORT:-5173}
      SERVER_HOST: server
      SERVER_PORT: ${SERVER_PORT:-8000}
      CHOKIDAR_USEPOLLING: "true"
    command: ["bun", "run", "dev", "--host", "0.0.0.0", "--port", "${CLIENT_PORT:-5173}"]
    volumes:
      - ./client/src:/app/client/src:ro
      - ./VERSION:/app/VERSION:ro

  caddy:
    pull_policy: build
    environment:
      ENVIRONMENT: development
      CLIENT_PORT: ${CLIENT_PORT:-5173}
      LAN_HOST: ${LAN_HOST:-lan.invalid}
      TS_SERVE_HOST: ${TS_SERVE_HOST:-ts.invalid}
      TUNNEL_HOST: ${TUNNEL_HOST:-tunnel.invalid}
      CADDY_TS_PORT: ${CADDY_TS_PORT:-8080}
    ports:
      - "127.0.0.1:${CADDY_TS_PORT:-8080}:${CADDY_TS_PORT:-8080}"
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
    user: "0:0"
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
      - app_data:/app/data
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
      - app_data:/app/data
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
      - app_data:/app/data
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
  app_data:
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
  server:
    command: >
      uv run uvicorn server.app:app --host 0.0.0.0 --port ${SERVER_PORT:-8000} --reload
    ports:
      - target: ${SERVER_PORT:-8000}
        published: ${SERVER_PORT:-8000}
        protocol: tcp
        mode: host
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

    vendor_copy_step = "" if client_release else "COPY client/vendor ./vendor\n"

    dockerfile = """FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/* && \
    groupadd --gid 10001 app && useradd --uid 10001 --gid app --create-home app && \
    pip install --no-cache-dir uv==0.6.14
WORKDIR /app
COPY pyproject.toml uv.lock* VERSION ./
RUN uv sync --no-dev --no-install-project
COPY server ./server
RUN uv sync --no-dev
RUN mkdir -p /app/data/logs /app/data/mediafiles /app/data/staticfiles && chown -R app:app /app
USER 10001:10001
EXPOSE 8000
"""

    caddy_dockerfile = f"""FROM oven/bun:1.2-alpine AS assets
WORKDIR /app/client
COPY client/package.json client/bun.lock* ./
{vendor_copy_step}RUN bun install
COPY client ./
RUN bun run build

FROM caddy:2-alpine
COPY Caddyfile /etc/caddy/Caddyfile
COPY --from=assets /app/client/dist /srv/static
"""

    ssr_dockerfile = f"""FROM oven/bun:1.2-alpine
WORKDIR /app/client
COPY client/package.json client/bun.lock* ./
{vendor_copy_step}RUN bun install
COPY client ./
RUN chown -R 1000:1000 /app/client
USER 1000:1000
EXPOSE 4173
CMD ["bun", "run", "ssr"]
"""

    caddyfile = """{
\tauto_https disable_redirects
\tdefault_sni {$LAN_HOST:localhost}
}

(security_headers) {
\theader {
\t\tX-Content-Type-Options "nosniff"
\t\tX-Frame-Options "DENY"
\t\tReferrer-Policy "strict-origin-when-cross-origin"
\t\t-Server
\t}
}

(caddy_access_log) {
\tlog {
\t\toutput file /data/logs/caddy.log {
\t\t\tmode 0644
\t\t\troll_size 25mb
\t\t\troll_keep 5
\t\t}
\t\tformat filter {
\t\t\trequest>headers>Authorization delete
\t\t\trequest>headers>Cookie delete
\t\t\tresp_headers>Set-Cookie delete
\t\t}
\t}
}

(site_routes) {
\tencode zstd gzip
\thandle /caddy-health {
\t\trespond "OK" 200
\t}
\t@vite_dev {
\t\texpression {env.ENVIRONMENT} == "development"
\t\tpath /@vite/* /@fs/* /@id/* /src/* /node_modules/* /*.hot-update.*
\t}
\thandle @vite_dev {
\t\treverse_proxy ssr:{$CLIENT_PORT:5173} {
\t\t\theader_up Host {host}
\t\t\theader_up X-Real-IP {remote_host}
\t\t}
\t}
\t@vite_hmr {
\t\texpression {env.ENVIRONMENT} == "development"
\t\theader Connection *Upgrade*
\t\theader Upgrade websocket
\t\tnot path /ws /ws/*
\t}
\thandle @vite_hmr {
\t\treverse_proxy ssr:{$CLIENT_PORT:5173} {
\t\t\theader_up Host {host}
\t\t\theader_up X-Real-IP {remote_host}
\t\t}
\t}
\thandle /assets/* {
\t\t@dev_assets expression {env.ENVIRONMENT} == "development"
\t\treverse_proxy @dev_assets ssr:{$CLIENT_PORT:5173}
\t\t@prod_assets expression {env.ENVIRONMENT} != "development"
\t\thandle @prod_assets {
\t\t\troot * /srv/static
\t\t\tfile_server
\t\t}
\t}
\thandle {
\t\treverse_proxy server:{$SERVER_PORT:8000} {
\t\t\tflush_interval -1
\t\t\theader_up X-Real-IP {remote_host}
\t\t}
\t}
}

{$DOMAIN:localhost}, http://127.0.0.1 {
\timport caddy_access_log
\timport security_headers
\timport site_routes
}

{$LAN_HOST:lan.invalid} {
\ttls internal
\timport caddy_access_log
\timport security_headers
\timport site_routes
}

http://:{$CADDY_TS_PORT:8080} {
\timport caddy_access_log
\timport security_headers
\t@edge host {$TS_SERVE_HOST:ts.invalid} {$TUNNEL_HOST:tunnel.invalid} {$DOMAIN:localhost} 127.0.0.1
\thandle @edge {
\t\timport site_routes
\t}
\thandle {
\t\trespond "Not found" 404
\t}
}
"""

    makefile = """ifneq (,$(wildcard .env))
  include .env
  export
endif

PROJECT_NAME ?= __CLEANED__
ENVIRONMENT ?= development
DOMAIN ?= localhost
BIND_IP ?= 127.0.0.1
SERVER_PORT ?= 8000
CLIENT_PORT ?= 5173
CADDY_HTTP_PORT ?= 80
CADDY_HTTPS_PORT ?= 443
CADDY_TS_PORT ?= 8080
TS_HTTPS_PORT ?= 443
STACK_NAME ?= __CLEANED__
REPLICAS ?= server=2
APP_VERSION := $(shell tr -d '\\n\\r ' < VERSION 2>/dev/null || echo 0.1.0)

ifeq ($(ENVIRONMENT),production)
  COMPOSE_FILES := -f docker-compose.yml
else
  COMPOSE_FILES := -f docker-compose.yml -f docker-compose.dev.yml
endif

COMPOSE := docker compose $(COMPOSE_FILES)
FILTER_FLAGS := for f in $${FLAGS}; do case "$$f" in server|client|valkey|caddy|worker|postgres|ssr) SERVICES="$${SERVICES} $$f" ;; *) case "$$f" in *s*) SERVICES="$${SERVICES} server";; esac; case "$$f" in *c*) SERVICES="$${SERVICES} client";; esac; case "$$f" in *r*) SERVICES="$${SERVICES} valkey";; esac; case "$$f" in *d*) SERVICES="$${SERVICES} caddy";; esac; case "$$f" in *w*) SERVICES="$${SERVICES} worker";; esac; case "$$f" in *p*) SERVICES="$${SERVICES} postgres";; esac; case "$$f" in *b*) SERVICES="$${SERVICES} ssr";; esac ;; esac; done; [ -n "$${SERVICES}" ]

.PHONY: help setup setup-prod deps up down restart restart-all build build-clean logs status urls dev shell cli doctor routes schema swarm-up swarm-up-ts swarm-dev swarm-down swarm-init swarm-join-cmd swarm-status scale sync-secrets pull-bugs backup verify-backup restore deploy purge makemigrations migrations migrate rollback superuser seed generate test lint format typecheck check

.DEFAULT_GOAL := help

GOALS := $(filter-out help setup setup-prod deps up down restart restart-all build build-clean logs status urls dev shell cli doctor routes schema swarm-up swarm-up-ts swarm-dev swarm-down swarm-init swarm-join-cmd swarm-status scale sync-secrets pull-bugs backup verify-backup restore deploy purge makemigrations migrations migrate rollback superuser seed generate test lint format typecheck check,$(MAKECMDGOALS))
ifneq ($(GOALS),)
$(eval $(GOALS):;@:)
endif

help:
\t@if [ -z "$(MAKECMDGOALS)" ] || [ "$(firstword $(MAKECMDGOALS))" = "help" ]; then \\
\t\techo "Crapload App (__CLEANED__) v$(APP_VERSION)"; \\
\t\techo "==================================================================="; \\
\t\techo "Lifecycle & Stack:"; \\
\t\techo "  make setup            Generate .env (chmod 600, CSPRNG keys), init dirs & sync deps"; \\
\t\techo "  make setup-prod       Configure .env for production mode"; \\
\t\techo "  make deps             Sync local Python (.venv) & client (bun) dependencies"; \\
\t\techo "  make up [ts|lan]      Start Compose stack (loopback, 'ts' for Tailscale, 'lan' for LAN)"; \\
\t\techo "  make down             Stop Compose stack & tear down active Tailscale serve"; \\
\t\techo "  make restart [flags]  Restart all or selected services (e.g. 'make restart sc')"; \\
\t\techo "  make restart-all      Full down + up restart (including Postgres and Valkey)"; \\
\t\techo "  make build [flags]    Build Docker images (e.g. 'make build s', add 'clean')"; \\
\t\techo "  make build-clean      Build all Docker images without cache"; \\
\t\techo "  make logs [flags]     Follow container logs ('make logs sw', 'make logs h' for flags)"; \\
\t\techo "  make status           Show running containers, /api/health probe & active URLs"; \\
\t\techo "  make urls             Print active local / Tailscale / /admin URLs"; \\
\t\techo "  make dev              Run local ASGI + Vite dev servers via crapload dev"; \\
\t\techo "  make purge            DANGER: stop stack & wipe Docker volumes (5s countdown)"; \\
\t\techo ""; \\
\t\techo "Database, CLI & QA:"; \\
\t\techo "  make shell            Launch interactive Crapload Python shell"; \\
\t\techo "  make cli <cmd>        Pass-through to uv run crapload <cmd>"; \\
\t\techo "  make doctor           Run architecture & environment health diagnostics"; \\
\t\techo "  make routes / schema  Print registered HTTP/WS routes or ORM schema"; \\
\t\techo "  make makemigrations   Generate reversible UP_SQL / DOWN_SQL migrations"; \\
\t\techo "  make migrate          Apply database migrations"; \\
\t\techo "  make rollback         Roll back latest database migration"; \\
\t\techo "  make superuser        Create admin user interactively"; \\
\t\techo "  make seed             Run registered database seeders"; \\
\t\techo "  make generate         Regenerate @backend TypeScript client"; \\
\t\techo "  make pull-bugs        Export in-app bug reports & traces to data/bugs_export/"; \\
\t\techo "  make test             Run pytest suite"; \\
\t\techo "  make lint             Run ruff lint checks"; \\
\t\techo "  make format           Format server & client code"; \\
\t\techo "  make typecheck        Run client vue-tsc type check"; \\
\t\techo "  make check            Run format check, crapload doctor, and pytest"; \\
\t\techo ""; \\
\t\techo "Backups & Docker Swarm:"; \\
\t\techo "  make backup           Create encrypted Postgres + media backup"; \\
\t\techo "  make verify-backup    Verify latest encrypted backup without restoring"; \\
\t\techo "  make restore F=<path> Decrypt & restore backup"; \\
\t\techo "  make deploy           Zero-downtime rolling deploy with rollback gate"; \\
\t\techo "  make swarm-up         Init single-node Swarm & deploy docker-stack.yml"; \\
\t\techo "  make swarm-up-ts      Init Swarm on Tailscale interface"; \\
\t\techo "  make swarm-dev        Deploy hot-reload Swarm stack"; \\
\t\techo "  make swarm-down       Remove Swarm stack"; \\
\t\techo "  make swarm-join-cmd   Print worker VPS provision + Swarm join commands"; \\
\t\techo "  make swarm-status     Inspect Swarm nodes and service replicas"; \\
\t\techo "  make scale            Scale services (e.g. make scale REPLICAS='server=3 worker=2')"; \\
\t\techo "  make sync-secrets     Sync .env credentials into Docker Swarm Secrets"; \\
\t\techo ""; \\
\t\techo "Service flags: s=server  c=client  r=valkey  d=caddy  w=worker  p=postgres  b=ssr"; \\
\tfi

_init_data_dirs:
\t@mkdir -p data/logs data/mediafiles data/staticfiles data/caddy_data data/caddy_config data/backups data/bugs
\t@chmod 750 data/logs data/mediafiles data/staticfiles data/caddy_data data/caddy_config data/backups data/bugs 2>/dev/null || true

deps:
\t@uv sync
\t@if [ -d client ] && command -v bun >/dev/null 2>&1; then bun install --cwd client; fi

setup: _init_data_dirs
\t@test -f .env || cp .env.example .env
\t@chmod 600 .env 2>/dev/null || true
\t@git config core.hooksPath .githooks || true
\t@$(MAKE) --no-print-directory deps
\t@echo "Setup complete. Next: 'make up' -> 'make migrate' -> 'make superuser'"

setup-prod: _init_data_dirs
\t@test -f .env || cp .env.example .env
\t@chmod 600 .env 2>/dev/null || true
\t@python3 -c 'import pathlib, re; p=pathlib.Path(".env"); t=p.read_text(); t=re.sub(r"^ENVIRONMENT=.*$$", "ENVIRONMENT=production", t, flags=re.M); t=re.sub(r"^DEBUG=.*$$", "DEBUG=false", t, flags=re.M); p.write_text(t)'

up: _init_data_dirs
\t@if [ ! -f .env ]; then $(MAKE) --no-print-directory setup; fi
\t@if echo " $(GOALS) " | grep -q " ts " && echo " $(GOALS) " | grep -q " lan "; then \\
\t\tTS_HOST=$$(tailscale status --json 2>/dev/null | python3 -c 'import json,sys; d=json.load(sys.stdin); print((d.get("Self") or {}).get("DNSName","").rstrip("."))' 2>/dev/null || true); \\
\t\tif [ -z "$$TS_HOST" ]; then echo "ERROR: Tailscale MagicDNS host not found." >&2; exit 1; fi; \\
\t\tif [ -z "$(LAN_HOST)" ]; then echo "ERROR: Set LAN_HOST=<ip-or-hostname> in .env first." >&2; exit 1; fi; \\
\t\tTS_SERVE_HOST="$$TS_HOST" CADDY_HTTP_BIND="$(LAN_HOST)" CADDY_HTTPS_BIND="$(LAN_HOST)" $(COMPOSE) up -d --remove-orphans; \\
\t\ttailscale serve --https=$(TS_HTTPS_PORT) off >/dev/null 2>&1 || true; \\
\t\ttailscale serve --bg --https=$(TS_HTTPS_PORT) http://127.0.0.1:$(CADDY_TS_PORT); \\
\telif echo " $(GOALS) " | grep -q " ts "; then \\
\t\tTS_HOST=$$(tailscale status --json 2>/dev/null | python3 -c 'import json,sys; d=json.load(sys.stdin); print((d.get("Self") or {}).get("DNSName","").rstrip("."))' 2>/dev/null || true); \\
\t\tif [ -z "$$TS_HOST" ]; then echo "ERROR: Tailscale MagicDNS host not found." >&2; exit 1; fi; \\
\t\tTS_SERVE_HOST="$$TS_HOST" CADDY_HTTP_BIND=127.0.0.1 CADDY_HTTPS_BIND=127.0.0.1 $(COMPOSE) up -d --remove-orphans; \\
\t\ttailscale serve --https=$(TS_HTTPS_PORT) off >/dev/null 2>&1 || true; \\
\t\ttailscale serve --bg --https=$(TS_HTTPS_PORT) http://127.0.0.1:$(CADDY_TS_PORT); \\
\telif echo " $(GOALS) " | grep -q " lan "; then \\
\t\tif [ -z "$(LAN_HOST)" ]; then echo "ERROR: Set LAN_HOST=<ip-or-hostname> in .env first." >&2; exit 1; fi; \\
\t\tCADDY_HTTP_BIND="$(LAN_HOST)" CADDY_HTTPS_BIND="$(LAN_HOST)" $(COMPOSE) up -d --remove-orphans; \\
\telse \\
\t\tif command -v tailscale >/dev/null 2>&1 && tailscale serve status 2>/dev/null | grep -q "http://127.0.0.1:$(CADDY_TS_PORT)"; then \\
\t\t\ttailscale serve --https=$(TS_HTTPS_PORT) off >/dev/null 2>&1 || true; \\
\t\tfi; \\
\t\t$(COMPOSE) up -d --remove-orphans; \\
\tfi
\t@$(MAKE) --no-print-directory urls

down:
\t@if command -v tailscale >/dev/null 2>&1 && tailscale serve status 2>/dev/null | grep -q "http://127.0.0.1:$(CADDY_TS_PORT)"; then \\
\t\ttailscale serve --https=$(TS_HTTPS_PORT) off >/dev/null 2>&1 || true; \\
\tfi
\t@$(COMPOSE) down

restart:
\t@FLAGS="$(strip $(filter-out $@,$(MAKECMDGOALS)))"; SERVICES=""; \\
\tif [ -z "$$FLAGS" ]; then \\
\t\t$(COMPOSE) restart; \\
\telse \\
\t\t$(FILTER_FLAGS) || { echo "ERROR: Unknown flags: $$FLAGS (use s c r d w p b; run 'make logs h' for help)" >&2; exit 1; }; \\
\t\t$(COMPOSE) restart $$SERVICES; \\
\tfi

restart-all: down up

build:
\t@RAW="$(strip $(filter-out $@,$(MAKECMDGOALS)))"; FLAGS=""; NO_CACHE=""; SERVICES=""; \\
\tfor f in $$RAW; do case "$$f" in clean|--no-cache) NO_CACHE="--no-cache" ;; *) FLAGS="$$FLAGS $$f" ;; esac; done; \\
\tFLAGS="$$(echo $$FLAGS)"; \\
\tif [ -z "$$FLAGS" ]; then \\
\t\t$(COMPOSE) build $$NO_CACHE; \\
\telse \\
\t\t$(FILTER_FLAGS) || { echo "ERROR: Unknown flags: $$FLAGS (use s c r d w p b; add 'clean' for --no-cache)" >&2; exit 1; }; \\
\t\t$(COMPOSE) build $$NO_CACHE $$SERVICES; \\
\tfi

build-clean:
\t@$(COMPOSE) build --no-cache

logs:
\t@FLAGS="$(strip $(filter-out $@,$(MAKECMDGOALS)))"; SERVICES=""; \\
\tif [ -z "$$FLAGS" ]; then \\
\t\t$(COMPOSE) logs -f --tail=150; \\
\telif [ "$$FLAGS" = "h" ] || [ "$$FLAGS" = "help" ] || [ "$$FLAGS" = "-h" ] || [ "$$FLAGS" = "--help" ]; then \\
\t\techo "Usage: make logs [FLAGS]"; \\
\t\techo "  make logs        All services"; \\
\t\techo "  make logs s      Server only"; \\
\t\techo "  make logs sw     Server + Worker (combined or space-separated: 'make logs s w')"; \\
\t\techo "Flags: s=server  c=client  r=valkey  d=caddy  w=worker  p=postgres  b=ssr"; \\
\telse \\
\t\t$(FILTER_FLAGS) || { echo "ERROR: Unknown flags: $$FLAGS (use s c r d w p b; run 'make logs h' for help)" >&2; exit 1; }; \\
\t\t$(COMPOSE) logs -f --tail=150 $$SERVICES; \\
\tfi

status:
\t@$(COMPOSE) ps
\t@echo ""
\t@echo "Health probe:"
\t@curl -fsS "http://127.0.0.1:$(SERVER_PORT)/api/health" 2>/dev/null || echo "server not reachable yet"
\t@echo ""
\t@$(MAKE) --no-print-directory urls

urls:
\t@TS_HOST=$$(grep -E '^TS_SERVE_HOST=' .env 2>/dev/null | cut -d '=' -f2 | tr -d '[:space:]'); \\
\tTS_SUFFIX=""; [ "$(TS_HTTPS_PORT)" != "443" ] && TS_SUFFIX=":$(TS_HTTPS_PORT)"; \\
\techo "--- Crapload (__CLEANED__) v$(APP_VERSION) Access URLs ($(ENVIRONMENT)) ---"; \\
\techo "  Local API:    http://127.0.0.1:$(SERVER_PORT)/api/health"; \\
\techo "  Local Web:    https://localhost:$(CADDY_HTTPS_PORT)/"; \\
\techo "  Admin:        https://localhost:$(CADDY_HTTPS_PORT)/admin"; \\
\techo "  API Docs:     https://localhost:$(CADDY_HTTPS_PORT)/api/docs"; \\
\techo "  Features:     https://localhost:$(CADDY_HTTPS_PORT)/features"; \\
\techo "  Bug Triage:   https://localhost:$(CADDY_HTTPS_PORT)/bugs"; \\
\tif [ -n "$$TS_HOST" ]; then \\
\t\techo "  Tailscale:    https://$$TS_HOST$$TS_SUFFIX/"; \\
\t\techo "  TS /admin:    https://$$TS_HOST$$TS_SUFFIX/admin"; \\
\tfi

dev:
\t@uv run crapload dev

shell:
\t@uv run crapload shell

cli:
\t@uv run crapload $(GOALS)

doctor:
\t@uv run crapload doctor

routes:
\t@uv run crapload routes

schema:
\t@uv run crapload schema

swarm-up:
\t@uv run crapload swarm up --stack __CLEANED__

swarm-up-ts:
\t@uv run crapload swarm up --ts --stack __CLEANED__

swarm-dev:
\t@uv run crapload swarm up --dev --stack __CLEANED__

swarm-down:
\t@uv run crapload swarm down --stack __CLEANED__

swarm-init:
\t@uv run crapload swarm init --stack __CLEANED__

swarm-join-cmd:
\t@uv run crapload swarm join-command --role worker

swarm-status:
\t@uv run crapload swarm status

scale:
\t@uv run crapload swarm scale $(REPLICAS)

sync-secrets:
\t@uv run crapload swarm sync-secrets

makemigrations:
\t@uv run crapload makemigrations

migrations: makemigrations

migrate:
\t@uv run crapload migrate

rollback:
\t@uv run crapload rollback

superuser:
\t@uv run crapload superuser

seed:
\t@uv run crapload seed

pull-bugs:
\t@uv run crapload pull-bugs

backup:
\t@bash ops/backup.sh backup

verify-backup:
\t@bash ops/backup.sh verify $(F)

restore:
\t@bash ops/backup.sh restore $(F)

deploy:
\t@bash ops/deploy.sh

purge:
\t@echo "WARNING: This will stop the stack and wipe all Docker volumes! Ctrl+C within 5s to cancel..."
\t@sleep 5
\t@$(COMPOSE) down -v --remove-orphans

generate:
\t@uv run crapload generate

test:
\t@uv run pytest -v

lint:
\t@uv run ruff check server tests

format:
\t@uv run crapload format

typecheck:
\t@if [ -d client/node_modules ]; then bun run --cwd client typecheck; fi

check:
\t@uv run crapload format --check
\t@uv run crapload doctor --json >/dev/null
\t@uv run pytest -v
""".replace("__CLEANED__", cleaned)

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

import crapload.bugs.models  # noqa: F401
# Import app models here so migrations and schema introspection discover them.
"""

    server_services = f"""\"\"\"Domain & AI service layer keeping all HTTP views skinny and testable.\"\"\"

from __future__ import annotations

from typing import Any

from crapload.ai import AIService
from crapload.analytics import summarize_analytics
from crapload.billing import Plan, Subscription
from crapload.bugs import list_bug_reports, serialize_bug_report
from crapload.config import Settings
from crapload.rbac import User


def get_showcase_data(settings: Settings | None) -> dict[str, Any]:
    \"\"\"Return metadata and feature flags for public showcase and settings pages.\"\"\"
    return {{
        "appName": settings.project_name if settings else "{cleaned}",
        "version": settings.app_version if settings else "0.1.0",
        "environment": settings.environment if settings else "development",
        "aiProvider": settings.ai_provider if settings else "gemini",
        "multiTenancyEnabled": bool(settings.multi_tenancy_enabled) if settings else True,
        "modules": list(settings.enabled_modules) if settings else [],
    }}


async def generate_ai_assist(
    *,
    prompt: str,
    context: str = "",
    settings: Settings,
    provider: str | None = None,
    model: str | None = None,
    user_id: str | None = None,
    db: Any = None,
    service: AIService | None = None,
) -> dict[str, Any]:
    \"\"\"Run Gemini-default AI completion with automatic demo fallback when API key is unset.\"\"\"
    active_provider = (provider or settings.ai_provider or "gemini").strip().lower()
    active_model = (model or settings.ai_model or "gemini-2.5-flash").strip()
    key_map = {{
        "gemini": settings.gemini_api_key.strip(),
        "openai": settings.openai_api_key.strip(),
        "anthropic": settings.anthropic_api_key.strip(),
        "ollama": settings.ollama_base_url.strip(),
    }}
    if (
        service is None
        and settings.environment == "development"
        and active_provider != "ollama"
        and not key_map.get(active_provider, "")
    ):
        return {{
            "content": (
                f"[{{active_provider}} demo mode — set GEMINI_API_KEY in .env for live LLM calls]\\n"
                f"Prompt received ({{len(prompt.strip())}} chars): {{prompt.strip()[:160]}}"
            ),
            "provider": f"{{active_provider}} (demo)",
            "model": active_model,
            "total_tokens": 0,
            "demo_mode": True,
        }}
    ai = service or AIService.from_settings(settings, provider=provider, model=model, db=db)
    messages: list[dict[str, str]] = []
    if context.strip():
        messages.append({{"role": "system", "content": context.strip()}})
    messages.append({{"role": "user", "content": prompt.strip()}})
    resp = await ai.complete(messages, feature="{slug}.assist", user_id=user_id, db=db)
    return {{
        "content": resp.content,
        "provider": resp.provider or getattr(ai.client, "provider", settings.ai_provider),
        "model": resp.model or getattr(ai.client, "model", ""),
        "total_tokens": resp.total_tokens,
        "demo_mode": False,
    }}


async def get_dashboard_overview(*, user_id: str | None, db: Any = None) -> dict[str, Any]:
    \"\"\"Assemble dashboard metrics without querying ORM directly inside views.\"\"\"
    analytics = (
        await summarize_analytics(db=db, days=7)
        if db is not None
        else {{"total_events": 0, "unique_visitors": 0}}
    )
    return {{"projects": [], "notes": [], "analytics": analytics}}


async def summarize_billing_overview(*, user_id: str | None, db: Any = None) -> dict[str, Any]:
    \"\"\"Return active billing plans and subscription state.\"\"\"
    if db is None:
        return {{"plans": [], "subscription": None}}
    plans = await Plan.objects.limit(20).all(db=db)
    sub = await Subscription.objects.filter(user_id=user_id).first(db=db) if user_id else None
    return {{
        "plans": [
            {{
                "id": p.pk,
                "name": getattr(p, "name", ""),
                "price_cents": getattr(p, "unit_amount_cents", getattr(p, "price_cents", 0)),
            }}
            for p in plans
        ],
        "subscription": (
            {{"id": sub.pk, "status": getattr(sub, "status", "inactive")}}
            if sub is not None
            else None
        ),
    }}


async def list_team_members(*, db: Any = None) -> list[dict[str, Any]]:
    \"\"\"Return team member summaries for authenticated UsersPage.\"\"\"
    if db is None:
        return []
    users = await User.objects.order_by("-created_at").limit(50).all(db=db)
    return [
        {{
            "id": str(u.pk),
            "email": u.email,
            "is_staff": bool(u.is_staff),
            "is_active": bool(u.is_active),
        }}
        for u in users
    ]


async def get_bugs_overview(*, db: Any = None) -> list[dict[str, Any]]:
    \"\"\"Return serialized bug reports for BugsPage.\"\"\"
    if db is None:
        return []
    bugs = await list_bug_reports(limit=50, db=db)
    return [serialize_bug_report(b) for b in bugs]
"""

    server_views = f"""\"\"\"Skinny class-based views and SSR PageViews delegating to server/services.py.\"\"\"

from __future__ import annotations

from typing import Any

from crapload.cbv import AllowAny, APIView, IsAuthenticated, Schema, ScopedRateThrottle
from crapload.config import Settings
from crapload.db import DatabasePool
from crapload.http import JSONResponse, Request, Response
from crapload.http.exceptions import BadRequestError
from crapload.inertia import HeadMeta, PageView
from crapload.rbac import User
from crapload.seo import SitemapEntry, SitemapView

from server.services import (
    generate_ai_assist,
    get_bugs_overview,
    get_dashboard_overview,
    get_showcase_data,
    list_team_members,
    summarize_billing_overview,
)


class AIAssistIn(Schema):
    \"\"\"Input schema for POST /api/ai/assist.\"\"\"

    prompt: str
    context: str = ""
    provider: str = ""
    model: str = ""


class HomePageView(PageView):
    \"\"\"Root SSR/Inertia home page.\"\"\"

    permission_classes = (AllowAny,)
    component = "HomePage"

    async def get_props(self, request: Request, **kwargs: Any) -> dict[str, Any]:
        settings = request.app.settings if request.app is not None else None
        data = get_showcase_data(settings)
        data["features"] = [
            "Opt-Out Fail-Closed Multi-Tenancy + EncryptedField + SQL Profiler",
            "ResourceView + @backend RPC + WebSockets + Valkey Cache",
            "Gemini AI Service Layer (Drop-In Providers + Dev Demo Fallback)",
            "In-App Bug Reporter + Tailscale Dev DX + Single-Node Swarm",
        ]
        return data

    async def get_head(self, request: Request, props: dict[str, Any]) -> HeadMeta:
        return HeadMeta(title="{cleaned} — Crapload", description="Built with Crapload")


class FeaturesPageView(PageView):
    \"\"\"Interactive UI kit, Gemini AI, security, and ops showcase page.\"\"\"

    permission_classes = (AllowAny,)
    component = "FeaturesPage"

    async def get_props(self, request: Request, **kwargs: Any) -> dict[str, Any]:
        settings = request.app.settings if request.app is not None else None
        return get_showcase_data(settings)


class LoginPageView(PageView):
    permission_classes = (AllowAny,)
    component = "LoginPage"

    async def get_props(self, request: Request, **kwargs: Any) -> dict[str, Any]:
        settings = request.app.settings if request.app is not None else None
        return {{
            "appName": settings.project_name if settings else "{cleaned}",
            "allowRegistration": bool(settings.auth_allow_registration) if settings else True,
        }}


class RegisterPageView(PageView):
    permission_classes = (AllowAny,)
    component = "RegisterPage"

    async def get_props(self, request: Request, **kwargs: Any) -> dict[str, Any]:
        settings = request.app.settings if request.app is not None else None
        return {{
            "appName": settings.project_name if settings else "{cleaned}",
            "allowRegistration": bool(settings.auth_allow_registration) if settings else True,
        }}


class ResetPasswordPageView(PageView):
    permission_classes = (AllowAny,)
    component = "ResetPasswordPage"

    async def get_props(self, request: Request, **kwargs: Any) -> dict[str, Any]:
        settings = request.app.settings if request.app is not None else None
        return {{"appName": settings.project_name if settings else "{cleaned}"}}


class InvitePageView(PageView):
    permission_classes = (AllowAny,)
    component = "InvitePage"

    async def get_props(self, request: Request, **kwargs: Any) -> dict[str, Any]:
        settings = request.app.settings if request.app is not None else None
        return {{
            "appName": settings.project_name if settings else "{cleaned}",
            "multiTenancyEnabled": bool(settings.multi_tenancy_enabled) if settings else True,
            "token": request.query_params.get("token", ""),
        }}


class AccountPageView(PageView):
    permission_classes = (AllowAny,)
    component = "AccountPage"

    async def get_props(self, request: Request, **kwargs: Any) -> dict[str, Any]:
        user = getattr(request, "user", None)
        return {{
            "user": {{
                "id": getattr(user, "pk", None),
                "email": getattr(user, "email", None),
                "is_staff": bool(getattr(user, "is_staff", False)),
            }}
            if user
            else None
        }}


class DashboardPageView(PageView):
    permission_classes = (AllowAny,)
    component = "DashboardPage"

    async def get_props(self, request: Request, **kwargs: Any) -> dict[str, Any]:
        app = getattr(request, "app", None)
        user_id = getattr(getattr(request, "user", None), "pk", None)
        overview = await get_dashboard_overview(user_id=user_id, db=getattr(app, "db", None))
        return {{
            "appName": app.settings.project_name if app else "{cleaned}",
            "aiProvider": app.settings.ai_provider if app else "gemini",
            "isAuthenticated": bool(user_id),
            **overview,
        }}


class BillingPageView(PageView):
    permission_classes = (AllowAny,)
    component = "BillingPage"

    async def get_props(self, request: Request, **kwargs: Any) -> dict[str, Any]:
        app = getattr(request, "app", None)
        user_id = getattr(getattr(request, "user", None), "pk", None)
        return await summarize_billing_overview(user_id=user_id, db=getattr(app, "db", None))


class SettingsPageView(PageView):
    permission_classes = (AllowAny,)
    component = "SettingsPage"

    async def get_props(self, request: Request, **kwargs: Any) -> dict[str, Any]:
        settings = request.app.settings if request.app is not None else None
        return get_showcase_data(settings)


class UsersPageView(PageView):
    permission_classes = (AllowAny,)
    component = "UsersPage"

    async def get_props(self, request: Request, **kwargs: Any) -> dict[str, Any]:
        app = getattr(request, "app", None)
        settings = app.settings if app is not None else None
        user = getattr(request, "user", None)
        is_auth = bool(user is not None and getattr(user, "pk", None))
        users = await list_team_members(db=getattr(app, "db", None)) if is_auth else []
        return {{
            "appName": settings.project_name if settings else "{cleaned}",
            "multiTenancyEnabled": bool(settings.multi_tenancy_enabled) if settings else True,
            "isAuthenticated": is_auth,
            "users": users,
        }}


class BugsPageView(PageView):
    permission_classes = (AllowAny,)
    component = "BugsPage"

    async def get_props(self, request: Request, **kwargs: Any) -> dict[str, Any]:
        app = getattr(request, "app", None)
        return {{"bugs": await get_bugs_overview(db=getattr(app, "db", None))}}


class PrivacyPageView(PageView):
    permission_classes = (AllowAny,)
    component = "PrivacyPage"

    async def get_props(self, request: Request, **kwargs: Any) -> dict[str, Any]:
        settings = request.app.settings if request.app is not None else None
        return {{
            "appName": settings.project_name if settings else "{cleaned}",
            "version": settings.app_version if settings else "0.1.0",
        }}


class StatusAPIView(APIView):
    \"\"\"Simple public status endpoint.\"\"\"

    permission_classes = (AllowAny,)

    async def get(self, request: Request, **kwargs: Any) -> JSONResponse:
        settings = request.app.settings if request.app is not None else None
        return JSONResponse(
            {{
                "app": "{cleaned}",
                "version": settings.app_version if settings else "0.1.0",
                "ok": True,
            }}
        )


class AIAssistView(APIView):
    \"\"\"Skinny AI assist endpoint showcasing typed Auto-DI + server.services.generate_ai_assist.\"\"\"

    permission_classes = (IsAuthenticated,)
    throttle_classes = (ScopedRateThrottle(scope="ai", rate="20/min"),)
    input_schema = AIAssistIn

    async def post(
        self,
        request: Request,
        payload: AIAssistIn,
        user: User,
        settings: Settings,
        db: DatabasePool | None = None,
    ) -> Response:
        if not payload.prompt.strip():
            raise BadRequestError("prompt cannot be empty", code="invalid_prompt")
        result = await generate_ai_assist(
            prompt=payload.prompt,
            context=payload.context,
            settings=settings,
            provider=payload.provider or None,
            model=payload.model or None,
            user_id=user.pk,
            db=db,
        )
        return JSONResponse(result)


class ProjectSitemapView(SitemapView):
    \"\"\"XML sitemap covering built-in showcase and auth pages.\"\"\"

    entries = (
        SitemapEntry(loc="/", changefreq="daily", priority=1.0),
        SitemapEntry(loc="/features", changefreq="weekly", priority=0.9),
        SitemapEntry(loc="/login", changefreq="monthly", priority=0.5),
        SitemapEntry(loc="/register", changefreq="monthly", priority=0.5),
        SitemapEntry(loc="/privacy", changefreq="yearly", priority=0.3),
    )
"""

    server_routes = """\"\"\"Explicit project URL routing.\"\"\"

from __future__ import annotations

from crapload.admin import admin_router, admin_site
from crapload.auth import LoginView, LogoutView, ProfileView, RegisterView, SessionsView
from crapload.bugs import bugs_router
from crapload.http import Router
from crapload.seo import RobotsView

from server.views import (
    AccountPageView,
    AIAssistView,
    BillingPageView,
    BugsPageView,
    DashboardPageView,
    FeaturesPageView,
    HomePageView,
    InvitePageView,
    LoginPageView,
    PrivacyPageView,
    ProjectSitemapView,
    RegisterPageView,
    ResetPasswordPageView,
    SettingsPageView,
    StatusAPIView,
    UsersPageView,
)

# CRAPLOAD_SCAFFOLD_IMPORTS

router = Router()
router.path("/", HomePageView.as_view(), name="home", methods=["GET"])
router.path("/features", FeaturesPageView.as_view(), name="page:features", methods=["GET"])
router.path("/login", LoginPageView.as_view(), name="page:login", methods=["GET"])
router.path("/register", RegisterPageView.as_view(), name="page:register", methods=["GET"])
router.path(
    "/reset-password", ResetPasswordPageView.as_view(), name="page:reset_password", methods=["GET"]
)
router.path("/invite", InvitePageView.as_view(), name="page:invite", methods=["GET"])
router.path("/account", AccountPageView.as_view(), name="page:account", methods=["GET"])
router.path("/dashboard", DashboardPageView.as_view(), name="page:dashboard", methods=["GET"])
router.path("/billing", BillingPageView.as_view(), name="page:billing", methods=["GET"])
router.path("/settings", SettingsPageView.as_view(), name="page:settings", methods=["GET"])
router.path("/users", UsersPageView.as_view(), name="page:users", methods=["GET"])
router.path("/bugs", BugsPageView.as_view(), name="page:bugs", methods=["GET"])
router.path("/privacy", PrivacyPageView.as_view(), name="page:privacy", methods=["GET"])
router.path("/sitemap.xml", ProjectSitemapView.as_view(), name="seo:sitemap", methods=["GET"])
router.path("/robots.txt", RobotsView.as_view(), name="seo:robots", methods=["GET"])
router.path("/api/status", StatusAPIView.as_view(), name="status", methods=["GET"])
router.path("/api/ai/assist", AIAssistView.as_view(), name="ai:assist", methods=["POST"])
router.path("/api/auth/login", LoginView.as_view(), name="auth:login")
router.path("/api/auth/logout", LogoutView.as_view(), name="auth:logout")
router.path("/api/auth/register", RegisterView.as_view(), name="auth:register")
router.path("/api/auth/me", ProfileView.as_view(), name="auth:me")
router.path("/api/auth/sessions", SessionsView.as_view(), name="auth:sessions")
router.include("", bugs_router(prefix="/api/bugs"))
router.include("", admin_router(site=admin_site, prefix="/admin"))

# CRAPLOAD_SCAFFOLD_ROUTES
"""

    server_app = """\"\"\"ASGI application entrypoint.\"\"\"

from __future__ import annotations

import os

from crapload.http import CraploadApp

import server.models  # noqa: F401
from server.routes import router
from server.settings import get_settings


def create_app(*, auto_connect: bool = False) -> CraploadApp:
    \"\"\"Construct the configured CraploadApp instance.\"\"\"
    settings = get_settings()
    return CraploadApp(settings=settings, router=router, auto_connect=auto_connect)


app = create_app(auto_connect=os.environ.get("CRAPLOAD_AUTO_CONNECT", "0") == "1")
"""

    client_dep_spec = (
        _client_release_url(client_release, repo_url=repo_url)
        if client_release
        else "file:./vendor/crapload-client"
    )

    client_pkg = f"""{{
  "name": "{cleaned}-client",
  "private": true,
  "version": "0.1.0",
  "type": "module",
  "scripts": {{
    "dev": "vite",
    "build": "vite build",
    "ssr": "bun run src/ssr.ts",
    "format": "prettier --write src/",
    "format:check": "prettier --check src/",
    "typecheck": "vue-tsc --noEmit"
  }},
  "dependencies": {{
    "@crapload/client": "{client_dep_spec}",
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

    client_vite = """import { existsSync, readFileSync } from 'node:fs'
import { fileURLToPath, URL } from 'node:url'
import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import tailwindcss from '@tailwindcss/vite'

const host = process.env.CLIENT_HOST || '127.0.0.1'
const port = Number(process.env.CLIENT_PORT || 5173)
const serverHost = process.env.SERVER_HOST || '127.0.0.1'
const serverPort = Number(process.env.SERVER_PORT || 8000)
const versionPath = fileURLToPath(new URL('../VERSION', import.meta.url))
const appVersion = existsSync(versionPath) ? readFileSync(versionPath, 'utf-8').trim() || '0.1.0' : '0.1.0'

export default defineConfig({
  plugins: [vue(), tailwindcss()],
  define: {
    __APP_VERSION__: JSON.stringify(appVersion),
  },
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
      '@backend': fileURLToPath(new URL('./src/generated/backend.ts', import.meta.url)),
    },
  },
  server: {
    host,
    port,
    allowedHosts: true,
    proxy: {
      '/api': `http://${serverHost}:${serverPort}`,
      '/_crapload': `http://${serverHost}:${serverPort}`,
      '/ws': {
        target: `ws://${serverHost}:${serverPort}`,
        ws: true,
      },
      '/admin': `http://${serverHost}:${serverPort}`,
    },
  },
  build: {
    manifest: true,
    outDir: process.env.VITE_OUT_DIR || 'dist',
    emptyOutDir: true,
  },
})
"""

    client_env_dts = """/// <reference types="vite/client" />

declare const __APP_VERSION__: string
declare const process: { env: Record<string, string | undefined> }

declare module 'node:stream' {
  export class Writable {}
  export class Readable {}
}
"""

    client_css = """@import 'tailwindcss';
"""

    client_main = """import { createCraploadApp } from '@crapload/client'
import './style.css'
import App from './App.vue'

const pages = import.meta.glob('./pages/**/*.vue')
void createCraploadApp({ rootComponent: App, pages })
"""

    client_app_vue = """<script setup lang="ts">
import { AppShell, BugReportWidget } from '@crapload/client'

const appVersion = typeof __APP_VERSION__ !== 'undefined' ? __APP_VERSION__ : '0.1.0'
</script>

<template>
  <AppShell>
    <slot />
    <BugReportWidget :app-version="appVersion" />
  </AppShell>
</template>
"""

    client_ssr = """import { startSSRServer } from '@crapload/client/ssr'
import AccountPage from './pages/AccountPage.vue'
import BillingPage from './pages/BillingPage.vue'
import BugsPage from './pages/BugsPage.vue'
import DashboardPage from './pages/DashboardPage.vue'
import FeaturesPage from './pages/FeaturesPage.vue'
import HomePage from './pages/HomePage.vue'
import InvitePage from './pages/InvitePage.vue'
import LoginPage from './pages/LoginPage.vue'
import NotFoundPage from './pages/NotFoundPage.vue'
import PrivacyPage from './pages/PrivacyPage.vue'
import RegisterPage from './pages/RegisterPage.vue'
import ResetPasswordPage from './pages/ResetPasswordPage.vue'
import SettingsPage from './pages/SettingsPage.vue'
import UsersPage from './pages/UsersPage.vue'

startSSRServer({
  pages: {
    HomePage,
    FeaturesPage,
    LoginPage,
    RegisterPage,
    ResetPasswordPage,
    InvitePage,
    AccountPage,
    DashboardPage,
    BillingPage,
    SettingsPage,
    UsersPage,
    BugsPage,
    PrivacyPage,
    NotFoundPage,
  },
  port: Number(process.env.SSR_PORT || 4173),
})
"""

    client_home_vue = """<script setup lang="ts">
import { Card } from '@crapload/client'

defineProps<{
  appName: string
  status?: string
}>()
</script>

<template>
  <main class="mx-auto max-w-3xl p-6">
    <Card>
      <h1 class="text-2xl font-bold">{{ appName }}</h1>
      <p class="mt-2 text-sm opacity-80">Crapload app status: {{ status || 'ready' }}</p>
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
async def test_status_and_pages_endpoints() -> None:
    app = create_app()
    async with TestClient(app) as client:
        resp = await client.get("/api/status")
        assert resp.status_code == 200
        assert resp.json()["ok"] is True

        features = await client.get("/features")
        assert features.status_code == 200
"""

    test_guardrails_py = """\"\"\"Architecture & security guardrail tests preventing regressions.\"\"\"

from __future__ import annotations

from pathlib import Path

from crapload.testing.architecture import check_app_slice_boundaries, check_skinny_views

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def test_skinny_views_and_slice_boundaries() -> None:
    assert check_skinny_views(PROJECT_ROOT / "server") == []
    assert check_app_slice_boundaries(PROJECT_ROOT / "server" / "apps") == []


def test_agents_md_size_and_compose_port_security() -> None:
    agents = PROJECT_ROOT / "AGENTS.md"
    if agents.is_file():
        assert agents.stat().st_size < 24_000
    for compose_name in ("docker-compose.yml", "docker-compose.dev.yml"):
        compose_path = PROJECT_ROOT / compose_name
        if compose_path.is_file():
            content = compose_path.read_text(encoding="utf-8")
            assert "0.0.0.0:5432" not in content
            assert "0.0.0.0:6379" not in content
"""

    _write_file(root / "VERSION", "0.1.0\n")
    _write_file(root / ".env.example", env_example)
    _write_file(root / ".env", env_local)
    _write_file(root / ".gitignore", gitignore)
    _write_file(root / "pyproject.toml", pyproject)
    _write_file(root / "docker-compose.yml", compose_yml)
    _write_file(root / "docker-compose.dev.yml", compose_dev_yml)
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
    },
    "playwright": {
      "command": "npx",
      "args": [
        "-y",
        "@playwright/mcp@latest",
        "--browser",
        "chromium",
        "--headless",
        "--isolated",
        "--ignore-https-errors",
        "--viewport-size",
        "1440x900"
      ]
    }
  }
}
"""
    agent_permissions_example = """{
  "permissions": {
    "allow": [
      "command(make check)",
      "command(make test)",
      "command(make format)",
      "command(make typecheck)",
      "command(make doctor)",
      "command(make status)",
      "command(make urls)",
      "command(make logs)",
      "command(make pull-bugs)",
      "command(make verify-backup)",
      "command(make swarm-status)",
      "command(make help)",
      "command(uv run pytest)",
      "command(uv run ruff)",
      "command(uv run crapload doctor)",
      "command(uv run crapload manifest)",
      "command(uv run crapload routes)",
      "command(uv run crapload schema)",
      "command(uv run crapload logs)",
      "command(uv run crapload pull-bugs)",
      "command(uv run crapload swarm status)",
      "command(bun run --cwd client format)",
      "command(bun run --cwd client format:check)",
      "command(bun run --cwd client typecheck)",
      "command(bun run --cwd client build)",
      "command(git status)",
      "command(git diff)",
      "command(git log)",
      "command(git branch)",
      "command(git show)",
      "command(docker ps)",
      "command(docker compose ps)",
      "command(docker compose logs)",
      "command(docker service ls)",
      "command(docker service logs)",
      "command(tailscale status)",
      "command(tailscale serve status)",
      "command(curl -s http://127.0.0.1)",
      "command(curl -fsS http://127.0.0.1)"
    ],
    "deny": [
      "command(rm -rf)",
      "command(sudo)",
      "command(make purge)",
      "command(git push --force)",
      "command(git push -f)",
      "command(git reset --hard)",
      "command(docker system prune)",
      "command(docker volume rm)",
      "command(docker volume prune)",
      "command(dd)",
      "command(mkfs)"
    ]
  }
}
"""
    claude_settings_json = """{
  "permissions": {
    "allow": [
      "Bash(make check)",
      "Bash(make test)",
      "Bash(make format)",
      "Bash(make typecheck)",
      "Bash(make doctor)",
      "Bash(make status)",
      "Bash(make urls)",
      "Bash(make logs:*)",
      "Bash(make pull-bugs)",
      "Bash(make verify-backup:*)",
      "Bash(make swarm-status)",
      "Bash(make help)",
      "Bash(uv run pytest:*)",
      "Bash(uv run ruff:*)",
      "Bash(uv run crapload doctor:*)",
      "Bash(uv run crapload manifest:*)",
      "Bash(uv run crapload routes:*)",
      "Bash(uv run crapload schema:*)",
      "Bash(uv run crapload logs:*)",
      "Bash(uv run crapload pull-bugs:*)",
      "Bash(uv run crapload swarm status:*)",
      "Bash(bun run --cwd client format:*)",
      "Bash(bun run --cwd client typecheck)",
      "Bash(bun run --cwd client build)",
      "Bash(git status:*)",
      "Bash(git diff:*)",
      "Bash(git log:*)",
      "Bash(git branch:*)",
      "Bash(git show:*)",
      "Bash(docker ps:*)",
      "Bash(docker compose ps:*)",
      "Bash(docker compose logs:*)",
      "Bash(docker service ls:*)",
      "Bash(docker service logs:*)",
      "Bash(tailscale status:*)",
      "Bash(tailscale serve status:*)",
      "Bash(curl -s http://127.0.0.1:*)",
      "Bash(curl -fsS http://127.0.0.1:*)",
      "mcp__crapload__*",
      "mcp__playwright__*"
    ],
    "deny": [
      "Bash(rm -rf:*)",
      "Bash(sudo:*)",
      "Bash(make purge:*)",
      "Bash(git push --force:*)",
      "Bash(git push -f:*)",
      "Bash(git reset --hard:*)",
      "Bash(docker system prune:*)",
      "Bash(docker volume rm:*)",
      "Bash(docker volume prune:*)",
      "Bash(dd:*)",
      "Bash(mkfs:*)"
    ]
  }
}
"""
    _write_file(root / ".agents" / "plugins" / "crapload-app" / "plugin.json", agent_plugin_json)
    _write_file(root / ".agents" / "plugins" / "crapload-app" / "mcp_config.json", agent_mcp_json)
    _write_file(root / ".agents" / "permissions.example.json", agent_permissions_example)
    _write_file(root / ".claude" / "settings.json", claude_settings_json)
    _write_file(root / ".githooks" / "pre-commit", pre_commit, executable=True)
    _write_file(root / ".githooks" / "commit-msg", commit_msg, executable=True)

    _write_file(root / "server" / "__init__.py", "")
    _write_file(root / "server" / "settings.py", server_settings)
    _write_file(root / "server" / "models.py", server_models)
    _write_file(root / "server" / "services.py", server_services)
    _write_file(root / "server" / "views.py", server_views)
    _write_file(root / "server" / "routes.py", server_routes)
    _write_file(root / "server" / "app.py", server_app)
    _write_file(root / "server" / "apps" / "__init__.py", "")

    client_prettierrc = """{
  "semi": false,
  "singleQuote": true,
  "printWidth": 100,
  "trailingComma": "all"
}
"""

    _write_file(root / "client" / "package.json", client_pkg)
    _write_file(root / "client" / ".prettierrc.json", client_prettierrc)
    if not client_release:
        vendor_client_package(root / "client" / "vendor" / "crapload-client")
    _write_file(root / "client" / "index.html", client_html)
    _write_file(root / "client" / "tsconfig.json", client_tsconfig)
    _write_file(root / "client" / "vite.config.ts", client_vite)
    _write_file(root / "client" / "src" / "env.d.ts", client_env_dts)
    _write_file(root / "client" / "src" / "style.css", client_css)
    _write_file(root / "client" / "src" / "main.ts", client_main)
    _write_file(root / "client" / "src" / "ssr.ts", client_ssr)
    _write_file(root / "client" / "src" / "App.vue", client_app_vue)

    pages_template_dir = Path(__file__).resolve().parent / "templates" / "pages"
    copied_pages = False
    if pages_template_dir.is_dir():
        for page_file in sorted(pages_template_dir.glob("*.vue")):
            _write_file(
                root / "client" / "src" / "pages" / page_file.name,
                page_file.read_text(encoding="utf-8"),
            )
            copied_pages = True
    if not copied_pages:
        _write_file(root / "client" / "src" / "pages" / "HomePage.vue", client_home_vue)

    _write_file(root / "client" / "src" / "generated" / "backend.ts", client_backend_ts)

    _write_file(root / "tests" / "__init__.py", "")
    _write_file(root / "tests" / "test_app.py", test_app_py)
    _write_file(root / "tests" / "test_architecture_guardrails.py", test_guardrails_py)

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
    "upgrade_client_package",
    "vendor_client_package",
]
