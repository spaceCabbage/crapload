# Crapload Master Roadmap & Task Tracker

Master issue and task tracker for building `crapload` across all 5 phases. Update checkboxes and the summary table as tasks are completed.

## Phase Progress Summary

| Phase | Scope | Completed | Total | Status |
|---|---|---|---|---|
| Phase 0 | Repo Hygiene, Git Hooks, Licensing, Exact Pins, Dual `AGENTS.md` | 6 | 6 | Complete |
| Phase 1 | Served-Ready Docs & Core Python Framework (`utils` -> `testing`) | 14 | 20 | In Progress |
| Phase 2 | Native WS Bridge, `@backend` Codegen, `@crapload/client`, Bun Vue SSR, `LiveView` | 0 | 8 | Planned |
| Phase 3 | Auth Suite, Passkeys/OAuth2, Workspaces, 30+ Mobile UI Kit, PWA/Web Push | 0 | 10 | Planned |
| Phase 4 | Per-App `/admin` Control Plane, `SKIP LOCKED` Jobs/Cron, Email, Media/S3, Audit | 0 | 9 | Planned |
| Phase 5 | `ops/` Hardening & Backups, CLI/Docker Orchestration, `starter/`, `site/` App & E2E | 0 | 12 | Planned |

---

## Phase 0 — Repo Hygiene, Git Practices, Licensing & Packaging
- [x] `#001` Set default branch to `main` and configure `.gitignore`, `.gitattributes`, `.editorconfig`
- [x] `#002` Create and activate `.githooks/commit-msg` (Conventional Commits) and `.githooks/pre-commit` (secret/env/key guard, `<24KB` AGENTS check, ruff lint)
- [x] `#003` Establish clean-room MIT licensing (`LICENSE`, `THIRD_PARTY_LICENSES.md`, Valkey BSD-3-Clause default)
- [x] `#004` Configure `pyproject.toml` with `requires-python = ">=3.13"` and 3 exact-pinned (`==`) runtime deps + `uv.lock`
- [x] `#005` Create dual agent instructions (`AGENTS.md` for framework builders + `AGENTS.md.tmpl` for generated apps) and root `Makefile`
- [x] `#006` Create master project roadmap & task tracker (`ROADMAP.md`)

## Phase 1 — Core Documentation & Python Framework

### Core Documentation (`docs/`)
- [x] `#007` Author `docs/ARCHITECTURE.md` (frontmatter-ready, full 5-phase architecture + `site/` + `/llms.txt`)
- [x] `#008` Author `docs/GETTING_STARTED.md` (zero-to-app onboarding, models, CBVs, Vue pages, deploy)
- [x] `#009` Author `docs/MODULES.md` (toggleable batteries via `ENABLED_MODULES` and `.env`)
- [x] `#010` Author `docs/OPS_PLAYBOOK.md` (Debian/Ubuntu hardening, `DOCKER-USER`, multi-env deploy, S3/R2 backups)
- [x] `#011` Author `docs/AI_AGENT_DX.md` (dual `AGENTS.md`, `/llms.txt`, `Accept: text/markdown`, `--json` CLI introspection)

### Slice A: Foundation (`utils`, `config`, `logging`, `signals`, `modules`)
- [x] `#012` Implement `crapload.version` & `crapload.utils.ulid` (monotonic 26-char Crockford Base32 ULIDs)
- [x] `#013` Implement `crapload.utils.crypto` (`hashlib.scrypt` password hashing, CSPRNG tokens, HMAC timestamped signing)
- [x] `#014` Implement `crapload.config` (pure-stdlib `.env` / `.env.<env>` parser, typed `Settings`, strict staging/prod validation)
- [x] `#015` Implement `crapload.logging` (`request_id_var`, colored dev console, JSONL structured logs, gzip rotation, `tail_logs`)
- [x] `#016` Implement `crapload.signals` & `crapload.modules` (sync/async `Signal[T]`, built-in lifecycle/auth signals, `ModuleRegistry`)

