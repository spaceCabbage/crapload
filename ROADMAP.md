# Crapload Master Roadmap & Task Tracker

Master issue and task tracker for building `crapload` across all 7 phases. Update checkboxes and the summary table as tasks are completed.

## Phase Progress Summary

| Phase | Scope | Completed | Total | Status |
|---|---|---|---|---|
| Phase 0 | Repo Hygiene, Git Hooks, Licensing, Exact Pins, Dual `AGENTS.md` | 6 | 6 | Complete |
| Phase 1 | Served-Ready Docs & Core Python Framework (`utils` -> `testing` + OpenAPI/Metrics/ORM Mixins) | 22 | 22 | Complete |
| Phase 2 | Native WS Bridge, Presence, `@backend` Codegen, `@crapload/client`, Offline Sync, Bun SSR, `LiveView` | 10 | 10 | Complete |
| Phase 3 | Auth Suite, Passkeys/OAuth2, Workspaces, i18n/RTL, 32+ Mobile UI Kit, PWA/Web Push | 12 | 12 | Complete |
| Phase 4 | Per-App `/admin` Control Plane, Jobs, Email, Media/S3, Webhooks, Stripe Billing, AI/LLM, Error Inbox | 13 | 13 | Complete |
| Phase 5 | `ops/` Hardening & Backups, CLI/Scaffold/Docker, `starter/` + CI, `site/` App, Guardrails & Swarm | 31 | 31 | Complete |
| Phase 6 | Production Hardening: 6-Dep Crypto/Pool/HTTPX, WS Perf, GitHub-Only Packaging, Dogfooding & Tests | 10 | 10 | Complete |
| Phase 7 | Django-Worthy Migration Engine (DAG, Operations, Zero-Downtime) & Typed Auto Dependency Injection | 6 | 6 | Complete |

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

### Slice C: Web, CBVs, RBAC, Interop & Testing (`http`, `cbv`, `rbac`, `testing`)
- [x] `#021` Implement `crapload.http` (`Request`, `Response` hierarchy, `HTTPException`, explicit `Router`, security/CSRF/logging/hosts middleware, `CraploadApp`, `/api/ping`, `/api/health`)
- [x] `#022` Implement `crapload.cbv` (dataclass `Schema`, composable `Permission`s, `ScopedRateThrottle`, `APIView`, `ResourceView`, `ActionView`)
- [x] `#023` Implement `crapload.rbac.models` (`User`, `Group`, `Permission`, `UserGroup`, `GroupPermission`, `UserPermission`)
- [x] `#024` Implement `crapload.testing.TestClient` and `crapload.cli` stub entry point
- [x] `#025` Add `SoftDeleteModel`, `VersionedModel`, and `pgvector` `VectorField` (HNSW + `.nearest()`) to ORM & migrations
- [x] `#026` Add `IdempotencyMiddleware`, Prometheus `/metrics`, OpenAPI 3.1 (`/api/openapi.json` + `/api/docs`), and streaming CSV/JSONL export/import mixin
- [x] `#027` Build Phase 1 unit & ASGI integration test suite (`tests/test_*.py`) and pass `make check`
- [x] `#028` Verify Phase 1 lint, tests, and clean Conventional Commits history

## Phase 2 — Native Bridge, Presence, Bun Vue SSR & LiveView
- [x] `#029` Implement `crapload.ws` pure-ASGI RFC 6455 transport (`wsproto`) with multiplexed channels & auth binding
- [x] `#030` Implement `PresenceTracker` over `ChannelHub` + Valkey/Redis for live "who's online/viewing/typing"
- [x] `#031` Implement `crapload.wire` RPC dispatcher & TypeScript `@backend` client/type codegen from CBVs
- [x] `#032` Implement `crapload.inertia` (`PageView`, SSR HTML shell, `<head>` SEO injection, View Transitions payloads)
- [x] `#033` Implement Bun Vue 3 SSR bridge (`vue/server-renderer` worker + fallback hydration)
- [x] `#034` Implement `crapload.live` Elixir-style `LiveView` asyncio actors (HTML diff + LiveVue props + token streaming)
- [x] `#035` Build zero-dep `@crapload/client` (`useQuery`, `useMutation`, `useInfiniteQuery`, `useSubscription`, `<LiveView>`, `<Link>`, `useHead`, `useAuth`, `useFlag`, `useEntitlements`, `usePresence`)
- [x] `#036` Build Offline-First IndexedDB mutation queue + `Idempotency-Key` auto-replay + `useNetwork()`, `useHaptics()`, `useShare()`, `useWakeLock()`, `useKeyboardInset()`, `useI18n()`
- [x] `#037` Wire Valkey/Postgres `LISTEN/NOTIFY` live cache invalidation across WebSocket subscriptions
- [x] `#038` Add Phase 2 WebSocket, Presence, SSR, `@crapload/client`, and LiveView test suite

