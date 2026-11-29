---
title: Architecture
slug: architecture
category: Core
description: End-to-end technical architecture of crapload, a clean-room MIT async Python 3.13+ and Vue 3 fullstack framework.
order: 1
---

# Crapload Architecture

Crapload is a clean-room MIT-licensed async Python 3.13+ and Vue 3 fullstack framework. It combines Django-style models, migrations, and class-based views with Inertia-style SSR page delivery, Elixir-style server-driven `LiveView`, reactive TypeScript RPC hooks, Stripe billing sync, streaming AI/LLM primitives, and production VPS operations into one coherent system.

## Design Philosophy ("Ages Well")

- **Boring, explicit primitives**: Explicit `Router` wiring, explicit SQL migrations (`UP_SQL` / `DOWN_SQL`), explicit permission classes, and typed dataclass `Schema` validation. No hidden magic or implicit filesystem route guessing.
- **Minimal, exact-pinned dependency surface**: Every runtime package is pinned with `==`. Nothing outside the six core Python packages and minimal Vue/Vite toolchain is allowed into the dependency tree.
- **Standard library first**: Configuration, structured logging, `scrypt`/HMAC crypto, ULIDs, signals, schema validation, ORM, migrations, HTTP routing, RESP2/RESP3 Valkey/Redis networking, S3 SigV4, Stripe REST client, AI SSE parsing, and WebAuthn CBOR/COSE are implemented in pure Python 3.13+ stdlib.
- **Single-protocol clarity**: HTTP handles SSR HTML shell delivery, health checks, Prometheus `/metrics`, OpenAPI 3.1, and REST/CSRF boundaries; a multiplexed RFC 6455 WebSocket channel (`/ws`) carries reactive RPC queries, mutations, presence, live cache invalidations, and `LiveView` updates, with automatic HTTP fallback.
- **Clean-room MIT**: All framework, client, UI kit, ops, starter, and showcase code is authored cleanly from scratch under MIT, paired with BSD-3-Clause **Valkey 8**, PostgreSQL 17, and Caddy 2.
- **Zero hardcoded ports**: `BIND_IP`, `SERVER_PORT`, `CLIENT_PORT`, `SSR_PORT`, `POSTGRES_HOST_PORT`, `REDIS_HOST_PORT`, `CADDY_HTTP_PORT`, and `CADDY_HTTPS_PORT` are 100% `.env`-overridable.

---

## System Topology

```mermaid
flowchart LR
    Browser["Browser / Mobile PWA"] -->|"HTTPS / WSS"| Caddy["Caddy 2 Reverse Proxy"]
    Caddy -->|"/api/* /ws /admin* /docs/*"| ASGI["Uvicorn + Crapload ASGI (Python 3.13+)"]
    Caddy -->|"/* Static Assets"| Assets["Vite Build /data/staticfiles"]
    ASGI -->|"SSR Render Pipe"| Bun["Bun Vue 3 SSR Worker"]
    ASGI -->|"psycopg AsyncPool"| PG["PostgreSQL 17 + pgvector"]
    ASGI -->|"Pure-Python RESP2/RESP3"| Valkey["Valkey 8 (BSD-3-Clause)"]
    PG -->|"LISTEN / NOTIFY"| ASGI
    Valkey -->|"PubSub Invalidations"| ASGI
```

---

## Runtime Dependency Budget

### Python Backend (Strictly 6 Exact-Pinned Packages)

| Package | Version | License | Isolation Boundary |
|---|---|---|---|
| `psycopg[binary]` | `3.3.9` | LGPL-3.0 | Dynamically imported solely inside `crapload.db.pool` |
| `psycopg-pool` | `3.3.3` | LGPL-3.0 | Imported solely inside `crapload.db.pool` |
| `uvicorn[standard]` | `0.55.0` | BSD-3-Clause | Imported solely when launching the ASGI server (`uvloop` + `httptools`) |
| `wsproto` | `1.3.2` | MIT | Imported solely inside `crapload.ws` WebSocket transport |
| `cryptography` | `50.0.2` | Apache-2.0 / BSD-3-Clause | Imported solely inside `crapload.utils.crypto`, `auth.passkeys`, and `pwa.push` |
| `httpx` | `0.29.0` | BSD-3-Clause | Pooled async HTTP client (forbidden in core `utils`/`config`/`db`/`redis`/`orm`/`migrate`) |