### Slice B: Data Layer (`db`, `redis`, `orm`, `migrate`)
- [x] `#017` Implement `crapload.db` (`DatabasePool` asyncio pool over `psycopg.AsyncConnection`, savepoints, `LISTEN/NOTIFY`, DDL dialect)
- [x] `#018` Implement `crapload.redis` (pure-Python async RESP2/RESP3 client for Valkey/Redis + sliding-window `rate_limit`)
- [x] `#019` Implement `crapload.orm` (`BaseModel`, typed `Field`/`ForeignKey`/`ManyToMany`/`JSONField`/`SearchVectorField`, immutable `QuerySet[T]`, `Q`, FTS `search`, `paginate`)
- [x] `#020` Implement `crapload.migrate` (Schema AST, snapshot differ, reversible `UP_SQL`/`DOWN_SQL`, `makemigrations`/`migrate`/`rollback`)

### Slice C: Web, CBVs, RBAC & Testing (`http`, `cbv`, `rbac`, `testing`)
- [ ] `#021` Implement `crapload.http` (`Request`, `Response` hierarchy, `HTTPException`, explicit `Router`, security/CSRF/logging/hosts middleware, `CraploadApp`, `/api/ping`, `/api/health`)
- [ ] `#022` Implement `crapload.cbv` (dataclass `Schema`, composable `Permission`s, `ScopedRateThrottle`, `APIView`, `ResourceView`, `ActionView`)
- [ ] `#023` Implement `crapload.rbac.models` (`User`, `Group`, `Permission`, `UserGroup`, `GroupPermission`, `UserPermission`)
- [ ] `#024` Implement `crapload.testing.TestClient` and `crapload.cli` stub entry point
- [ ] `#025` Build Phase 1 unit & ASGI integration test suite (`tests/test_*.py`) and pass `make check`
- [ ] `#026` Verify Phase 1 lint, tests, and clean Conventional Commits history

## Phase 2 — Native Bridge, Bun Vue SSR & LiveView
- [ ] `#027` Implement `crapload.ws` pure-ASGI RFC 6455 transport (`wsproto`) with multiplexed channels & auth binding
- [ ] `#028` Implement `crapload.wire` RPC dispatcher & TypeScript `@backend` client/type codegen from CBVs
- [ ] `#029` Implement `crapload.inertia` (`PageView`, SSR HTML shell, `<head>` SEO injection, View Transitions payloads)
- [ ] `#030` Implement Bun Vue 3 SSR bridge (`vue/server-renderer` worker + fallback hydration)
- [ ] `#031` Implement `crapload.live` Elixir-style `LiveView` goroutine-like asyncio actors (HTML diff + LiveVue props)
- [ ] `#032` Build zero-dep `@crapload/client` (`useQuery`, `useMutation`, `useInfiniteQuery`, `useSubscription`, `<LiveView>`, `<Link>`, `useHead`, `useAuth`, `useFlag`)
- [ ] `#033` Wire Valkey/Postgres `LISTEN/NOTIFY` live cache invalidation across WebSocket subscriptions
- [ ] `#034` Add Phase 2 WebSocket, SSR, `@crapload/client`, and LiveView test suite

## Phase 3 — Auth Suite, Security, Workspaces & Mobile UI Kit
- [ ] `#035` Implement Valkey-cached Postgres cookie sessions (`HttpOnly`/`Secure`/`SameSite`) + Personal API Tokens (Bearer)
- [ ] `#036` Implement config-toggled Auth flows (Login, Profile, Sessions/Devices, Register, Password Reset, Email Verification, Magic Links)
- [ ] `#037` Implement pure-Python WebAuthn/Passkeys & OAuth2 (Google/GitHub) providers
- [ ] `#038` Implement toggleable Multi-Tenant Workspaces/Organizations module (org switcher, invites, tenant queryset scoping)
- [ ] `#039` Build Tailwind v4 OKLCH 1-file `@theme` tokens, zero-flash `useTheme`, and 7x4x3 `useVariants`
- [ ] `#040` Build all 20 Foolstack parity UI components in Vue 3 + TypeScript (`Button`, `Input`, `Modal`, `Select`, etc.)
- [ ] `#041` Build 10+ Mobile Edge-to-Edge primitives (`AppShell`, `BottomTabBar`, `TopAppBar`, `BottomSheet`, `PullToRefresh`, `SwipeActions`, `Toast`, `Skeleton`, `CommandPalette`, `InstallPrompt`)
- [ ] `#042` Build dev-only `/dev/showcase` interactive gallery & floating DevTools dock
- [ ] `#043` Implement native PWA generator (manifest, Service Worker SWR caching, pure-Python VAPID Web Push)
- [ ] `#044` Add Phase 3 Auth, Passkeys, Workspaces, and UI component tests

