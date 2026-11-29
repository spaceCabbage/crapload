# AGENTS.md — Crapload Framework Builder Guide

Instructions for AI agents developing and maintaining the `crapload` framework itself. (End-user application instructions live in `packages/crapload/src/crapload/templates/AGENTS.md.tmpl`.)

## 1. Mission & Core Principles
- **What `crapload` is**: A modern, minimal-dependency, batteries-included async Python 3.13+ + Vue 3 (TS, Tailwind v4, Bun SSR) fullstack framework inspired by Django/DRF + Inertia + Phoenix LiveView + TanStack Query.
- **Clean-room MIT license**: All code in `crapload` is authored from scratch under MIT. **Never** copy code from `foolstack/` (AGPL-3.0). Default cache/pubsub container is BSD-3-Clause **Valkey 8** (100% RESP2/RESP3 Redis-compatible).
- **Ages well**: Boring, explicit, stdlib-first abstractions; zero framework magic that hides SQL, routes, or network protocols; exact `==` dependency pins everywhere.
- **Reference repo**: `foolstack/` is kept gitignored at repo root strictly as read-only design inspiration. **Never modify `foolstack/`**.

## 2. Strict Dependency & Stdlib Rules
- **Python runtime dependencies** in `pyproject.toml` MUST stay strictly at **6 exact-pinned packages**:
  1. `psycopg[binary]` (ONLY imported inside `crapload.db.pool`)
  2. `psycopg-pool` (ONLY imported inside `crapload.db.pool`)
  3. `uvicorn[standard]` (ONLY imported when serving/running ASGI server)
  4. `wsproto` (ONLY imported inside `crapload.ws`)
  5. `cryptography` (ONLY imported inside `crapload.utils.crypto`, `crapload.auth.passkeys`, and `crapload.pwa.push`)
  6. `httpx` (ONLY imported in HTTP/integration/battery layers — forbidden in `utils`, `config`, `db`, `redis`, `orm`, `migrate`)
- **Everything else in `packages/crapload` MUST use Python 3.13+ standard library only**:
  - `.env` parsing (`crapload.config`), colored + JSON rotating logs (`crapload.logging`), async RESP2/RESP3 Redis client (`crapload.redis`), scrypt/HMAC crypto (`crapload.utils.crypto`), ULIDs (`crapload.utils.ulid`), schema validation (`crapload.cbv.schema`), ORM/migrations (`crapload.orm`, `crapload.migrate`), ASGI router/middleware/CBVs (`crapload.http`, `crapload.cbv`), and `crapload.di`.
  - **Never** add `django`, `pydantic`, `starlette`, `fastapi`, `redis`, `loguru`, `python-dotenv`, `sqlalchemy`, `requests`, `aiohttp`, `boto3`, `stripe`, `openai`, or `celery`.
- **Frontend (`packages/crapload-client` / starter)**: Keep strictly minimal pinned `vue`, `@phosphor-icons/vue`, `tailwindcss`, `@tailwindcss/vite`, `vite`, `@vitejs/plugin-vue`, `typescript`, `vue-tsc`. No `axios`, `pinia`, `@tanstack/vue-query`, `vue-router`, or `@unhead/vue`.

## 3. Repository Layout
```text
crapload/
├── .githooks/                      # Enforced pre-commit + commit-msg hooks
├── pyproject.toml                  # Exact-pinned Python deps + ruff/pytest config
├── Makefile                        # Repo dev commands (setup, lint, test, check)
├── docs/                           # Served-ready framework docs (frontmatter MD)
├── packages/
│   ├── crapload/src/crapload/      # Core Python framework + CLI + templates
│   │   ├── utils/                  # ulid, crypto (pure stdlib)
│   │   ├── db/                     # pool (psycopg), dialect (DDL types)
│   │   ├── orm/                    # fields, models, BaseModel, QuerySet, Q
│   │   ├── migrate/                # schema AST, differ, transactional runner
│   │   ├── http/                   # ASGI Request, Response, Router, Middleware, App
│   │   ├── cbv/                    # Schema, Permissions, Throttling, ResourceView
│   │   ├── rbac/                   # User, Group, Permission models
│   │   ├── testing/                # In-process ASGI TestClient
│   │   └── templates/              # Scaffold templates (incl. AGENTS.md.tmpl)
│   └── crapload-client/            # Phase 2+: @crapload/client + Mobile UI Kit
├── ops/                            # Phase 5: VPS hardening, deploy, backup scripts
├── site/                           # Phase 5: Official showcase, docs & installer app
├── starter/                        # Phase 5: Reference starter template
└── tests/                          # Framework unit & ASGI integration tests
```

