<div align="center">

# crapload

### The batteries-included async Python 3.13+ & Vue 3 fullstack framework that ages well.

**Python 3.13+ ASGI · Vue 3 + TypeScript + Tailwind v4 · Bun SSR · PostgreSQL 17 + pgvector · Valkey 8 · Caddy 2**

[![Python 3.13+](https://img.shields.io/badge/Python-3.13%2B-3776AB?style=flat-square&logo=python&logoColor=white)](pyproject.toml)
[![Vue 3](https://img.shields.io/badge/Vue-3.5-4FC08D?style=flat-square&logo=vuedotjs&logoColor=white)](packages/crapload-client/package.json)
[![License: MIT](https://img.shields.io/badge/License-MIT-6366F1?style=flat-square)](LICENSE)
[![Python Runtime Deps: 6](https://img.shields.io/badge/Python_Runtime_Deps-6-10B981?style=flat-square)](pyproject.toml)
[![Valkey 8](https://img.shields.io/badge/Valkey-8_BSD--3--Clause-0EA5E9?style=flat-square)](starter/docker-compose.yml)

[Getting Started](docs/GETTING_STARTED.md) · [Architecture](docs/ARCHITECTURE.md) · [Modules](docs/MODULES.md) · [Ops Playbook](docs/OPS_PLAYBOOK.md) · [AI Agent DX](docs/AI_AGENT_DX.md) · [Starter Template](starter/) · [Roadmap](ROADMAP.md)

</div>

---

**Crapload** gives you Django/DRF developer ergonomics, Inertia-style Bun Vue 3 SSR, Elixir-style `LiveView` actors, offline-first `@crapload/client` sync, "stay-sane" Stripe billing, multi-provider AI streaming, a LiveView `/admin` Control Plane, and hardened Tailnet ops—built on **just 6 exact-pinned Python runtime dependencies** (`psycopg[binary]`, `psycopg-pool`, `uvicorn[standard]`, `wsproto`, `cryptography`, `httpx`) and **zero JS state-management bloat**.

Everything else—`.env` config, rotating JSONL logging, `scrypt`/HMAC crypto, ULIDs, async RESP2/RESP3 Valkey networking, async ORM + schema differ, HTTP/CSRF/Idempotency middleware, class-based views, Passkeys/WebAuthn CBOR/COSE, S3 SigV4 backups, Stripe REST client, AI SSE parsing, and a native MCP server—is pure Python 3.13+ stdlib.

---

## Start a New App Directly From GitHub

Zero PyPI step required—copy and run any option below:

### Option 1: Instant One-Shot Scaffold (`uvx`, no global install)

```bash
uvx --from git+https://github.com/spaceCabbage/crapload.git crapload new my-app
cd my-app
make setup    # creates .env with CSPRNG SECRET_KEY & syncs dependencies from GitHub
make up       # starts Postgres 17, Valkey 8, ASGI server, worker, Bun SSR & Caddy in 1-node Swarm
```

Generated projects automatically wire `crapload` directly to GitHub via `[tool.uv.sources]` in `pyproject.toml`.

### Option 2: Install the `crapload` CLI Globally From GitHub

```bash
# Via uv tool install:
uv tool install git+https://github.com/spaceCabbage/crapload.git

# Or via the POSIX installer script straight from GitHub:
curl -fsSL https://raw.githubusercontent.com/spaceCabbage/crapload/main/ops/install.sh | sh

# Then create your app anywhere:
crapload new my-app && cd my-app && crapload dev
```

### Option 3: Clone the Hardened Starter Template

```bash
git clone --depth 1 https://github.com/spaceCabbage/crapload.git
cd crapload/starter
make setup && make up
```

### Option 4: Run the Official Flagship Showcase & Docs Hub Locally

```bash
git clone --depth 1 https://github.com/spaceCabbage/crapload.git
cd crapload
uv sync
uv run uvicorn --app-dir site server.app:app --reload
```

> **Private-by-Default Networking & Tailscale Dev**: Every host port (`BIND_IP`, `SERVER_PORT`, `CLIENT_PORT`, `SSR_PORT`, `POSTGRES_HOST_PORT`, `REDIS_HOST_PORT`, `CADDY_HTTP_PORT`, `CADDY_HTTPS_PORT`, `CADDY_TS_PORT`) is `.env`-overridable and binds to `127.0.0.1` by default (never `0.0.0.0` for DB or Valkey). Run `make up ts` to auto-detect your Tailscale MagicDNS host and preview privately over HTTPS via `tailscale serve`.

---

## One Model -> Full-Stack

Define one typed `SoftDeleteModel`, delegate mutations cleanly through a `services.py` domain function, expose it via a `ResourceView` + `@admin_site.register`, and consume generated `@backend` hooks in Vue 3 with live WebSocket invalidation:

```python
from crapload.admin import ModelAdmin, admin_site
from crapload.cbv import IsAuthenticated, ResourceView, Schema
from crapload.orm import Field, ForeignKey, SearchVectorField, SoftDeleteModel
from crapload.rbac import User


class Note(SoftDeleteModel):
    title: str = Field(max_length=200, python_type=str)
    body: str = Field(default="", python_type=str)
    owner: User = ForeignKey(User, on_delete="CASCADE", related_name="notes")
    search_vector: str | None = SearchVectorField()


class NoteIn(Schema):
    title: str
    body: str = ""


class NoteOut(Schema):
    id: str
    title: str
    body: str
    created_at: str | None = None


class NoteResource(ResourceView):
    model = Note
    input_schema = NoteIn
    output_schema = NoteOut
    permission_classes = (IsAuthenticated,)
    invalidate_channels = ("notes",)

    def get_queryset(self, request):
        return Note.objects.filter(owner_id=request.user.pk).order_by("-created_at")


@admin_site.register(Note)
class NoteAdmin(ModelAdmin):
    list_display = ("id", "title", "owner_id", "created_at")
    search_fields = ("title", "body")
```

Run a single scaffold command to generate the model, `services.py` layer, `ResourceView`, schemas, router, `/admin` registration, Vue 3 page, and pytest suite in one shot:

```bash
crapload scaffold note title:str body:text owner:fk --soft-delete
crapload generate   # updates client/src/generated/backend.ts (@backend)
```

---

## Stay Sane Implementing Stripe

Inspired by the Theo Browne / [Benploni "How I Stay Sane Implementing Stripe"](https://benploni.com/blog/how-i-stay-sane-implementing-stripe) architecture, `crapload.billing` eliminates split-brain checkout and webhook race conditions:

```text
  Authenticated User / Workspace
         │
         ▼  1. Eager bind before Checkout
  get_or_create_stripe_customer()  ──►  StripeCustomer(user_id / workspace_id, cus_...)
         │
         ▼  2. Checkout Session (mode=subscription|payment)
  User completes Stripe Checkout
         │
         ├──► 3a. Race-free return: GET /api/billing/success (BillingSuccessSyncView)
         │          └──► sync_stripe_data_to_db(cus_...)  ──► Postgres + Valkey snapshot
         │
         └──► 3b. Async webhooks: POST /api/webhooks/stripe (StripeWebhookView)
                    └──► Verify sig -> dedupe -> ALLOWED_STRIPE_EVENTS
                           └──► sync_stripe_data_to_db(cus_...)  ──► Postgres + Valkey snapshot
```

Gate any endpoint declaratively with `HasEntitlement("pro_export")`, `WithinQuota(...)`, `EntitlementService.adjust_credits(...)`, or `EntitlementService.sync_workspace_seats(...)`.

---

## Built-In Guardrails That Keep Large Apps Clean

Crapload enforces architectural discipline mechanically—so apps stay maintainable at 100k+ lines across both human developers and AI agents:

- **AST Dependency & Slice Boundary Linter (`crapload doctor --json`)**: Fails CI if banned heavy libraries sneak in, if core layers violate acyclic ordering, or if one vertical slice (`server/apps/<slice>/`) reaches into another slice's private `views`, `routes`, `admin`, or `models`.
- **Thin Views + `services.py` Convention**: `crapload startapp`, `crapload scaffold`, and [`starter/`](starter/) structure business logic cleanly inside `services.py`.
- **Strict Static Type Checking**: `vue-tsc --noEmit` on the client and `ty check` (`make typecheck`) on Python server code.
- **Real Postgres 17 + Valkey 8 Integration CI**: [`starter/.github/workflows/ci.yml`](starter/.github/workflows/ci.yml) pairs fast unit checks with real `pgvector/pgvector:pg17` + `valkey/valkey:8.0-alpine` service containers and rollback-isolated `ephemeral_db_transaction` fixtures.

---

## Shipped Subsystems & Batteries

| Subsystem | Location | Key Capabilities |
|---|---|---|
| **Async ORM & Migrations** | `crapload.orm`, `crapload.migrate` | `BaseModel`, `SoftDeleteModel`, `VersionedModel`, `SearchVectorField`, `VectorField` (`pgvector` HNSW `.nearest()`), immutable `QuerySet`, reversible `UP_SQL`/`DOWN_SQL` |
| **HTTP, CBVs & OpenAPI** | `crapload.http`, `crapload.cbv` | ASGI `Router`, `SecurityHeadersMiddleware` (CSP nonce), `CSRFMiddleware`, `IdempotencyMiddleware`, `ResourceView`, `ActionView`, `/metrics`, `/api/openapi.json` |
| **Real-Time Bridge & SSR** | `crapload.ws`, `wire`, `inertia`, `live` | RFC 6455 `wsproto` transport, `ChannelHub`, `PresenceTracker`, `@backend` TS codegen, Bun Vue 3 SSR `PageView`, `LiveView` asyncio actors |
| **Zero-Dep Client & UI Kit** | [`packages/crapload-client/`](packages/crapload-client/) | `useQuery`, `useMutation`, `useSubscription`, `<LiveView>`, `<Link>`, `useHead`, `useAuth`, `useFlag`, IndexedDB `OfflineQueue`, 32+ Tailwind v4 OKLCH mobile components |
| **Auth & Workspaces** | `crapload.auth`, `rbac`, `workspaces` | Valkey-cached sessions, PATs (`Bearer`), toggleable registration/magic links, WebAuthn Passkeys, PKCE OAuth2 (Google/GitHub), multi-tenant `Workspace` isolation |
| **Billing, AI & Webhooks** | `crapload.billing`, `ai`, `webhooks` | Customer-first Stripe sync, Gemini-default pluggable `AIService` (OpenAI, Anthropic, Gemini, Ollama, custom drop-ins) + `WithinAIBudget`, HMAC inbound/outbound webhooks |
| **Security, Cache & SEO** | `crapload.auth.totp`, `cache`, `seo`, `analytics` | RFC 6238 TOTP 2FA + `EncryptedField`, Valkey `AccountLockout`, strict `CORSMiddleware`, `@cached` stampede-safe cache, `/sitemap.xml`, cookie-free `AnalyticsEvent`, `docs/SECURITY.md` |
| **Jobs, Mail, Media & Ops** | `crapload.jobs`, `email`, `media`, `errors`, `alerts`, `admin` | Postgres `SKIP LOCKED` queue + cron, `/dev/mailbox` + styled email templates + Resend/SMTP, SigV4 S3/R2 storage, `QueryProfiler` + Dev Error Page ("Copy for AI"), LiveView `/admin` Control Plane |
| **VPS Provisioning & Backups** | [`ops/`](ops/) | `provision.sh` (UFW + `DOCKER-USER` + Tailscale Swarm), `swarm.sh` (init/join/scale/secrets), `deploy.sh` (`/api/health` rollback gate), `backup.sh` (encrypted S3/R2 + `verify`), `install.sh` |
| **Zero-Friction Swarm Scaling** | `crapload.swarm`, `docker-stack.yml` | Single-node Swarm everywhere (`make up`/`make dev`), in-Swarm private `registry:2` on Tailscale, `*_FILE` secrets, Valkey cron/presence sync, read-only `/admin/swarm` telemetry sidecar |

---

## CLI & `Makefile` Cheat Sheet

```bash
make setup                 # Create .env with CSPRNG SECRET_KEY + sync deps + install git hooks
make up / make up-ts       # Start single-node Swarm stack (127.0.0.1 or strictly on tailscale0)
make dev                   # Single-node Swarm with hot-reload Uvicorn + Vite HMR overlay
make swarm-join-cmd        # Print copy-paste worker VPS provision + Swarm join commands
make scale REPLICAS='server=3 worker=2'  # Scale stateless replicas across Swarm nodes
make swarm-status          # Inspect Swarm nodes, services, and tasks (or view /admin/swarm)
make sync-secrets          # Sync .env credentials into versioned Docker Swarm Secrets (*_FILE)
make makemigrations        # Generate reversible UP_SQL / DOWN_SQL migrations
make migrate / rollback    # Apply or roll back database migrations
make seed / superuser      # Run idempotent seeders or create superuser
make format / make check   # Ruff + Prettier + vue-tsc + AGENTS.md budget + doctor + pytest
make typecheck             # Static type check (ty / pyright / mypy + vue-tsc)
make deploy ENV=production # Pre-deploy snapshot, migrate, Swarm rolling update, rollback gate
make backup / restore      # Encrypted pg_dump + media snapshots to S3/R2
```

---

## AI-Agent DX & Repo MCP Setup

Crapload treats AI legibility as a first-class engineering constraint ([docs/AI_AGENT_DX.md](docs/AI_AGENT_DX.md)):

- **Dual `< 24 KB` `AGENTS.md`**: Contributor guide ([`AGENTS.md`](AGENTS.md)) and generated app guide ([`starter/AGENTS.md`](starter/AGENTS.md) / [`AGENTS.md.tmpl`](packages/crapload/src/crapload/templates/AGENTS.md.tmpl)), size-enforced in CI and `.githooks/pre-commit`.
- **Workspace Skills & Built-In MCP Server**: [`.agents/skills/`](.agents/skills/) provides progressive-disclosure runbooks; [`.agents/plugins/crapload-dev/`](.agents/plugins/crapload-dev/) and [`starter/.agents/`](starter/.agents/) wire `uv run crapload mcp` (`crapload_doctor`, `crapload_routes`, `crapload_schema`, `crapload_docs`).
- **LLM-Ready Docs Hub ([`site/`](site/))**: `/llms.txt`, `/llms-full.txt`, `/docs/<slug>.md`, and `Accept: text/markdown` content negotiation on `/` and `/docs/<slug>`.
- **Deterministic `--json` Introspection**: `crapload routes --json`, `crapload schema --json`, `crapload doctor --json`, and `crapload logs --json`.

---

## Security & Clean-Room MIT License

- **100% Clean-Room MIT**: Every line of Crapload, `@crapload/client`, `starter/`, `ops/`, and `site/` is authored from scratch under the [MIT License](LICENSE). See [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md).
- **BSD-3-Clause Valkey 8**: Default cache and pub/sub broker (100% RESP2/RESP3 Redis-compatible) avoiding SSPL/RSAL licensing traps.
- **Linux `DOCKER-USER` Hardening**: [`ops/provision.sh`](ops/provision.sh) installs persistent `DOCKER-USER` firewall chains so Docker NAT never bypasses UFW.

```bash
# Run full framework verification suite
make check
```