## Phase 3 — Auth Suite, Security, Workspaces, i18n/RTL & Mobile UI Kit
- [x] `#039` Implement Valkey-cached Postgres cookie sessions (`HttpOnly`/`Secure`/`SameSite`) + Personal API Tokens (Bearer)
- [x] `#040` Implement config-toggled Auth flows (Login, Profile, Sessions/Devices, Register, Password Reset, Email Verification, Magic Links)
- [x] `#041` Implement pure-Python WebAuthn/Passkeys & OAuth2 (Google/GitHub) providers
- [x] `#042` Implement toggleable Multi-Tenant Workspaces/Organizations module (org switcher, invites, tenant queryset scoping)
- [x] `#043` Implement `crapload.i18n` server-side locale catalogs, `Accept-Language` negotiation, and RTL support
- [x] `#044` Build Tailwind v4 OKLCH 1-file `@theme` tokens, zero-flash `useTheme`, `--keyboard-height` / safe-area utilities, and 7x4x3 `useVariants`
- [x] `#045` Build all 20 Foolstack parity UI components in Vue 3 + TypeScript (`Button`, `Input`, `Modal`, `Select`, etc.) with logical RTL classes
- [x] `#046` Build 12+ Mobile & Collab primitives (`AppShell`, `BottomTabBar`, `TopAppBar`, `BottomSheet`, `PullToRefresh`, `SwipeActions`, `Toast`, `Skeleton`, `CommandPalette`, `InstallPrompt`, `PresenceAvatars`, `OfflineBanner`)
- [x] `#047` Build dev-only `/dev/showcase` interactive gallery & floating DevTools dock
- [x] `#048` Implement native PWA generator (manifest, Service Worker SWR caching, pure-Python VAPID Web Push)
- [x] `#049` Add Phase 3 Auth, Passkeys, Workspaces, i18n, and UI component tests
- [x] `#050` Verify Phase 3 Python checks + `bun run typecheck` + `bun run build`

## Phase 4 — Batteries, Billing, AI/LLM & Per-App `/admin` Control Plane
- [x] `#051` Implement Postgres `SKIP LOCKED` persistent job queue, retries, dead-letter table, and cron scheduler
- [x] `#052` Implement Email engine (dev console + `/dev/mailbox` live preview UI + Prod Resend API & SMTP)
- [x] `#053` Implement Media & File Storage (local `/data/mediafiles` + pure-Python S3 SigV4 client + MIME checks)
- [x] `#054` Implement Feature Flags & Dynamic Runtime Settings (Valkey-cached, zero-redeploy)
- [x] `#055` Implement In-App Realtime Notification Center (DB + WS toast/badge push + mobile drawer)
- [x] `#056` Implement Security & Model Audit Log wired to auth/model signals
- [x] `#057` Implement Self-Hosted Error Inbox (`ErrorGroup`/`ErrorEvent` fingerprinting, server + browser error capture) & Outbound Alerting Hooks (Slack/Discord/Telegram/webhook)
- [x] `#058` Implement Inbound Webhooks (HMAC verification + Postgres dedupe + job dispatch) & Outbound Webhooks (HMAC signing, retries, delivery log)
- [x] `#059` Implement Comprehensive Pure-Stdlib Stripe Billing (`Plan`, `Subscription`, `Order`/`Invoice`, `CreditTransaction`, `UsageEvent`, `Entitlement`, seat sync, metered usage, Customer Portal, `HasEntitlement`/`WithinQuota`, verified webhook handler)
- [x] `#060` Implement Provider-Agnostic Streaming LLM Client (`crapload.ai`: OpenAI/Anthropic/Gemini/Ollama, structured JSON, WS/LiveView token streaming, `AIUsageRecord` ledger, `WithinAIBudget`)
- [x] `#061` Build LiveView `/admin` Model CRUD (`@admin.register`, `list_display`, `search_fields`, `list_filter`, bulk actions, CSV/JSON export, `SoftDeleteModel` Trash Bin)
- [x] `#062` Build `/admin` Users/Sessions/RBAC/Impersonation, Live Ops/Metrics, Jobs/Cron, Flags, Mail, Audit, Error Inbox, Webhooks, Billing, and AI consoles (with `ADMIN_ALLOWED_IPS` guard)
- [x] `#063` Add Phase 4 batteries, billing, AI, and `/admin` integration tests

