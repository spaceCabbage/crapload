---
title: Architecture
slug: architecture
description: End-to-end technical architecture of crapload, a clean-room MIT async Python 3.13+ and Vue 3 fullstack framework.
order: 1
---

# Crapload Architecture

Crapload is a clean-room MIT-licensed async Python 3.13+ and Vue 3 fullstack framework. It combines Django-style models, migrations, and class-based views with Inertia-style SSR page delivery, Elixir-style server-driven `LiveView`, reactive TypeScript RPC hooks, and production operations into one coherent system.

## Design Philosophy ("Ages Well")

- **Boring, explicit primitives**: Explicit `routes.py`, explicit SQL migrations (`UP_SQL` / `DOWN_SQL`), explicit permission classes, and typed schemas. No hidden magic or implicit file-system route guessing.
- **Minimal, exact-pinned dependency surface**: Every runtime package is pinned with `==`. Nothing outside the three core Python packages and minimal Vue/Vite toolchain is allowed into the dependency tree.
- **Standard library first**: Configuration, structured logging, cryptography, ULIDs, signals, schema validation, ORM, migrations, HTTP routing, and RESP2/RESP3 Redis networking are implemented in pure Python 3.13+ stdlib.
- **Single-protocol clarity**: HTTP handles SSR HTML shell delivery, health checks, and REST/CSRF boundaries; a multiplexed RFC 6455 WebSocket channel carries reactive RPC queries, mutations, live cache invalidations, and `LiveView` updates, with automatic HTTP fallback.
- **Clean-room MIT**: All framework, client, UI kit, ops, starter, and showcase code is authored cleanly from scratch under MIT, paired with BSD-3-Clause **Valkey 8**, PostgreSQL 17, and Caddy 2.

---

## System Topology

```mermaid
flowchart LR
    Browser["Browser / Mobile PWA"] -->|"HTTPS / WSS"| Caddy["Caddy 2 Reverse Proxy"]
    Caddy -->|"/api/* /ws /admin/* /docs/*"| ASGI["Uvicorn + Crapload ASGI (Python 3.13+)"]
    Caddy -->|"/* Static Assets"| Assets["Vite Build /data/staticfiles"]
    ASGI -->|"SSR Render Pipe"| Bun["Bun Vue 3 SSR Worker"]
    ASGI -->|"psycopg AsyncPool"| PG["PostgreSQL 17"]
    ASGI -->|"Pure-Python RESP2/RESP3"| Valkey["Valkey 8 (BSD-3-Clause)"]
    PG -->|"LISTEN / NOTIFY"| ASGI
    Valkey -->|"PubSub Invalidations"| ASGI
```

---

## Runtime Dependency Budget

### Python Backend (Strictly 3 Exact-Pinned Packages)

| Package | Version | License | Isolation Boundary |
|---|---|---|---|
| `psycopg[binary]` | `3.3.9` | LGPL-3.0 | Dynamically imported solely inside `crapload.db.pool` |
| `uvicorn` | `0.55.0` | BSD-3-Clause | Imported solely when launching the ASGI server |
| `wsproto` | `1.3.2` | MIT | Imported solely inside `crapload.ws` WebSocket transport |

Everything else—`.env` parsing, rotating JSONL logging, `scrypt` password hashing, HMAC signing, ULID generation, async RESP2/RESP3 Valkey/Redis client, ORM, schema differ, HTTP/CSRF middleware, class-based views, Passkeys/WebAuthn, S3 SigV4 backups, and ASGI `TestClient`—uses Python 3.13+ stdlib exclusively.

### Frontend & SSR Toolchain

- **Included**: `vue`, `@phosphor-icons/vue`, `tailwindcss`, `@tailwindcss/vite`, `vite`, `@vitejs/plugin-vue`, `typescript`, `vue-tsc`, and Bun (`vue/server-renderer`) for SSR.
- **Excluded by rule**: No `axios`, `pinia`, `@tanstack/vue-query`, `vue-router`, or `@unhead/vue`. All reactive fetching, caching, WebSocket subscriptions, navigation, and `<head>` metadata live inside the zero-dependency `@crapload/client` package.

---

## Acyclic Package Layering

Imports in `packages/crapload/src/crapload/` follow a strict one-way dependency graph:

```mermaid
flowchart LR
    utils["utils (ulid, crypto)"] --> config["config (Settings, .env)"]
    config --> core["logging / signals / modules"]
    core --> data_wire["db (pool, dialect) & redis (RESP2/RESP3)"]
    data_wire --> orm["orm (BaseModel, QuerySet, Q)"]
    orm --> persistence["migrate & rbac"]
    persistence --> http["http (ASGI, Router, Middleware)"]
    http --> cbv["cbv (Schema, ResourceView, ActionView)"]
    http --> live_bridge["ws / wire / inertia / live"]
    cbv --> testing["testing (TestClient)"]
    live_bridge --> testing
```

---

## The 5-Phase Architecture

### Phase 1: Core Async Framework (`utils` -> `testing`)

- **Foundation**:
  - `crapload.utils.ulid`: Monotonic 26-character Crockford Base32 ULIDs (time-sortable primary keys).
  - `crapload.utils.crypto`: Stdlib `hashlib.scrypt` password hashing, CSPRNG tokens, and timestamped HMAC signatures.
  - `crapload.config`: Zero-dep `.env` and `.env.<env>` loader with typed `Settings` that fails fast in `staging` and `production` on weak `SECRET_KEY`, insecure hosts, or unsafe defaults.
  - `crapload.logging`: Context-aware `request_id_var`, colored local terminal logs, and gzip-rotated JSONL logs (`data/logs/app.jsonl`).
  - `crapload.signals` & `crapload.modules`: Typed sync/async `Signal[T]` hooks and a declarative `ModuleRegistry` toggled via `ENABLED_MODULES`.
- **Data Layer**:
  - `crapload.db`: Async `DatabasePool` over `psycopg.AsyncConnection`, nested savepoint transactions, `LISTEN/NOTIFY` listeners, and PostgreSQL DDL dialect builders.
  - `crapload.redis`: Pure-Python async RESP2/RESP3 client targeting **Valkey 8** (100% Redis-compatible) with sliding-window rate limiting and pub/sub.
  - `crapload.orm`: `BaseModel` (ULID `id`, `created_at`, `updated_at`), typed `Field` descriptors (`ForeignKey`, `ManyToMany`, `JSONField`, `SearchVectorField`), immutable `QuerySet[T]` (every chain clones; all values parameterized with `%s`), `Q` expressions, full-text search (`search()`), and cursor/page pagination.
  - `crapload.migrate`: Schema AST, state snapshot differ, and transactional reversible migrations (`UP_SQL` / `DOWN_SQL`) driven by `makemigrations`, `migrate`, and `rollback`.
- **Web & CBVs**:
  - `crapload.http`: Native ASGI `Request`, `Response` hierarchy (`JSONResponse`, `HTMLResponse`, `StreamingResponse`), `HTTPException`, explicit `Router`, security headers, host validation, `CSRFMiddleware` (exempting safe methods and `Bearer` API calls while enforcing `Sec-Fetch-Site` + signed CSRF cookies on cookie mutations), `/api/ping`, and `/api/health`.
  - `crapload.cbv`: Dataclass `Schema` validation, composable `Permission` classes (`AllowAny`, `IsAuthenticated`, `HasPermission`, `HasGroup`), `ScopedRateThrottle`, `APIView`, `ResourceView`, and `ActionView`.
  - `crapload.rbac`: Built-in `User`, `Group`, `Permission`, `UserGroup`, `GroupPermission`, and `UserPermission` models.
  - `crapload.testing`: In-process ASGI `TestClient` with no live socket overhead.

### Phase 2: Native Bridge, Bun Vue SSR & `LiveView`

- **Transport (`crapload.ws` + `crapload.wire`)**:
  - RFC 6455 WebSocket transport (`wsproto`) bound to the authenticated session, multiplexing RPC calls, subscriptions, and live state channels over a single socket with automatic HTTP fallback.
  - Typed `@backend` TypeScript client and schema codegen derived directly from server `ResourceView` and `ActionView` definitions.
- **Inertia-Style `PageView` + Bun Vue SSR (`crapload.inertia`)**:
  - `PageView` renders the initial HTML document via an internal Bun `vue/server-renderer` worker, injects server props, OpenGraph/JSON-LD `<head>` metadata, and supports View Transitions on client navigation.
- **Zero-Dependency `@crapload/client`**:
  - Exposes `useQuery`, `useMutation`, `useInfiniteQuery`, `useSubscription`, `<LiveView>`, `<Link>`, `useHead`, `useAuth`, `useFlag`, and `useTheme`.
  - Live cache invalidation bridges Postgres `LISTEN/NOTIFY` and Valkey PubSub directly to active `useSubscription` and `useQuery` keys.