Everything else—`.env` parsing, rotating JSONL logging, `scrypt` password hashing, HMAC signing, ULID generation, async RESP2/RESP3 Valkey/Redis client, ORM, schema differ, HTTP/CSRF/Idempotency middleware, class-based views, Passkeys/WebAuthn CBOR/COSE, S3 SigV4, Stripe Billing, AI clients, and ASGI `TestClient`—uses Python 3.13+ stdlib exclusively.

### Frontend & SSR Toolchain

- **Included (exact-pinned)**: `vue@3.5.46`, `@phosphor-icons/vue@2.2.1`, `tailwindcss@4.3.5`, `@tailwindcss/vite@4.3.5`, `vite@8.4.0`, `@vitejs/plugin-vue@6.0.11`, `typescript@6.0.3`, `vue-tsc@3.3.14`, `prettier@3.10.1`, and Bun (`vue/server-renderer`) for SSR.
- **Excluded by rule**: No `axios`, `pinia`, `@tanstack/vue-query`, `vue-router`, or `@unhead/vue`. All reactive fetching, caching, offline IndexedDB mutation queueing, WebSocket subscriptions, navigation, and `<head>` metadata live inside `@crapload/client`.

---

## Acyclic Package Layering

Imports in `packages/crapload/src/crapload/` follow a strict one-way dependency graph:

```mermaid
flowchart LR
    utils["utils (ulid, crypto)"] --> config["config (Settings, .env)"]
    config --> core["logging / signals / modules"]
    core --> data_wire["db (pool, dialect) & redis (RESP2/RESP3)"]
    data_wire --> orm["orm (BaseModel, SoftDeleteModel, VersionedModel, VectorField)"]
    orm --> persistence["migrate & rbac"]
    persistence --> http["http (ASGI, Router, Middleware, Metrics)"]
    http --> cbv["cbv (Schema, ResourceView, ActionView, OpenAPI)"]
    http --> live_bridge["ws / wire / inertia / live / i18n / pwa"]
    cbv --> batteries["auth / workspaces / billing / webhooks / ai / jobs / email / media / flags / notifications / audit / errors / alerts / admin"]
    batteries --> testing["testing (TestClient) & cli / scaffold / ops"]
```

---

## Shipped Subsystems Across All 5 Phases

### Phase 1: Core Async Framework (`utils` -> `testing`)

- **Foundation**:
  - `crapload.utils.ulid`: Monotonic 26-character Crockford Base32 ULIDs (`generate_ulid`).
  - `crapload.utils.crypto`: Stdlib `hashlib.scrypt` password hashing, CSPRNG tokens, and timestamped HMAC signing (`sign_value`, `unsign_value`).
  - `crapload.config`: Pure-stdlib `.env` and `.env.<ENVIRONMENT>` loader with typed `Settings` that fails fast in `staging` and `production` on weak `SECRET_KEY` or unsafe `DOMAIN`.
  - `crapload.logging`: Context-aware `request_id_var`, colored dev logs, and gzip-rotated JSONL logs (`data/logs/app.jsonl`, `tail_logs`).
  - `crapload.signals` & `crapload.modules`: Sync/async `Signal[T]` lifecycle hooks and `ModuleRegistry` controlled by `ENABLED_MODULES`.
- **Data Layer**:
  - `crapload.db`: Async `DatabasePool` over `psycopg.AsyncConnection`, nested savepoint transactions, `LISTEN/NOTIFY`, and PostgreSQL DDL dialect (`python_type_to_pg`, `format_vector`).
  - `crapload.redis`: Pure-Python async RESP2/RESP3 client targeting **Valkey 8** with sliding-window `rate_limit` and pub/sub.
  - `crapload.orm`: `BaseModel`, `SoftDeleteModel`, `VersionedModel`, `Field`, `ForeignKey`, `ManyToMany`, `JSONField`, `EmailField`, `SearchVectorField` (`TSVECTOR` + GIN), `VectorField` (`pgvector` + HNSW `.nearest()`), immutable `QuerySet[T]` (`%s` parameterized SQL), `Q` expressions, FTS `search()`, and pagination.
  - `crapload.migrate`: Schema AST, state snapshot differ, and transactional reversible migrations (`UP_SQL` / `DOWN_SQL`).
