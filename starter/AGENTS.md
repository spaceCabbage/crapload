# AGENTS.md — Crapload Starter App Developer & AI Guide

This project runs on **Crapload** (modern async Python 3.13+ backend + Vue 3 / TypeScript / Tailwind v4 frontend with Bun Vue SSR, Postgres 17, Valkey 8, and Caddy).

## 1. Fast Orientation
- **Domain**: `localhost` (`ENVIRONMENT` in `.env`: `development` | `staging` | `production`).
- **Backend**: `server/` — async Python models, migrations, CBVs (`PageView`, `ResourceView`, `ActionView`, `LiveView`), explicit routes, modules configured via `ENABLED_MODULES`.
- **Frontend**: `client/` — Vue 3 `<script setup lang="ts">`, Tailwind v4 OKLCH `@theme`, `@phosphor-icons/vue`, and `@crapload/client` (`useQuery`, `useMutation`, `useSubscription`, `<LiveView>`, `<Link>`, `useHead`, `useAuth`, `useFlag`, `useTheme`).
- **Data**: `./data/` (`logs/app.jsonl`, `mediafiles/`, `staticfiles/`). Never commit `.env` or secrets.

## 2. Essential Commands (`Makefile` First)
Always prefer `make` / `crapload` over raw `docker compose` or ad-hoc scripts:
- `make setup` — Create `.env` with CSPRNG `SECRET_KEY`, sync deps, install client packages.
- `make up` / `make up-ts` — Start stack locally (`127.0.0.1`) or over Tailnet (`tailscale0`).
- `make logs [s|c|r|d|w]` — Follow container logs (`s`=server, `c`=client, `r`=valkey, `d`=caddy, `w`=worker).
- `make pull-bugs` — Export captured bug reports, console/network errors, screenshots, and correlated server logs to `data/bugs_export/`.
- `make status` / `make urls` — Inspect Compose container health, `/api/health`, and local/Tailscale URLs.
- `make dev` — Run hot-reload server + Vite dev server.
- `make makemigrations` / `make migrate` — Django-style DAG migrations (`OPERATIONS`, `showmigrations`, `sqlmigrate`, `squashmigrations`, `--check`, `--plan`, `--drift`).
- `uv run crapload upgrade-client` — Refresh locally vendored `@crapload/client` or pin a GitHub Release tag (`--release v0.1.0`).
- `make superuser` / `make seed` — Create admin user or run idempotent seeders.
- `make test` / `make check` — Run pytest + ruff + prettier + vue-tsc checks.
- `make deploy ENV=staging|production` — Pre-deploy DB snapshot, migrate, `/api/health` gate, rollback on failure.
- `make backup` / `make restore` — Encrypted Postgres + media backups to S3/R2.

## 3. Machine-Readable AI Introspection
Use these JSON commands before guessing routes, models, or logs:
```bash
uv run crapload routes --json         # Every registered PageView, ResourceView, LiveView, Action
uv run crapload schema --json         # All ORM models, fields, FKs, and indexes
uv run crapload doctor --json         # Config, DB, Valkey, disk, and security posture checks
uv run crapload logs --tail 100 --json
```
Dev-only browser tools (disabled in production): `/dev/showcase`, `/dev/mailbox`, `/dev/logs`, `/dev/queries`.

## 4. Building Features (Golden Paths & Architectural Guardrails)
1. **Keep Views Thin (`services.py`) + Auto-DI (`crapload.di`)**: Put multi-step domain mutations and side effects in `services.py` (see `starter/server/services.py`). CBVs/`PageView`/`LiveView`/`@task` handlers automatically inject typed parameters (`Schema`, `User`, `Workspace`, `Settings`, `DatabasePool`, `Depends`/`Provide`); use `TestClient.override(...)` in tests.
2. **Respect Slice Boundaries**: Vertical slices under `server/apps/<slice>/` may only cross-import another slice's public `services.py` or `schemas.py` (`uv run crapload doctor --json` enforces this).
3. **Add/Update a Model**: Inherit from `crapload.orm.BaseModel` or `SoftDeleteModel` (auto ULID `id`, `created_at`, `updated_at`), then run `make makemigrations` and `make migrate`.
4. **Expose Data (No Manual REST/Axios)**: Create a `ResourceView` or `ActionView` with explicit `permission_classes` (`IsAuthenticated`, `HasPermission(...)`, `HasGroup(...)`) and `throttle_classes`. Register routes explicitly and run `uv run crapload generate` so `@backend` types update.
5. **Render a Page & UI**: Use `PageView` for SSR-rendered Vue pages (`client/src/pages/*.vue`) and `@crapload/client` (`useQuery`, `useMutation`, `<LiveView>`, OKLCH UI components). Never install Axios, Pinia, Vue Router, or TanStack Query.

## 5. Security & Git Rules
- Default `permission_classes = [IsAuthenticated]`; explicitly mark public endpoints `AllowAny`.
- Registration & password reset are toggled via `AUTH_ALLOW_REGISTRATION` / `AUTH_ALLOW_PASSWORD_RESET` in `.env`.
- Never expose Postgres (`5432`) or Valkey (`6379`) on `0.0.0.0`.
- Use `.agents/skills/` (`crapload-feature-slice`, `crapload-stripe-billing`, `crapload-liveview-ssr`, `crapload-ops-security`) and `.agents/plugins/crapload-app/` (`crapload mcp`).
- Pre-approved safe commands: `.claude/settings.json` auto-approves safe routine commands (`make check`, `make test`, `make status`, `make logs`, `make pull-bugs`, `uv run pytest`, `uv run crapload ...`) and denies destructive ones (`rm -rf`, `sudo`, `make purge`, `git push --force`). For Antigravity CLI, copy/merge `.agents/permissions.example.json` into `~/.gemini/antigravity-cli/settings.json` or manage via `/permissions`.
- Follow Conventional Commits (`feat(...)`, `fix(...)`, `docs(...)`, `ops(...)`, `test(...)`). Keep this `AGENTS.md` under 24,000 bytes.
