<div align="center">

# crapload

### Just add business logic.

*Yes, it is really called Crapload. Because it ships a crapload of production plumbing so you don't have to glue together 40 packages before writing a single feature.*

**Python 3.13+ ASGI · Vue 3 + TypeScript + Tailwind v4 · Bun SSR · PostgreSQL 17 + pgvector · Valkey 8 · Caddy 2**

[![Python 3.13+](https://img.shields.io/badge/Python-3.13%2B-3776AB?style=flat-square&logo=python&logoColor=white)](pyproject.toml)
[![Vue 3.5](https://img.shields.io/badge/Vue-3.5-4FC08D?style=flat-square&logo=vuedotjs&logoColor=white)](packages/crapload-client/package.json)
[![License: MIT](https://img.shields.io/badge/License-MIT-6366F1?style=flat-square)](LICENSE)
[![Runtime Deps: 6](https://img.shields.io/badge/Python_Runtime_Deps-6-10B981?style=flat-square)](pyproject.toml)
[![Valkey 8](https://img.shields.io/badge/Valkey-8_BSD--3--Clause-0EA5E9?style=flat-square)](starter/docker-compose.yml)
[![PostgreSQL 17](https://img.shields.io/badge/PostgreSQL-17_%2B_pgvector-336791?style=flat-square&logo=postgresql&logoColor=white)](starter/docker-compose.yml)

[Quickstart](#quickstart) · [Copy for AI](#copy-for-ai) · [Why Crapload](#why-crapload) · [Architecture](#architecture) · [Code Tour](#code-tour) · [Batteries](#batteries) · [Ops & Swarm](#ops--swarm) · [AI-Native DX](#ai-native-dx) · [Docs](#docs)

</div>

---

## Why Crapload?

Every project starts with *"let's keep the stack minimal."* Six weeks later you are maintaining 47 dependencies, debugging a 2 AM Stripe webhook race condition, refereeing a Pinia vs. TanStack Query debate, and discovering that Docker quietly bypassed UFW on port 5432.

We named it **crapload** because we got tired of pretending every real app doesn't eventually need auth, Passkeys, TOTP 2FA, Stripe billing, background jobs, cron, SSR, WebSockets, an `/admin` panel, backups, and firewall hardening. So Crapload ships all of it out of the box—cleanly wired together, built on **just 6 exact-pinned Python runtime dependencies** and **zero JS state-management bloat**.

| Dimension | The "Keep It Simple" DIY Stack | Crapload |
|---|---|---|
| **Backend Dependencies** | 25–60 framework and plugin packages you don't read | **6 exact-pinned Python packages** + Python 3.13+ stdlib |
| **Frontend Runtime** | `axios` + `pinia` + `vue-query` + `vue-router` + `unhead` | Pure Vue 3 + **`@crapload/client`** (queries, offline queue, WS, SSR, `<Head>`) |
| **Database & Migrations** | Hand-rolled SQL or heavy ORM + separate migration tool | Async ORM (`pgvector`, FTS, soft-delete) + **DAG migrations** + zero-downtime linter |
| **Real-Time & SSR** | Separate Node server, Socket.IO, custom hydration glue | Native RFC 6455 WS bridge, `PresenceTracker`, **Bun SSR**, `LiveView` actors |
| **Auth, Billing & Admin** | DIY duct tape across 4+ SaaS SDKs and admin templates | Cookie/PAT auth, Passkeys, OAuth2, TOTP 2FA, Workspaces, Stripe sync, `/admin` |
| **Cache & PubSub** | Redis license anxiety (`RSALv2`/`SSPLv1`) | Pure-Python RESP2/RESP3 client over **BSD-3-Clause Valkey 8** |
| **Dev-to-Scale Ops** | Localhost-only compose and a prayer in production | `127.0.0.1` + `make up ts` Tailnet previews, `DOCKER-USER` hardening, 1-node-to-N Swarm |
| **AI Agent Ergonomics** | Tribal knowledge and spaghetti imports | `< 24 KB` `AGENTS.md`, AST slice linter (`doctor --json`), **8 native MCP tools**, `/llms.txt` |

---

## Quickstart

Zero PyPI ceremony. Zero *"first, configure 14 YAML files."* Scaffold a full app straight from GitHub:

```bash
uvx --from git+https://github.com/spaceCabbage/crapload.git crapload new my-app
cd my-app
make setup    # generates .env (chmod 600, CSPRNG keys) & syncs dependencies from GitHub
make up       # boots Postgres 17, Valkey 8, ASGI server, worker, Bun SSR & Caddy
```

Generated projects automatically wire `crapload` to GitHub via `[tool.uv.sources]` in `pyproject.toml`.

> [!TIP]
> **Private-by-Default Networking & Tailscale Previews**: All host ports (`BIND_IP`, `SERVER_PORT`, `CLIENT_PORT`, `SSR_PORT`, `POSTGRES_HOST_PORT`, `REDIS_HOST_PORT`, `CADDY_HTTP_PORT`, `CADDY_HTTPS_PORT`, `CADDY_TS_PORT`) are `.env`-overridable and bind to `127.0.0.1` by default—never `0.0.0.0` for Postgres or Valkey, because exposing port 5432 to the open internet is a rite of passage nobody actually needs. Run `make up ts` to auto-detect your Tailscale MagicDNS host and preview privately over HTTPS via `tailscale serve`, or `make swarm-up` to run as a single-node Docker Swarm stack.

<details>
<summary><strong>More installation options (global CLI, starter template, local docs hub)</strong></summary>

#### Install the `crapload` CLI Globally

```bash
# Via uv tool install:
uv tool install git+https://github.com/spaceCabbage/crapload.git

# Or via the POSIX installer script straight from GitHub:
curl -fsSL https://raw.githubusercontent.com/spaceCabbage/crapload/main/ops/install.sh | sh

# Create and run an app anywhere:
crapload new my-app && cd my-app && crapload dev
```

#### Clone the Hardened Starter Template

```bash
git clone --depth 1 https://github.com/spaceCabbage/crapload.git
cd crapload/starter
make setup && make up
```

#### Run the Official Flagship Showcase & Docs Hub Locally

```bash
git clone --depth 1 https://github.com/spaceCabbage/crapload.git
cd crapload
uv sync
uv run uvicorn --app-dir site server.app:app --reload
```

</details>

---

## Copy for AI

Hand this directly to your coding agent (Antigravity, Claude Code, Cursor, or Codex) to scaffold, boot, and verify a new Crapload app from scratch:

```text
Set up and run a new Crapload fullstack project from GitHub:

1. Scaffold & Bootstrap
   uvx --refresh --from git+https://github.com/spaceCabbage/crapload.git crapload new my-app
   cd my-app
   make setup        # creates .env (chmod 600, CSPRNG keys), data/ dirs, .venv, and client deps
   make check        # verifies formatting, crapload doctor --json, and pytest

2. Start, Migrate & Inspect
   make up           # boots Postgres 17, Valkey 8, ASGI server, worker, Bun SSR & Caddy on 127.0.0.1
   # Or for private Tailscale HTTPS preview: make up ts
   make migrate
   make superuser
   make status       # container status + /api/health probe
   make urls         # local / Tailscale / /admin / /api/docs URLs

3. Daily Makefile Ergonomics (flags: s=server c=client r=valkey d=caddy w=worker p=postgres b=ssr)
   make help         # full command list
   make logs sw      # follow server + worker logs ('make logs h' for flag help)
   make restart sc   # restart server + client
   make restart-all  # full down + up restart
   make build c clean
   make shell        # interactive Crapload shell
   make pull-bugs    # export browser/server traces to data/bugs_export/
   make down         # stop Compose stack & tear down Tailscale serve

4. Development Rules & Agent Introspection
   - Read AGENTS.md in the generated project root before writing code.
   - Generate new vertical slices with:
       uv run crapload scaffold <resource> field:type ... --soft-delete
       uv run crapload generate
   - Keep HTTP views/ResourceViews thin and put business logic in services.py.
   - Never cross-import private views/models/routes/admin across server/apps/<slice>/.
   - Never expose Postgres (5432) or Valkey (6379) on 0.0.0.0.
   - Use built-in `uv run crapload mcp` or JSON introspection (`uv run crapload doctor --json`,
     `uv run crapload routes --json`, `uv run crapload schema --json`, `uv run crapload logs --json`).
   - Verify UI and console/network cleanliness (via Playwright if available) and run `make check` before finishing.
```

---

## Architecture

```mermaid
flowchart LR
    Client["Browser / PWA (@crapload/client)"] -->|HTTPS / WSS| Caddy["Caddy 2 (TLS · HTTP/2 & 3 · Static)"]
    Caddy -->|ASGI / WS| ASGI["Crapload ASGI (Router · Auto-DI · CBVs · LiveView)"]
    ASGI -->|IPC / HTTP| SSR["Bun Vue 3 SSR"]
    ASGI -->|SQL / LISTEN-NOTIFY| PG[("PostgreSQL 17 + pgvector")]
    ASGI -->|RESP2 / RESP3| Valkey[("Valkey 8 (Cache · PubSub · Locks)")]
    Worker["Background Worker (SKIP LOCKED · Cron)"] -->|Poll & Lock| PG
    Worker -->|Distributed Cron & Events| Valkey
```

### The 6-Dependency Budget

Despite the name, we are weirdly stingy about dependencies. CI fails the build via AST inspection (`crapload doctor --json`) if anyone sneaks in a 7th Python runtime package or imports one outside its designated boundary:

| Package | Version | License | Enforced Boundary |
|---|---|---|---|
| `psycopg[binary]` | `3.3.9` | LGPL-3.0-only | Dynamically imported solely inside `crapload.db.pool` |
| `psycopg-pool` | `3.3.3` | LGPL-3.0-only | Dynamically imported solely inside `crapload.db.pool` |
| `uvicorn[standard]` | `0.55.0` | BSD-3-Clause | Imported solely when launching the ASGI server |
| `wsproto` | `1.3.2` | MIT | Imported solely inside `crapload.ws` |
| `cryptography` | `50.0.2` | Apache-2.0 OR BSD-3-Clause | Imported solely inside `crapload.utils.crypto`, `crapload.auth.passkeys`, and `crapload.pwa.push` |
| `httpx` | `0.29.0` | BSD-3-Clause | HTTP/integration/battery layers only (forbidden in `utils`, `config`, `db`, `redis`, `orm`, `migrate`) |

**Everything else is pure Python 3.13+ stdlib**: `.env` config, rotating JSONL logging, `scrypt`/HMAC signing, monotonic ULIDs, async RESP2/RESP3 Valkey networking, async ORM + DAG migration engine, Typed Auto-DI, ASGI router/CSRF/Idempotency middleware, class-based views, S3 SigV4 signing, and the native stdio MCP server.

---

## Code Tour

### 1. One Model -> Full-Stack (Without the Boilerplate Marathon)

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

### 2. Inject Typed Dependencies (Without Turning Your Codebase Into Java)

```python
from typing import Annotated
from crapload.di import Depends, Provide
from crapload.http import Request
from .services import NoteService


async def publish_note(
    request: Request,
    note_id: str,
    service: Annotated[NoteService, Provide()],
    actor_id: Annotated[str, Depends(lambda req: req.user.pk, scope="request")],
) -> dict:
    return await service.publish(note_id=note_id, actor_id=actor_id)
```

### 3. Consume in Vue 3 (Without Installing Three State Managers)

```vue
<script setup lang="ts">
import { useMutation, useQuery, useSubscription, useTransport } from '@crapload/client'

interface Note { id: string; title: string; body: string }

const transport = useTransport()
const { data: notes, isPending, refetch } = useQuery<Note[]>(
  ['notes'],
  () => transport.get<Note[]>('/api/notes'),
  { tags: ['notes'] },
)

const { mutateAsync: createNote } = useMutation<Note, { title: string; body: string }>(
  (payload) => transport.post<Note>('/api/notes', payload),
  { invalidates: ['notes'] },
)

// Live WebSocket invalidation pushed from NoteResource.invalidate_channels
useSubscription('notes', () => { void refetch() })
</script>
```

### 4. Or Just Let the CLI Write the Boring Parts

Generate the model, `services.py` domain layer, `ResourceView`, schemas, router, `/admin` registration, Vue 3 page, and pytest suite in one shot:

```bash
crapload scaffold note title:str body:text owner:fk --soft-delete
crapload generate   # generates typed client hooks in client/src/generated/backend.ts (@backend)
```

---

## Stay Sane Implementing Stripe

Because nothing ruins a Friday afternoon faster than a customer paying you money and your webhook arriving three seconds after the redirect. Inspired by the Theo Browne / [Benploni "How I Stay Sane Implementing Stripe"](https://benploni.com/blog/how-i-stay-sane-implementing-stripe) pattern, `crapload.billing` keeps checkout and webhooks cleanly in sync:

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

## Batteries

Yes, there really is a crapload in here. Everything below ships integrated, tested, and toggleable via `ENABLED_MODULES` and `.env`—turn off what you don't need and pretend you wrote the rest yourself:

| Subsystem | Module / Directory | Highlights |
|---|---|---|
| **Async ORM & DAG Migrations** | `crapload.orm`, `crapload.migrate` | `BaseModel`, `SoftDeleteModel`, `VersionedModel`, `SearchVectorField`, `VectorField` (`pgvector` HNSW `.nearest()`), immutable `QuerySet`, DAG migration graph, `RunSQL`/`RunPython`/`AddIndexConcurrently`, `squashed_migrations`, zero-downtime checks |
| **HTTP, CBVs & OpenAPI** | `crapload.http`, `crapload.cbv` | ASGI `Router`, `SecurityHeadersMiddleware` (CSP nonce), `CSRFMiddleware`, `IdempotencyMiddleware`, `ResourceView`, `ActionView`, Prometheus `/metrics`, `/api/openapi.json` |
| **Typed Auto-DI** | `crapload.di` | `Depends()`, `Provide()`, `Annotated` injection with `app`/`request`/`transient` scopes, async generator teardown, and `app.dependency_overrides` |
| **Real-Time Bridge & SSR** | `crapload.ws`, `wire`, `inertia`, `live` | RFC 6455 `wsproto` transport, `ChannelHub`, `PresenceTracker`, `@backend` TS codegen, Bun Vue 3 SSR `PageView`, `LiveView` asyncio actors |
| **Zero-Dep Client & UI Kit** | [`packages/crapload-client/`](packages/crapload-client/) | `useQuery`, `useMutation`, `useInfiniteQuery`, `useSubscription`, `<LiveView>`, `<Link>`, `useHead`, `useAuth`, `useFlag`, IndexedDB `OfflineQueue`, 32+ Tailwind v4 OKLCH mobile components |
| **Auth & Workspaces** | `crapload.auth`, `rbac`, `workspaces` | Valkey-cached sessions, PATs (`Bearer`), toggleable registration & magic links, WebAuthn Passkeys, PKCE OAuth2 (Google/GitHub), multi-tenant `Workspace` isolation |
| **Billing, AI & Webhooks** | `crapload.billing`, `ai`, `webhooks` | Customer-first Stripe sync, Gemini-default pluggable `AIService` (OpenAI, Anthropic, Gemini, Ollama, custom drop-ins) + `WithinAIBudget`, HMAC inbound/outbound webhooks |
| **Security, Cache & SEO** | `crapload.auth.totp`, `cache`, `seo`, `analytics` | RFC 6238 TOTP 2FA + `EncryptedField`, Valkey `AccountLockout`, strict `CORSMiddleware`, `@cached` stampede-safe cache, `/sitemap.xml`, cookie-free `AnalyticsEvent`, [docs/SECURITY.md](docs/SECURITY.md) |
| **Jobs, Mail, Media & Ops** | `crapload.jobs`, `email`, `media`, `errors`, `alerts`, `bugs`, `admin` | Postgres `SKIP LOCKED` queue + cron, `/dev/mailbox` + styled email templates + Resend/SMTP, SigV4 S3/R2 storage, `QueryProfiler` + Dev Error Page ("Copy for AI"), `BugReportWidget` + `make pull-bugs`, LiveView `/admin` Control Plane |
| **VPS Provisioning & Backups** | [`ops/`](ops/) | `provision.sh` (UFW + `DOCKER-USER` + Tailscale Swarm), `swarm.sh` (init/join/scale/secrets), `deploy.sh` (`/api/health` rollback gate), `backup.sh` (encrypted S3/R2 + `verify`), `install.sh` |
| **Zero-Friction Swarm Scaling** | `crapload.swarm`, `docker-stack.yml` | Single-node Swarm everywhere (`make swarm-up`/`make swarm-dev`), in-Swarm private `registry:2` on Tailscale, `*_FILE` secrets, Valkey cron/presence sync, read-only `/admin/swarm` telemetry sidecar |

---

## Built-In Guardrails

Guardrails so future-you doesn't curse present-you at 100k+ lines:

- **AST Dependency & Slice Boundary Linter (`crapload doctor --json`)**: Fails CI if banned libraries are imported, if core layers violate acyclic ordering, or if one vertical slice (`server/apps/<slice>/`) reaches into another slice's private `views`, `routes`, `admin`, or `models`.
- **Thin Views + `services.py` Boundary**: `crapload startapp`, `crapload scaffold`, and [`starter/`](starter/) keep HTTP handlers thin and isolate business logic inside `services.py`.
- **Strict Static Type Checking**: `vue-tsc --noEmit` on the client and `ty check` (`make typecheck`) on Python server code.
- **Real Postgres 17 + Valkey 8 CI**: [`starter/.github/workflows/ci.yml`](starter/.github/workflows/ci.yml) pairs fast unit checks with real `pgvector/pgvector:pg17` and `valkey/valkey:8.0-alpine` service containers plus rollback-isolated `ephemeral_db_transaction` fixtures.

---

## Ops & Swarm

From loopback to multi-node Swarm—no Kubernetes PhD required:

```bash
make setup                 # Generate .env (chmod 600, CSPRNG keys) and data directories
make up / make up ts       # Boot Compose stack (127.0.0.1 loopback, or Tailscale HTTPS via tailscale serve)
make logs s w              # Tail service logs (s=server c=client r=valkey d=caddy w=worker p=postgres b=ssr)
make status / make urls    # Show container health, /api/health probe, and active URLs
make makemigrations        # Generate reversible UP_SQL / DOWN_SQL migrations
make migrate / rollback    # Apply or roll back database migrations
make pull-bugs             # Export in-app bug reports, browser traces & logs to data/bugs_export/
make check                 # Ruff + Prettier + vue-tsc + AGENTS.md budget + crapload doctor
```

<details>
<summary><strong>Full Swarm, Deployment, Database & Backup Command Reference</strong></summary>

| Command | Purpose |
|---|---|
| `make swarm-up` / `make swarm-up-ts` | Initialize single-node Swarm, push images to local registry, and deploy `docker-stack.yml` |
| `make swarm-dev` | Deploy hot-reload Swarm stack (`docker-stack.dev.yml`) |
| `make swarm-join-cmd` | Print copy-paste worker VPS provisioning + `docker swarm join` commands |
| `make scale REPLICAS='server=3 worker=2'` | Scale stateless service replicas across Swarm nodes |
| `make swarm-status` / `make sync-secrets` | Inspect Swarm nodes/tasks (or `/admin/swarm`) and sync `.env` secrets to `*_FILE` |
| `make seed` / `make superuser` | Run idempotent seeders or create an admin user interactively |
| `make format` / `make typecheck` | Run Ruff + Prettier formatters and `vue-tsc` type checking |
| `make setup-prod` | Switch `.env` to `ENVIRONMENT=production` and `DEBUG=false` |
| `make deploy` | Run pre-deploy DB snapshot, migrations, rolling Swarm update, and `/api/health` rollback gate |
| `make backup` / `make verify-backup` / `make restore F=<path>` | Create, verify, or restore encrypted `pg_dump` + media snapshots to S3/R2 |

</details>

---

## AI-Native DX

Built for humans—and the overly confident AI agents helping them ([docs/AI_AGENT_DX.md](docs/AI_AGENT_DX.md)):

- **Dual `< 24 KB` `AGENTS.md`**: Framework contributor guide ([`AGENTS.md`](AGENTS.md)) and generated app guide ([`starter/AGENTS.md`](starter/AGENTS.md) / [`AGENTS.md.tmpl`](packages/crapload/src/crapload/templates/AGENTS.md.tmpl)), size-enforced in `.githooks/pre-commit` and CI.
- **Built-In Stdio MCP Server (`crapload mcp`)**: Bundled configs in [`.agents/plugins/crapload-dev/`](.agents/plugins/crapload-dev/) and [`starter/.agents/`](starter/.agents/) expose 8 live tools (`crapload_doctor`, `crapload_manifest`, `crapload_routes`, `crapload_schema`, `crapload_docs`, `crapload_logs`, `crapload_migration_preview`, `crapload_swarm_status`) alongside headless Playwright MCP.
- **Workspace Skills**: [`.agents/skills/`](.agents/skills/) provides progressive-disclosure runbooks for feature slices, Stripe billing, LiveView/SSR, ops security, and framework development.
- **LLM-Ready Docs Hub ([`site/`](site/))**: Serves `/llms.txt`, `/llms-full.txt`, `/docs/<slug>.md`, and `Accept: text/markdown` content negotiation on `/` and `/docs/<slug>`.
- **Deterministic `--json` Introspection**: `crapload routes --json`, `crapload schema --json`, `crapload doctor --json`, and `crapload logs --json`.

---

## Docs

| Guide | Covers |
|---|---|
| [Getting Started](docs/GETTING_STARTED.md) | Zero-to-app onboarding, models, CBVs, Vue pages, and deployment |
| [Architecture](docs/ARCHITECTURE.md) | Core layers, dependency direction, SSR, LiveView, and `site/` |
| [Modules](docs/MODULES.md) | Toggleable batteries via `ENABLED_MODULES` and `.env` |
| [Security](docs/SECURITY.md) | CSRF, CSP nonces, Passkeys, TOTP 2FA, `EncryptedField`, lockout, and firewall rules |
| [Ops Playbook](docs/OPS_PLAYBOOK.md) | Debian/Ubuntu hardening, `DOCKER-USER`, Tailscale, Swarm, and S3/R2 backups |
| [AI Agent DX](docs/AI_AGENT_DX.md) | Dual `AGENTS.md`, `crapload mcp`, skills, `/llms.txt`, and `--json` CLI contracts |
| [Roadmap](ROADMAP.md) | Full 7-phase milestone tracker (`#001`–`#110`) |
| [Third-Party Licenses](THIRD_PARTY_LICENSES.md) | Clean-room MIT policy and pinned dependency license inventory |

---

## License & Contributing

- **100% Clean-Room MIT**: Every line of Crapload, `@crapload/client`, `starter/`, `ops/`, and `site/` is authored from scratch under the [MIT License](LICENSE).
- **BSD-3-Clause Valkey 8**: Default cache and pub/sub broker (100% RESP2/RESP3 Redis-compatible) avoiding SSPL/RSAL licensing traps.
- **Linux `DOCKER-USER` Hardening**: [`ops/provision.sh`](ops/provision.sh) installs persistent `DOCKER-USER` firewall chains so Docker NAT never bypasses UFW.
- **Branching & Releases**: Open pull requests against `dev`. Merges into `main` run the full CI suite (including live Postgres 17 + Valkey 8 integration tests) and automatically bump SemVer, tag, build artifacts, and publish a GitHub Release.

```bash
# Contributor setup & full framework verification suite
make setup && make check
```