- **Dual-Mode `LiveView` (`crapload.live`)**:
  - Elixir-style server-side asyncio actors supporting both lightweight HTML morph/diff patches (used extensively in `/admin`) and structured `LiveVue` prop streams.

### Phase 3: Auth Suite, Workspaces, Mobile UI Kit & PWA

- **Session & Token Auth**:
  - Valkey-cached PostgreSQL cookie sessions (`HttpOnly`, `Secure`, `SameSite=Lax|Strict`) paired with scoped Personal API Tokens (`Authorization: Bearer ...`).
  - Config-toggled flows: login, profile, active sessions/devices list, registration, email verification, password reset, and magic links.
  - Pure-Python WebAuthn/Passkeys and OAuth2 (Google, GitHub) without external auth SDKs.
- **Multi-Tenant Workspaces**:
  - Toggleable `workspaces` module with organization records, membership roles, invitations, active workspace switcher, and automatic tenant queryset scoping.
- **30+ Mobile-First Edge-to-Edge UI Kit**:
  - Single-file Tailwind v4 OKLCH `@theme` design tokens, zero-flash SSR `useTheme` (light/dark/system), and a `7x4x3` `useVariants` primitive system.
  - Edge-to-edge mobile layout primitives (`viewport-fit=cover`, `100dvh`, `env(safe-area-inset-*)`): `AppShell`, `TopAppBar`, `BottomTabBar`, `BottomSheet`, `PullToRefresh`, `SwipeActions`, `CommandPalette`, `Toast`, `Skeleton`, `InstallPrompt`, plus 20 core interactive form/display components (`Button`, `Input`, `Select`, `Modal`, `DataTable`, etc.).
  - Dev-only `/dev/showcase` interactive gallery and floating DevTools dock.
- **Native PWA & Push**:
  - Auto-generated Web App Manifest, Service Worker stale-while-revalidate caching, and pure-Python VAPID Web Push delivery.

### Phase 4: Batteries & Per-App `/admin` Control Plane

- **Postgres `SKIP LOCKED` Job Queue & Cron**: Persistent background tasks, exponential backoff retries, dead-letter tracking, and declarative cron schedules—no Celery or separate broker required.
- **Email Engine**: Console + live `/dev/mailbox` preview UI in development; Resend API and SMTP adapters in staging/production.
- **Media & File Storage**: Local `/data/mediafiles` with MIME inspection in dev, or pure-Python S3 SigV4 storage in production.
- **Feature Flags & Dynamic Runtime Settings**: Valkey-cached flags controllable without redeploys via `/admin` or CLI.
- **In-App Realtime Notification Center**: Persistent database notifications pushed over WebSockets to `<Toast>` and notification badges.
- **Security & Model Audit Log**: Immutable audit records triggered via auth and ORM signals.
- **Per-App `/admin` Control Plane**: Built with `LiveView`—`@admin.register` model CRUD (`list_display`, `search_fields`, `list_filter`, bulk actions, CSV/JSON export), Users/RBAC/Impersonation, Live Ops metrics, Jobs/Cron inspector, Feature Flags, Mailbox, and Audit viewer, locked behind `is_superuser` + RBAC + `ADMIN_ALLOWED_IPS`.

### Phase 5: Operations, CLI, `starter/`, and `site/`

- **`ops/` Hardening & Backups**: Automated Debian 13 (`trixie`) / Ubuntu 24.04 provisioning (`ops/provision.sh`), UFW + `DOCKER-USER` anti-bypass firewalling, zero-downtime `make deploy` with health gating and automatic rollback, and encrypted `pg_dump` + media backups to S3/R2 via pure-Python SigV4.
- **`crapload` CLI**: Project scaffolding (`new`, `startapp`), container lifecycle (`up`, `down`, `logs`, `status`), migrations, seeders, TypeScript codegen (`generate`), and machine-readable `--json` introspection (`routes`, `schema`, `doctor`, `logs`).
- **`starter/` Template**: Complete reference app wiring Docker Compose, PostgreSQL 17, Valkey 8, Caddy 2, Bun SSR, `Makefile`, and `AGENTS.md.tmpl`.
- **Official `site/` App**: In-repo showcase, interactive live demos, copyable `curl ... | sh` installer script, and live documentation engine serving `docs/*.md` at `/docs/<slug>`, `/docs/<slug>.md`, `/llms.txt`, `/llms-full.txt`, `Accept: text/markdown` content negotiation, OpenGraph tags, JSON-LD, and `/sitemap.xml`.
