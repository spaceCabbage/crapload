---
title: Getting Started
slug: getting-started
description: Zero-to-production onboarding guide for installing crapload, scaffolding an app, defining models and views, and deploying.
order: 2
---

# Getting Started with Crapload

Go from a blank workspace to a running async Python 3.13+ and Vue 3 fullstack application in under five minutes.

## Prerequisites

- **Python 3.13+** and **`uv`** (`curl -LsSf https://astral.sh/uv/install.sh | sh`)
- **Docker** + **Docker Compose v2** (`docker compose`)
- **Bun** (optional locally; included in the container stack for Vue 3 SSR)

---

## 1. Install & Scaffold

Install the CLI globally via the installer script or `uv tool`:

```bash
curl -fsSL https://crapload.dev/install.sh | sh
# or:
uv tool install crapload
```

Create a new project and boot the stack:

```bash
crapload new myapp
cd myapp
make setup    # generates .env with CSPRNG SECRET_KEY, installs git hooks, syncs deps
make up       # starts Postgres 17, Valkey 8, ASGI server, Bun SSR, and Caddy on 127.0.0.1
```

Open `https://localhost` (accepting Caddy's local dev TLS certificate) or verify the health endpoint:

```bash
curl -k https://localhost/api/health
```

---

## 2. Project Layout

Every scaffolded app follows a predictable structure:

```text
myapp/
├── AGENTS.md               # App-specific AI & developer guide (<24 KB)
├── Makefile                # Standard operational commands (up, migrate, test, deploy)
├── .env                    # Local environment config (gitignored; derived from .env.example)
├── Caddyfile               # Single-domain reverse proxy (/api/*, /ws, /admin/*, /*)
├── docker-compose.yml      # Postgres 17, Valkey 8, Server, Client/SSR, Caddy
├── server/
│   ├── settings.py         # Typed Settings extending crapload.config.Settings
│   ├── routes.py           # Explicit URL & WebSocket route registration
│   ├── apps/
│   │   └── core/
│   │       ├── models.py   # BaseModel subclasses
│   │       ├── schemas.py  # Dataclass validation & serialization schemas
│   │       ├── views.py    # ResourceView, ActionView, PageView, LiveView
│   │       └── migrations/ # Reversible SQL migrations (UP_SQL / DOWN_SQL)
│   └── tests/              # In-process ASGI TestClient tests
├── client/
│   └── src/
│       ├── pages/          # SSR-capable Vue 3 <script setup lang="ts"> pages
│       ├── components/ui/  # 30+ Tailwind v4 OKLCH mobile-first UI components
│       ├── live/           # LiveVue components paired with server LiveViews
│       └── styles/theme.css# Single-file @theme OKLCH design tokens
├── ops/
│   ├── provision.sh        # Debian 13 / Ubuntu 24.04 server hardening
│   └── backup.sh           # Encrypted pg_dump + media S3/R2 upload
└── data/                   # Runtime logs (logs/app.jsonl), mediafiles, staticfiles
```

---

## 3. Five-Minute Walkthrough: Build a Task Tracker

### Step 1: Define a Model (`server/apps/tasks/models.py`)

Create an app slice with `uv run crapload startapp tasks`, then define your model inheriting from `BaseModel` (which automatically adds a monotonic ULID `id`, `created_at`, and `updated_at`):

```python
from crapload.orm import BaseModel, BooleanField, CharField, ForeignKey, SearchVectorField
from crapload.rbac.models import User


class Task(BaseModel):
    title = CharField(max_length=200)
    completed = BooleanField(default=False)
    owner = ForeignKey(User, on_delete="CASCADE")
    search_vector = SearchVectorField(source_fields=["title"])

    class Meta:
        table_name = "tasks_task"
        indexes = [("owner_id", "completed")]
```

Generate and apply the SQL migration:

```bash
make migrations
make migrate
```

### Step 2: Create Schemas & Views (`server/apps/tasks/views.py`)

Define input/output `Schema` dataclasses and expose them with a `ResourceView` (RPC + REST), a `PageView` (Bun Vue SSR), and an optional `LiveView` (real-time server state):

```python
from crapload.cbv import IsAuthenticated, PageView, ResourceView, Schema
from crapload.live import LiveView
from .models import Task


class TaskIn(Schema):
    title: str
    completed: bool = False


class TaskOut(Schema):
    id: str
    title: str
    completed: bool
    created_at: str


class TaskResource(ResourceView[Task, TaskIn, TaskOut]):
    model = Task
    in_schema = TaskIn
    out_schema = TaskOut
    permission_classes = [IsAuthenticated]

    async def get_queryset(self, request):
        return Task.objects.filter(owner_id=request.user.id).order_by("-created_at")

    async def perform_create(self, request, data: TaskIn) -> Task:
        return await Task.objects.create(
            title=data.title,
            completed=data.completed,
            owner_id=request.user.id,
        )


class TasksPage(PageView):
    component = "TasksPage"
    permission_classes = [IsAuthenticated]

    async def get_props(self, request):
        tasks = await Task.objects.filter(owner_id=request.user.id).order_by("-created_at").all()
        return {
            "seo": {"title": "My Tasks", "description": "Real-time task board"},
            "initialTasks": [TaskOut.from_model(t).to_dict() for t in tasks],
        }


class TaskCounterLive(LiveView):
    template = """
    <div class="flex items-center gap-3">
      <span>Open tasks: {{ open_count }}</span>
      <button lv-click="refresh" class="underline">Refresh</button>
    </div>
    """

    async def mount(self, socket, params):
        socket.assign(open_count=await Task.objects.filter(completed=False).count())

    async def handle_event(self, socket, event: str, payload: dict):
        if event == "refresh":
            socket.assign(open_count=await Task.objects.filter(completed=False).count())
```

### Step 3: Register Routes (`server/routes.py`)

Routes are always explicit:

```python
from crapload.http import Router
from apps.tasks.views import TaskCounterLive, TaskResource, TasksPage

router = Router()
router.page("/tasks", TasksPage, name="tasks.index")
router.resource("/api/tasks", TaskResource, name="tasks")
router.live("/live/tasks-counter", TaskCounterLive, name="tasks.counter")
```

Generate typed `@backend` hooks for the frontend (automatic during `make up` in development):

```bash
make generate
```

### Step 4: Build the Vue 3 Page (`client/src/pages/TasksPage.vue`)

Use `@crapload/client` composables (`useQuery`, `useMutation`, `useHead`, `<LiveView>`) and the built-in mobile-first UI kit:

```vue
<script setup lang="ts">
import { ref } from 'vue'
import { backend } from '@backend'
import { LiveView, useHead, useMutation, useQuery } from '@crapload/client'
import { AppShell, Button, Input, TopAppBar } from '@/components/ui'

const props = defineProps<{
  initialTasks: Array<{ id: string; title: string; completed: boolean }>
}>()

useHead({ title: 'My Tasks' })

const title = ref('')
const { data: tasks, refetch } = useQuery(backend.tasks.list, {
  initialData: props.initialTasks,
  subscribe: true,
})

const createTask = useMutation(backend.tasks.create, {
  onSuccess: () => {
    title.value = ''
    refetch()
  },
})

function submit() {
  if (!title.value.trim()) return
  createTask.mutate({ title: title.value.trim(), completed: false })
}
</script>

<template>
  <AppShell>
    <template #header>
      <TopAppBar title="Tasks" />
    </template>

    <main class="mx-auto max-w-2xl space-y-4 p-4">
      <LiveView url="/live/tasks-counter" />

      <form class="flex gap-2" @submit.prevent="submit">
        <Input v-model="title" placeholder="Add a task..." class="flex-1" />
        <Button type="submit" :loading="createTask.isPending.value">Add</Button>
      </form>

      <ul class="divide-y divide-border rounded-xl border border-border bg-surface">
        <li v-for="task in tasks" :key="task.id" class="flex items-center justify-between px-4 py-3">
          <span :class="{ 'line-through opacity-60': task.completed }">{{ task.title }}</span>
        </li>
      </ul>
    </main>
  </AppShell>
</template>
```

---

## 4. Environments, Tailnet Previews & Deployments

Crapload reads `.env` and environment-specific overrides via `ENVIRONMENT`:

| Mode | Bind Address | Security Posture |
|---|---|---|
| `development` | `127.0.0.1` (`make up`) | Relaxed `SECRET_KEY` warning, `/dev/*` routes enabled, hot reload |
| `tailnet` | `tailscale0` (`make up ts`) | Private Tailscale HTTPS preview; zero public UFW ports opened |
| `staging` / `production` | Caddy `443` (`make deploy ENV=...`) | Strict `Settings.validate()`, `Secure` cookies, JSONL log rotation, `/dev/*` disabled |

Deploy to a provisioned server with pre-deploy snapshot, migration, `/api/health` readiness gate, and automatic rollback:

```bash
make deploy ENV=staging
make deploy ENV=production
```

For full production hardening and backup instructions, see the [Ops Playbook](/docs/ops-playbook).