- **Web, CBVs, RBAC & Testing**:
  - `crapload.http`: Native ASGI `Request`, `Response` hierarchy (`JSONResponse`, `HTMLResponse`, `RedirectResponse`, `StreamingResponse`), `HTTPException`, explicit `Router`, `SecurityHeadersMiddleware` (per-request CSP nonce), `AllowedHostsMiddleware`, `CSRFMiddleware` (exempting safe methods and Bearer API calls while enforcing `Sec-Fetch-Site` + signed CSRF cookies), `IdempotencyMiddleware`, Prometheus `MetricsMiddleware` (`/metrics`), `/api/ping`, and `/api/health`.
  - `crapload.cbv`: Dataclass `Schema` validation, composable `Permission` classes (`AllowAny`, `IsAuthenticated`, `IsStaff`, `IsSuperuser`, `HasPermission`, `HasGroup`), `ScopedRateThrottle`, `APIView`, `ResourceView`, `ActionView`, `BulkExportImportMixin`, and OpenAPI 3.1 (`/api/openapi.json`, `/api/docs`).
  - `crapload.rbac`: Built-in `User`, `Group`, `Permission`, `UserGroup`, `GroupPermission`, and `UserPermission` models.
  - `crapload.testing`: In-process ASGI `TestClient` with lifespan management and cookie jar.

### Phase 2: Native Bridge, Bun Vue SSR & `LiveView`

- **Transport (`crapload.ws` + `crapload.wire`)**: RFC 6455 WebSocket transport (`wsproto`) multiplexing RPC calls, `ChannelHub` subscriptions, `PresenceTracker`, and `LiveView` frames on `/ws`, plus `/_crapload/rpc` HTTP fallback and `generate_backend_ts()` TypeScript `@backend` codegen.
- **Inertia-Style `PageView` + Bun Vue SSR (`crapload.inertia`)**: `PageView` and `HeadMeta` render SSR HTML via `BunSSRClient` (`vue/server-renderer`), inject OpenGraph/JSON-LD `<head>` metadata, and support `X-Crapload-Nav: 1` partial JSON navigation.
- **Zero-Dependency `@crapload/client`**: Ships `useQuery`, `useMutation`, `useInfiniteQuery`, `useSubscription`, `<LiveView>`, `<Link>`, `useHead`, `useAuth`, `useFlag`, `useEntitlements`, `usePresence`, `useNetwork`, `useTheme`, `useI18n`, `useHaptics`, `useShare`, `useWakeLock`, `useKeyboardInset`, and an IndexedDB `OfflineQueue` with `Idempotency-Key` replay.
- **Dual-Mode `LiveView` (`crapload.live`)**: Elixir-style server-side asyncio actors (`LiveActor`, `LiveRegistry`, `LiveSocket`) supporting HTML diffing and structured JSON patches.

### Phase 3: Auth Suite, Workspaces, i18n/RTL, UI Kit & PWA

- **Auth (`crapload.auth`)**: Valkey-cached Postgres cookie sessions, Personal API Tokens (`Bearer crp_...`), config-toggled flows (`LoginView`, `LogoutView`, `RegisterView`, `ProfileView`, `SessionsView`, `APITokenView`, `EmailVerifyView`, `PasswordResetRequestView`, `PasswordResetConfirmView`, `MagicLinkRequestView`, `MagicLinkVerifyView`), pure-Python WebAuthn/Passkeys (`PasskeyService`, `WebAuthn*View`), and PKCE OAuth2 (`GoogleOAuthProvider`, `GitHubOAuthProvider`).
- **Workspaces (`crapload.workspaces`)**: `Workspace`, `WorkspaceMember`, `WorkspaceInvite`, `WorkspaceMiddleware`, and `TenantMixin` for multi-tenant isolation.
- **i18n/RTL (`crapload.i18n`)**: `I18nCatalog`, `I18nMiddleware`, `negotiate_locale`, `is_rtl`, and `RTL_LOCALES`.
- **UI Kit & PWA (`crapload.pwa` + `@crapload/client`)**: Single-file Tailwind v4 OKLCH `@theme` tokens, `7x4x3` `useVariants`, 20 core UI components + 12+ mobile edge-to-edge primitives (`AppShell`, `TopAppBar`, `BottomTabBar`, `BottomSheet`, `PullToRefresh`, `SwipeActions`, `CommandPalette`, `Toast`, `Skeleton`, `InstallPrompt`, `PresenceAvatars`, `OfflineBanner`), `ShowcasePage` + `DevToolsDock`, `ManifestView`, `ServiceWorkerView`, and pure-Python VAPID `WebPushService`.