## Phase 5 — Ops Hardening, CLI, Scaffolder, `starter/`, `site/` App, Guardrails & Agent DX
- [x] `#064` Implement `ops/provision.sh` (Debian 13 / Ubuntu 24.04 hardening: non-root user, SSH/Tailscale-only, UFW + `DOCKER-USER`, fail2ban, unattended-upgrades, sysctl, swap, Docker daemon hardening)
- [x] `#065` Implement `make deploy` (`development`/`staging`/`production`, Docker Compose / Swarm / systemd via `.env`, pre-deploy DB snapshot, `/health` gate, rollback)
- [x] `#066` Implement encrypted S3/R2 backups (`make backup`, `make restore`, `make backup-verify`, retention pruning, systemd timer)
- [x] `#067` Expand `crapload` CLI (`new`, `startapp`, `scaffold <resource>`, `dev`, `up`/`down`/`logs`/`status`, `migrations`/`migrate`/`rollback`, `superuser`, `seed`, `shell`, `generate`, `routes --json`, `schema --json`, `doctor --json`, `logs --json`)
- [x] `#068` Implement Seeders, Factories & ephemeral rollback DB test fixtures (`make seed`)
- [x] `#069` Build complete `starter/` app template (Docker Compose + Valkey + Postgres + Caddy + `.github/workflows/{ci,deploy}.yml` + upgraded `Makefile` + `AGENTS.md.tmpl`)
- [x] `#070` Build official `site/` showcase, docs & installer app in-repo (Home page, copyable `curl ... | sh` install script, live served `/docs`, `/llms.txt`, `/llms-full.txt`, `Accept: text/markdown`, SEO/OG/JSON-LD/sitemap, live demos)
- [x] `#071` Update `docs/` (`ARCHITECTURE.md`, `MODULES.md`) to reflect all final shipped modules
- [x] `#072` Scaffold a fresh project with `crapload new` + `crapload scaffold` and verify `make check` & `make test`
- [x] `#073` Run Playwright headless verification across `site/`, `/admin`, `/dev/showcase`, `/dev/mailbox`, `/api/docs`, auth, LiveView, and mobile viewports (0 console/network errors)
- [x] `#074` Final audit of `ROADMAP.md`, `LICENSE`, `THIRD_PARTY_LICENSES.md`, `AGENTS.md` sizes, and clean git status
- [x] `#075` Implement automated AST import-boundary & 3-dep budget linter (`crapload.testing.architecture` + wired into `crapload doctor --json`)
- [x] `#076` Enforce thin-views / explicit `services.py` domain boundary in `crapload scaffold`/`startapp`, `starter/`, and `AGENTS.md.tmpl`
- [x] `#077` Add Python static type-checking (`make typecheck` / `uvx ty check`) and full-repo `Makefile` checks
- [x] `#078` Add real PostgreSQL 17 + Valkey 8 CI integration service job with `ephemeral_db_transaction` rollback tests in `starter/.github/workflows/ci.yml`
- [x] `#079` Add pure-stdlib `crapload mcp` stdio MCP server, `.agents/skills/` workspace skills, and `.agents/plugins/` configs for both repo and `starter/`
- [x] `#080` Support zero-PyPI direct-from-GitHub onboarding (`uvx --from git+...`, `[tool.uv.sources]`, `ops/install.sh`) and polish flagship `README.md`
- [x] `#081` Upgrade core runtime for horizontal scaling (`*_FILE` Docker Secrets resolution in `Settings.from_env()`, Redis `HDEL`, distributed Valkey `CronScheduler` minute locks, Valkey-backed `PresenceTracker`)
- [x] `#082` Implement pure-stdlib read-only allowlisted Swarm Agent sidecar (`crapload swarm-agent`, `/cluster` redaction) and `SwarmClient` (`crapload.swarm`)
- [x] `#083` Add read-only `/admin/swarm` Control Plane cluster, node, service & task viewer with copy-paste CLI runbooks (without mounting Docker socket on `server`)
- [x] `#084` Implement `ops/swarm.sh` (`init`, `up`, `down`, `push`, `join-command`, `scale`, `drain`/`activate`, `sync-secrets`), `--swarm-manager`/`--swarm-worker`/`--registry` hardening in `ops/provision.sh`, and Swarm rolling deploy in `ops/deploy.sh`
- [x] `#085` Ship first-class `docker-stack.yml`, `docker-stack.dev.yml`, `Dockerfile.caddy`, `Dockerfile.ssr`, private Tailscale `registry:2`, and `crapload doctor` Swarm pool/S3 readiness checks across `starter/` and `crapload new`
- [x] `#086` Add `tests/test_swarm_scaling.py` suite covering secrets files, distributed cron/presence, read-only Swarm Agent security, `/admin/swarm`, CLI/doctor checks, and ops/starter Swarm configs
- [x] `#087` Add enterprise security primitives: pure-stdlib Encrypt-then-MAC AEAD (`encrypt_value`/`decrypt_value`) + `EncryptedField`, RFC 6238 TOTP 2FA + recovery codes, Valkey `AccountLockout` in `LoginView`, strict allowlist `CORSMiddleware`, `BodySizeLimitMiddleware` (413), `MaintenanceMiddleware` (503), and `docs/SECURITY.md`
- [x] `#088` Add core app batteries: `@cached` Valkey + LRU cache (stampede lock + O(1) tag invalidation), `crapload.seo` (`SitemapView`, `RobotsView`), cursor pagination (`ResourceView`), styled transactional email templates, and first-party cookie-free `crapload.analytics` + `/admin/analytics`
- [x] `#089` Add Gemini-default pluggable `AIService` & `AIProviderRegistry` (`crapload.ai.service`) + enforce skinny views + service layer across `starter/` with `check_skinny_views()` AST check
- [x] `#090` Add DX & AIX superpowers: `QueryProfiler` + N+1 detector (`X-Crapload-*` headers, `assert_max_queries`, `STRICT_N1_CHECK`), interactive Dev Error Page ("Copy for AI" + `X-Crapload-AI-Trace`), `crapload worker/db/manifest/maintenance/generate --watch`, 8 MCP tools, and hardcoded-secret/stack-hardening Doctor checks
- [x] `#091` Expand `@crapload/client` UI kit to 38+ components (`Tabs`, `DataTable`, `Pagination`, `EmptyState`, `StatCard`, `Breadcrumbs`) with `@phosphor-icons/vue` and ship turnkey `starter/` pages (`HomePage`, `LoginPage`, `RegisterPage`, `AccountPage`, `DashboardPage`, `BillingPage`)
- [x] `#092` Verify live single-node Swarm `make up` + `make dev`, pass `tests/test_enterprise_dx_aix_security.py`, update `spaceCabbage/crapload` URLs, and publish public GitHub repo
- [x] `#093` Add fail-closed opt-out `TenantAwareModel` + `VERSION`, zero-dep `crapload.bugs` + `<BugReportWidget />` + `make pull-bugs`, `DropZone.vue`, full 13-page showcase parity in `crapload new` + `starter/`, Vite HMR/manifest booting in `PageView`, and Sludge/Ribis `make up [ts|lan]` Tailscale Serve workflow
- [x] `#094` Add permanent architecture & core feature invariant regression suite (`tests/test_architecture_invariants.py`) protecting 3-dep diet, layer boundaries, skinny views, port security, opt-out tenancy, and all 13 starter pages