## Phase 4 — Batteries & Per-App `/admin` Control Plane
- [ ] `#045` Implement Postgres `SKIP LOCKED` persistent job queue, retries, dead-letter table, and cron scheduler
- [ ] `#046` Implement Email engine (dev console + `/dev/mailbox` live preview UI + Prod Resend API & SMTP)
- [ ] `#047` Implement Media & File Storage (local `/data/mediafiles` + pure-Python S3 SigV4 client + MIME checks)
- [ ] `#048` Implement Feature Flags & Dynamic Runtime Settings (Valkey-cached, zero-redeploy)
- [ ] `#049` Implement In-App Realtime Notification Center (DB + WS toast/badge push + mobile drawer)
- [ ] `#050` Implement Security & Model Audit Log wired to auth/model signals
- [ ] `#051` Build LiveView `/admin` Model CRUD (`@admin.register`, `list_display`, `search_fields`, `list_filter`, bulk actions, CSV/JSON export)
- [ ] `#052` Build `/admin` Users/Sessions/RBAC/Impersonation, Live Ops/Metrics, Jobs/Cron, Flags, Mail, and Audit consoles (with `ADMIN_ALLOWED_IPS` guard)
- [ ] `#053` Add Phase 4 batteries and `/admin` integration tests

## Phase 5 — Ops Hardening, CLI, `starter/`, `site/` App & E2E
- [ ] `#054` Implement `ops/provision.sh` (Debian 13 / Ubuntu 24.04 hardening: non-root user, SSH/Tailscale-only, UFW + `DOCKER-USER`, fail2ban, unattended-upgrades, sysctl, swap, Docker daemon hardening)
- [ ] `#055` Implement `make deploy` (`development`/`staging`/`production`, Docker Compose / Swarm / systemd via `.env`, pre-deploy DB snapshot, `/health` gate, rollback)
- [ ] `#056` Implement encrypted S3/R2 backups (`make backup`, `make restore`, `make backup-verify`, retention pruning, systemd timer)
- [ ] `#057` Expand `crapload` CLI (`new`, `startapp`, `dev`, `up`/`down`/`logs`/`status`, `migrations`/`migrate`/`rollback`, `superuser`, `seed`, `shell`, `generate`, `routes --json`, `schema --json`, `doctor --json`, `logs --json`)
- [ ] `#058` Implement Seeders, Factories & ephemeral rollback DB test fixtures (`make seed`)
- [ ] `#059` Build complete `starter/` app template (Docker Compose + Valkey + Postgres + Caddy + upgraded `Makefile` + `AGENTS.md.tmpl`)
- [ ] `#060` Build official `site/` showcase, docs & installer app in-repo (Home page, copyable `curl ... | sh` install script, live served `/docs`, `/llms.txt`, `/llms-full.txt`, `Accept: text/markdown`, SEO/OG/JSON-LD/sitemap, live demos)
- [ ] `#061` Scaffold a fresh project with `crapload new` and verify `make check` & `make test`
- [ ] `#062` Run Playwright headless verification across `site/`, `/admin`, `/dev/showcase`, `/dev/mailbox`, auth, LiveView, and mobile viewports (0 console/network errors)
- [ ] `#063` Final audit of `ROADMAP.md`, `LICENSE`, `THIRD_PARTY_LICENSES.md`, `AGENTS.md` sizes, and clean git status