## 4. Architecture & Dependency Direction
Keep imports strictly acyclic:
`utils` -> `config` -> `logging` / `signals` / `modules` -> `db` / `redis` -> `orm` -> `migrate` / `rbac` -> `http` -> `cbv` -> `testing`.
- `QuerySet` MUST remain immutable (every chain clones) and MUST parameterize all values (`%s`), never formatting values into SQL strings.
- `Settings.validate()` MUST fail fast in `staging` and `production` on weak/default `SECRET_KEY` or unsafe `DOMAIN`/`ALLOWED_HOSTS`.
- `CSRFMiddleware` MUST exempt safe HTTP methods and Bearer-authenticated API calls while enforcing `Sec-Fetch-Site` + signed CSRF token on cookie mutations.

## 5. Git Practices & Workflow
- **Branching & Auto-Release**: Do day-to-day work on the `dev` branch (never commit directly to `main`). Pushing to `dev` or opening a PR into `main` runs `.github/workflows/ci.yml` (`verify` + live Postgres 17/Valkey 8 `integration`). Merging/pushing to `main` runs `.github/workflows/release.yml`, which gates on full CI, bumps SemVer from Conventional Commits via `ops/release_version.py`, tags `vX.Y.Z`, builds wheel/sdist/client tarball + `SHA256SUMS.txt`, and publishes a GitHub Release automatically.
- Hooks are configured via `git config core.hooksPath .githooks`.
- **Commit messages**: Conventional Commits enforced by `.githooks/commit-msg`:
  `feat(orm): ...`, `fix(http): ...`, `docs(ops): ...`, `test(core): ...`, `chore(repo): ...`.
- **Master Roadmap**: Keep `ROADMAP.md` updated (`[x]` + progress table) whenever tasks are completed.
- **Size limit**: Keep both `AGENTS.md` and `AGENTS.md.tmpl` **under 24,000 bytes** (checked by `pre-commit` and `make check`).
- **Verification**: Before every commit / completion, run:
  ```bash
  make check
  ```

## 6. Repo-Local Agent Skills & MCP Setup
- **Workspace Skills (`.agents/skills/`)**: Load `crapload-feature-slice`, `crapload-stripe-billing`, `crapload-liveview-ssr`, `crapload-ops-security`, or `crapload-framework-dev` when working in those domains.
- **Built-In MCP Plugin (`.agents/plugins/crapload-dev/` & `starter/.agents/plugins/crapload-app/`)**: Configures BOTH `crapload mcp` (`crapload_doctor`, `crapload_manifest`, `crapload_routes`, `crapload_schema`, `crapload_docs`, `crapload_logs` with live file+Docker log tail & secret redaction, `crapload_migration_preview`, `crapload_swarm_status`) AND portable headless `playwright` MCP (`npx -y @playwright/mcp@latest --browser chromium --headless --isolated --ignore-https-errors`).
- **Live Agent Debugging**: Inspect live logs via `crapload_logs` (`source="auto"|"files"|"docker"`, `service="server"|"worker"|"caddy"|"client"`), `make -C starter logs s w`, `uv run crapload logs --tail 100 --json`, and `make -C starter pull-bugs` (exports captured browser/console/network/server logs into `data/bugs_export/`). Always verify UI & console/network cleanliness via Playwright MCP on `https://<tailscale-host>` or `http://127.0.0.1:8000`.
- **Pre-Approved Safe Commands**: `.claude/settings.json` pre-approves safe read/test/lint/inspect commands (`make check`, `make test`, `make status`, `make logs`, `uv run pytest`, `uv run crapload ...`, `bun run ...`, `git status/diff/log`, `docker ps/compose logs`, `curl http://127.0.0.1...`) while denying destructive commands (`rm -rf`, `sudo`, `make purge`, `git push --force`). `.agents/permissions.example.json` provides the matching Antigravity `settings.json` template to merge into `~/.gemini/antigravity-cli/settings.json` or apply via `/permissions`.
- **Docs MCP**: Use `context7` when checking evolving Vue 3, Tailwind v4, Vite, or Caddy v2 syntax.