## Phase 6 — Production Hardening, Audited Crypto/Pool, GitHub-Only Packaging & Test Rigor
- [x] `#095` Relax Python runtime dependency budget from 3 to 6 exact-pinned packages (`psycopg[binary]`, `psycopg-pool`, `uvicorn[standard]` for `uvloop` + `httptools`, `wsproto`, `cryptography`, `httpx`); update `pyproject.toml`, `uv.lock`, `AGENTS.md`, `AGENTS.md.tmpl`, `starter/AGENTS.md`, `README.md`, `crapload.testing.architecture`, `crapload doctor`, and `tests/test_architecture_invariants.py`
- [x] `#096` Replace custom cryptography with `cryptography`: upgrade `crapload.utils.crypto` (`encrypt_value`/`decrypt_value`) to audited AES-256-GCM (`enc$v2$` with `enc$v1$` read fallback), upgrade `crapload.auth.passkeys` P-256/RS256 signing & verification to constant-time OpenSSL-backed primitives, and implement real RFC 8291 (`aes128gcm` ECDH+HKDF) Web Push payload encryption in `crapload.pwa.push`
- [x] `#097` Replace custom `asyncio.Queue` pool in `crapload.db.pool.DatabasePool` with `psycopg_pool.AsyncConnectionPool` (connection checkout timeout, `max_lifetime`/`max_idle`, reconnect handling, and per-pool transaction `ContextVar` isolation while preserving existing API & `QueryProfiler` hooks)
- [x] `#098` Implement Hybrid GitHub-only `@crapload/client` packaging: force-include `packages/crapload-client` source in `pyproject.toml` wheel (`crapload/templates/client_pkg/`), vendor into `<app>/client/vendor/crapload-client` (`file:./vendor/crapload-client`) during `crapload new` (with optional `--client-release <tag>` URL pinning), and add `crapload upgrade-client` CLI subcommand
- [x] `#099` Make `crapload new` (`uvx --from git+https://github.com/spaceCabbage/crapload.git crapload new my-app`) produce 100% standalone Dockerfiles (`context: .` for `server/Dockerfile`, `Dockerfile.ssr`, `Dockerfile.caddy`) and add `.github/workflows/release.yml` to build & attach `crapload-<ver>.whl`, sdist, and pre-built `crapload-client-<ver>.tgz` to GitHub Releases on `v*` tags
- [x] `#100` Dogfood `@crapload/client` across all 13 pages in `starter/client/src/pages/` and `packages/crapload/src/crapload/templates/pages/`: replace duplicated manual `readCsrf()` + raw `fetch()` + `window.location.href` with `CraploadTransport` / `useMutation` / `useQuery` / `<Link>` / `@backend`
- [x] `#101` Lock down starter & scaffold security defaults: require `IsAuthenticated` + `ScopedRateThrottle` on `AIAssistView` (`starter/server/views.py` and `scaffold.py`), show a clear sign-in CTA in `DashboardPage.vue` when logged out, and replace `chmod 777` in `starter/Makefile` and `scaffold.py` with non-world-writable permissions (`750` / explicit container UID ownership)
- [x] `#102` Add real `@crapload/client` Bun test suite (`packages/crapload-client/tests/*.test.ts` covering `QueryClient`, `useMutation`, `OfflineQueue`, `LiveView` diff/streaming, and `CraploadTransport` CSRF/RPC) and wire `bun test` into `packages/crapload-client/package.json` and root `Makefile` `make check`
- [x] `#103` Expand Python & real-service integration tests: cover AES-256-GCM + `enc$v1$` fallback, constant-time P-256/RS256 WebAuthn, RFC 8291 Web Push encrypt/decrypt roundtrip, `psycopg_pool` timeouts/isolation, standalone `crapload new` + `bun install && bun run build` E2E verification, and real Postgres 17 + Valkey 8 CRUD/migration/rollback tests in `starter/server/test_integration.py`
- [x] `#104` Replace thread-offloaded `urllib.request` and raw HTTP/1.1 SSE socket code across 10 modules (`inertia/ssr.py`, `ai/client.py`, `billing/stripe.py`, `media/s3.py`, `auth/oauth.py`, `email/backends.py`, `webhooks/outbound.py`, `alerts/notifiers.py`, `pwa/push.py`, `swarm/`) with a shared pooled `httpx.AsyncClient` (keep-alive, native SSE streaming, UDS transport), and fix `crapload.ws.hub.ChannelHub` to use a persistent Valkey `PSUBSCRIBE`/incremental `SUBSCRIBE` listener instead of restarting the connection on every new channel