### Phase 4: Batteries, Billing, AI/LLM, Error Inbox & `/admin`

- **Jobs & Cron (`crapload.jobs`)**: PostgreSQL `FOR UPDATE SKIP LOCKED` `JobQueue`, `@task`, `DeadLetterJob`, and `CronScheduler`.
- **Email (`crapload.email`)**: `SmartEmailBackend`, `ConsoleEmailBackend`, `MailboxEmailBackend` (`/dev/mailbox` `MailboxDevView`), `ResendEmailBackend`, `SMTPEmailBackend`, and `AsyncEmailDispatcher`.
- **Media (`crapload.media`)**: `LocalMediaStorage`, pure-Python SigV4 `S3Storage`, magic-byte MIME validation (`validate_media_upload`), and `MediaUploadView`.
- **Flags, Notifications, Audit (`crapload.flags`, `crapload.notifications`, `crapload.audit`)**: Valkey-cached `FlagService`, realtime `NotificationService`, and signal-wired `AuditLog`.
- **Error Inbox, Alerts & Webhooks (`crapload.errors`, `crapload.alerts`, `crapload.webhooks`)**: Stack-fingerprinted `ErrorInbox` + `BrowserErrorIntakeView`, SSRF-safe `AlertDispatcher` (Slack, Discord, Telegram, signed webhooks), `InboundWebhookView` (HMAC + Postgres dedupe), and `OutboundWebhookService`.
- **Stay-Sane Stripe Billing (`crapload.billing`)**: Eager `get_or_create_stripe_customer`, single authoritative `sync_stripe_data_to_db` (Postgres + Valkey snapshot), race-free `BillingSuccessSyncView`, `ALLOWED_STRIPE_EVENTS` webhook funnel (`StripeWebhookView`), `EntitlementService`, `CreditTransaction`, `UsageEvent`, `HasEntitlement`, and `WithinQuota`.
- **AI/LLM (`crapload.ai`)**: Provider-agnostic streaming `AIClient` (OpenAI, Anthropic, Gemini, Ollama), `stream_to_live_socket`, `AIUsageRecord` ledger, and `WithinAIBudget` CBV guard.
- **Per-App `/admin` Control Plane (`crapload.admin`)**: `@admin_site.register`, `ModelAdmin`, `AdminAction`, `AdminLiveView`, `admin_router` (Model CRUD + Trash Bin, Users/RBAC/Impersonation, Live Ops/Metrics, Jobs, Flags, Mail, Audit, Error Inbox, Webhooks, Billing, AI consoles) protected by `AdminAccessGuard` and `ADMIN_ALLOWED_IPS`.

### Phase 5: Ops Hardening, CLI, `starter/`, and `site/`

- **Operations (`ops/` + `Makefile`)**: `ops/provision.sh` (Debian 13 / Ubuntu 24.04 hardening + `DOCKER-USER` anti-bypass chain), `make deploy` (pre-deploy snapshot, migration, `/api/health` gate, rollback), and encrypted S3/R2 backups.
- **CLI & Built-in Formatting (`crapload.cli`)**: Project scaffolding (`new`, `startapp`, `scaffold`), lifecycle (`up`, `down`, `logs`, `status`, `dev`), database (`makemigrations`, `migrate`, `rollback`, `superuser`, `seed`), `generate`, `format`/`check`, and `--json` introspection (`routes`, `schema`, `doctor`, `logs`).
- **`starter/` & `site/`**: Ready-to-run starter template (`starter/`) and this flagship documentation, demo, and `/llms.txt` showcase app (`site/`).
