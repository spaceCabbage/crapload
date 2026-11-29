---
title: Getting Started
slug: getting-started
category: Guide
description: Zero-to-production onboarding guide for installing crapload, scaffolding an app, defining models and views, formatting, and deploying.
order: 2
---

# Getting Started with Crapload

Go from a blank workspace to a running async Python 3.13+ and Vue 3 fullstack application in under five minutes.

## Prerequisites

- **Python 3.13+** and **`uv`** (`curl -LsSf https://astral.sh/uv/install.sh | sh`)
- **Docker** + **Docker Compose v2** (`docker compose`)
- **Bun** (optional locally; included in the container stack for Vite + Vue 3 SSR)

---

## 1. Install & Scaffold

Install the CLI globally via the installer script or `uv tool`:

```bash
curl -fsSL https://crapload.dev/install.sh | sh
# or:
uv tool install crapload
```

Create a new project (or clone `starter/`) and boot the stack:

```bash
crapload new myapp
cd myapp
make setup    # generates .env with CSPRNG SECRET_KEY, syncs Python + JS deps
make up       # starts Postgres 17, Valkey 8, ASGI server, worker, Bun SSR, and Caddy
```

All host ports are `.env`-overridable (`BIND_IP`, `SERVER_PORT`, `CLIENT_PORT`, `SSR_PORT`, `POSTGRES_HOST_PORT`, `REDIS_HOST_PORT`, `CADDY_HTTP_PORT`, `CADDY_HTTPS_PORT`) and bound to `127.0.0.1` by default (or `tailscale0` with `make up-ts`).

Verify the live health endpoint:

```bash
curl -k https://localhost/api/health
```

---

## 2. Project Layout

Every scaffolded app follows a predictable vertical layout:

```text
myapp/
├── AGENTS.md               # App-specific AI & developer guide (<24 KB)
├── Makefile                # Standard operational commands (up, up-ts, migrate, check, deploy)
├── .env.example            # Complete port-overridable configuration template
├── Caddyfile               # Single-domain reverse proxy (/api/*, /ws, /admin*, /*)
├── docker-compose.yml      # Postgres 17, Valkey 8, Server, Worker, Bun SSR, Caddy
├── docker-compose.dev.yml  # Hot-reload + Vite dev server override
├── server/
│   ├── app.py              # CraploadApp ASGI entrypoint & explicit Router
│   ├── models.py           # BaseModel / SoftDeleteModel / VersionedModel classes
│   ├── views.py            # Schema, ResourceView, ActionView, PageView, LiveView
│   ├── admin.py            # @admin_site.register ModelAdmin control plane registrations
│   └── migrations/         # Reversible SQL migrations (UP_SQL / DOWN_SQL)
├── client/
│   └── src/
│       ├── pages/          # SSR-capable Vue 3 <script setup lang="ts"> pages
│       ├── main.ts         # createCraploadApp entrypoint
│       ├── ssr.ts          # Bun Vue SSR server entrypoint
│       └── style.css       # Tailwind v4 OKLCH @theme tokens
└── data/                   # Runtime logs (logs/app.jsonl), mediafiles, staticfiles
```

---

## 3. Five-Minute Walkthrough: Build a Soft-Deletable Task Resource

### Step 1: Define a Model (`server/models.py`)

Inherit from `SoftDeleteModel` (which adds ULID `id`, `created_at`, `updated_at`, `deleted_at`, `.soft_delete()`, and `.restore()`):

```python
from crapload.orm import Field, ForeignKey, SearchVectorField, SoftDeleteModel
from crapload.rbac import User


class Task(SoftDeleteModel):
    title: str = Field(max_length=200, python_type=str)
    completed: bool = Field(default=False, index=True, python_type=bool)
    owner: User = ForeignKey(User, on_delete="CASCADE", related_name="tasks")
    search_vector: str | None = SearchVectorField()

    class Meta:
        table_name = "tasks_task"
```

Generate and apply the SQL migration:

```bash
make makemigrations
make migrate
```

### Step 2: Create Schemas, Views & Admin (`server/views.py`, `server/admin.py`)

Expose typed CRUD + WebSocket cache invalidation with `ResourceView`, SSR delivery with `PageView`, and register it in `/admin`:

```python
from typing import Any
from crapload.admin import ModelAdmin, admin_site
from crapload.cbv import AllowAny, IsAuthenticated, ResourceView, Schema
from crapload.inertia import HeadMeta, PageView
from .models import Task


class TaskIn(Schema):
    title: str
    completed: bool = False


class TaskOut(Schema):
    id: str
    title: str
    completed: bool
    created_at: str | None = None


class TaskResource(ResourceView):
    model = Task
    input_schema = TaskIn
    output_schema = TaskOut
    permission_classes = (IsAuthenticated,)
    invalidate_channels = ("tasks",)

    def get_queryset(self, request: Any) -> Any:
        return Task.objects.filter(owner_id=request.user.pk).order_by("-created_at")

    async def perform_create(self, data: dict[str, Any]) -> Task:
        return await Task.objects.create(**data, owner_id=self.request.user.pk)


class TasksPage(PageView):
    component = "TasksPage"
    permission_classes = (AllowAny,)

    async def get_head(self, request: Any, props: dict[str, Any]) -> HeadMeta:
        return HeadMeta(title="Tasks", description="Real-time task board")


@admin_site.register(Task)
class TaskAdmin(ModelAdmin):
    list_display = ("id", "title", "completed", "owner_id", "created_at")
    search_fields = ("title",)
    list_filter = ("completed",)
```

### Step 3: Wire Explicit Routes (`server/app.py`)

```python
from crapload.admin import admin_router, admin_site
from crapload.http import CraploadApp, Router, path
from .views import TaskResource, TasksPage

router = Router(
    [
        path("/tasks", TasksPage.as_view(), name="tasks:page"),
        path("/api/tasks", TaskResource.as_view(), name="tasks:list"),
        path("/api/tasks/<ulid:id>", TaskResource.as_view(), name="tasks:detail"),
    ]
)
router.include("", admin_router(site=admin_site, prefix="/admin"))

app = CraploadApp(router=router)
```

Generate typed `@backend` hooks and verify formatting & types:

```bash
uv run crapload generate
make format
make check
```

---

## 4. Built-in Formatting, Checks & Deployment

Crapload standardizes Python formatting (`ruff`) and Vue/TypeScript formatting (`prettier` + `vue-tsc`) through `Makefile` and CLI commands:

| Mode | Bind Address | Security Posture |
|---|---|---|
| `development` | `127.0.0.1` (`make up` / `make dev`) | Local dev TLS, `/dev/mailbox`, `/api/docs`, hot reload |
| `tailnet` | `tailscale0` (`make up-ts`) | Private Tailscale preview; zero public UFW ports opened |
| `staging` / `production` | Caddy `443` (`make deploy ENV=...`) | Strict `Settings.validate()`, `Secure` cookies, JSONL rotation, `ADMIN_ALLOWED_IPS` |

Deploy with pre-deploy snapshot, migration, `/api/health` readiness gate, and automatic rollback:

```bash
make deploy ENV=staging
make deploy ENV=production
```

See the [Ops Playbook](/docs/ops-playbook) for server hardening and encrypted S3/R2 backups.