## Phase 7 — Django-Worthy Migrations & Auto Dependency Injection
- [x] `#105` Upgrade `crapload.migrate` from linear `snapshot.json` to a full Migration Graph (DAG) & `ProjectState` replay engine: per-app/slice migrations (`DEPENDENCIES = [...]`), multi-branch conflict detection (`makemigrations --merge`), `(app_label, migration_id)` tracking in `_crapload_migrations`, and Postgres advisory lock (`pg_advisory_lock`) + `lock_timeout` safety during `migrate`
- [x] `#106` Add declarative typed migration `OPERATIONS` (`CreateTable`, `DropTable`, `RenameTable`, `AddColumn`, `DropColumn`, `AlterColumn`, `RenameColumn`, `AddIndex`, `DropIndex`, `AddConstraint`, `CheckConstraint`, `UniqueConstraint`, `RunPython`, `RunSQL`, `SeparateDatabaseAndState`) with `ATOMIC = False` support for Postgres `CREATE/DROP INDEX CONCURRENTLY`, backwards compatibility with `UP_SQL`/`DOWN_SQL`, and safe interactive/non-interactive rename & `NOT NULL` default prompts
- [x] `#107` Ship full Django-parity migration CLI & safety tooling: `makemigrations [--dry-run] [--check] [--empty] [--merge]`, `migrate [app] [target] [--plan] [--fake] [--fake-initial] [--lock-timeout]`, `showmigrations [--plan] [--json]`, `sqlmigrate <id>`, `squashmigrations <app> <start> <end>`, live PostgreSQL `information_schema`/`pg_catalog` drift detection (`crapload migrate --drift` / `doctor`), and destructive/lock-hazard migration linter
- [x] `#108` Build pure-stdlib typed Auto Dependency Injection engine (`crapload.di`): compile-once signature resolver (zero per-request reflection overhead), automatic type-annotation injection (`Request`, `DatabasePool`, `RedisClient`, `Settings`, `User`, `Workspace`, `httpx.AsyncClient`, `AIService`, validated `Schema` payloads, and typed path/query params), `Depends(...)` / `Annotated[T, Depends(...)]` with sync/async `yield` teardown, nested graph resolution with startup cycle detection, and `"app"` / `"request"` / `"transient"` scopes
- [x] `#109` Add `DIContainer` (`app.di`) with recursive class `__init__` auto-wiring for `services.py` domain services, first-class test mocking overrides (`with app.di.override(Service, fake):` + `TestClient` helper), and wire auto-DI seamlessly across `APIView`, `ResourceView`, `ActionView`, `PageView`, function routes, `LiveView`, `@task` background jobs, OpenAPI 3.1 schema generation, and `@backend` TypeScript codegen
- [x] `#110` Add comprehensive test suites for Phase 7: DAG branching/merge/squash, `RunPython` + `SeparateDatabaseAndState` + `CONCURRENTLY` + advisory-lock migration tests, live Postgres drift detection tests, and `crapload.di` tests (scopes, `yield` cleanup on exception, cycle detection, `Schema` auto-validation/OpenAPI, `app.di.override`, CBV/LiveView/`@task` injection) + update `starter/` to showcase auto-DI in skinny views
