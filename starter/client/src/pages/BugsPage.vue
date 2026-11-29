<script setup lang="ts">
import { computed, ref } from 'vue'
import {
  Alert,
  Badge,
  Breadcrumbs,
  Button,
  Card,
  EmptyState,
  Select,
  useHead,
} from '@crapload/client'
import { PhBug } from '@phosphor-icons/vue'

interface BugRow {
  id: string
  title: string
  description: string
  severity: string
  status: string
  page_url: string
  app_version: string
  console_errors: unknown[]
  network_errors: unknown[]
  server_logs: string
  created_at: string | null
}

const props = defineProps<{
  bugs: BugRow[]
}>()

useHead({ title: 'Bug Reports — Crapload' })

const items = ref<BugRow[]>(props.bugs || [])
const statusFilter = ref('all')
const busyId = ref('')
const error = ref('')

const filtered = computed(() =>
  statusFilter.value === 'all'
    ? items.value
    : items.value.filter((b) => b.status === statusFilter.value),
)

const statusOptions = [
  { label: 'All statuses', value: 'all' },
  { label: 'Open', value: 'open' },
  { label: 'Triaged', value: 'triaged' },
  { label: 'Resolved', value: 'resolved' },
  { label: 'Closed', value: 'closed' },
]

function severityColor(sev: string): 'error' | 'warning' | 'info' | 'secondary' {
  if (sev === 'critical') return 'error'
  if (sev === 'high') return 'warning'
  if (sev === 'medium') return 'info'
  return 'secondary'
}

async function refresh() {
  error.value = ''
  try {
    const res = await fetch('/api/bugs')
    const data = await res.json()
    if (res.ok && Array.isArray(data.items)) {
      items.value = data.items
    }
  } catch {
    error.value = 'Unable to refresh bugs list'
  }
}

function readCsrf(): string {
  if (typeof document === 'undefined') return ''
  for (const part of document.cookie.split(';')) {
    const t = part.trim()
    if (t.startsWith('csrftoken=')) return decodeURIComponent(t.slice(10))
  }
  return ''
}

async function setStatus(id: string, status: string) {
  busyId.value = id
  error.value = ''
  try {
    const csrf = readCsrf()
    const headers: Record<string, string> = { 'Content-Type': 'application/json' }
    if (csrf) headers['X-CSRF-Token'] = csrf
    const res = await fetch(`/api/bugs/${id}`, {
      method: 'PATCH',
      credentials: 'same-origin',
      headers,
      body: JSON.stringify({ status }),
    })
    const updated = await res.json()
    if (!res.ok) {
      error.value = updated.error || 'Failed to update bug status'
      return
    }
    items.value = items.value.map((b) => (b.id === id ? updated : b))
  } catch {
    error.value = 'Network error updating bug report'
  } finally {
    busyId.value = ''
  }
}
</script>

<template>
  <main class="mx-auto max-w-5xl space-y-6 px-6 py-10 text-foreground">
    <div class="flex flex-wrap items-center justify-between gap-4">
      <div class="space-y-1">
        <Breadcrumbs :items="[{ label: 'Home', href: '/' }, { label: 'Bug Triage' }]" />
        <div class="flex items-center gap-2">
          <PhBug class="size-6 text-primary" weight="duotone" />
          <h1 class="text-2xl font-bold tracking-tight">In-App Bug Reports</h1>
        </div>
        <p class="text-sm text-muted-foreground">
          Run <code class="font-mono">make pull-bugs</code> to export Markdown + JSON + correlated
          server logs for AI debugging.
        </p>
      </div>

      <div class="flex items-center gap-3">
        <Select v-model="statusFilter" :options="statusOptions" />
        <Button variant="outline" @click="refresh">Refresh</Button>
      </div>
    </div>

    <Alert v-if="error" color="error" :title="error" />

    <div v-if="filtered.length" class="space-y-4">
      <Card v-for="bug in filtered" :key="bug.id" padding="lg" class="space-y-3">
        <div class="flex flex-wrap items-start justify-between gap-3">
          <div class="space-y-1">
            <div class="flex flex-wrap items-center gap-2">
              <h2 class="text-base font-semibold">{{ bug.title }}</h2>
              <Badge :color="severityColor(bug.severity)" size="sm">{{ bug.severity }}</Badge>
              <Badge color="secondary" size="sm">{{ bug.status }}</Badge>
              <Badge v-if="bug.app_version" color="primary" size="sm">v{{ bug.app_version }}</Badge>
            </div>
            <p class="font-mono text-xs text-muted-foreground">{{ bug.page_url || 'unknown url' }}</p>
          </div>

          <div class="flex flex-wrap gap-1.5">
            <Button
              size="sm"
              variant="outline"
              :loading="busyId === bug.id"
              @click="setStatus(bug.id, 'triaged')"
            >
              Triage
            </Button>
            <Button
              size="sm"
              variant="outline"
              :loading="busyId === bug.id"
              @click="setStatus(bug.id, 'resolved')"
            >
              Resolve
            </Button>
          </div>
        </div>

        <p v-if="bug.description" class="text-sm text-muted-foreground whitespace-pre-wrap">
          {{ bug.description }}
        </p>

        <div class="flex flex-wrap gap-2 text-xs">
          <Badge color="secondary" size="sm">Console: {{ bug.console_errors?.length || 0 }}</Badge>
          <Badge color="secondary" size="sm">Network: {{ bug.network_errors?.length || 0 }}</Badge>
        </div>

        <details v-if="bug.server_logs" class="rounded-lg border border-border bg-muted/40 p-3">
          <summary class="cursor-pointer font-mono text-xs font-medium">
            Correlated Server Logs
          </summary>
          <pre class="mt-2 overflow-x-auto font-mono text-xs text-muted-foreground">{{
            bug.server_logs
          }}</pre>
        </details>
      </Card>
    </div>

    <Card v-else padding="lg">
      <EmptyState
        title="No bug reports matching filter"
        description="Use the floating Report Bug button in the bottom-right corner on any page to submit a live bug report."
      />
    </Card>
  </main>
</template>
