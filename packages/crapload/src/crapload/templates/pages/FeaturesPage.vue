<script setup lang="ts">
import { computed, ref } from 'vue'
import {
  Alert,
  Badge,
  Breadcrumbs,
  Button,
  Card,
  DataTable,
  DropZone,
  EmptyState,
  Input,
  Modal,
  Pagination,
  StatCard,
  Switch,
  Tabs,
  Textarea,
  useHead,
  useTheme,
  type DataTableColumn,
  type TabItem,
} from '@crapload/client'
import {
  PhBug,
  PhDatabase,
  PhEnvelopeSimple,
  PhGear,
  PhKey,
  PhLightning,
  PhLockKey,
  PhRocketLaunch,
  PhShieldCheck,
  PhSparkle,
  PhUsers,
} from '@phosphor-icons/vue'

const props = defineProps<{
  appName: string
  version: string
  environment: string
  aiProvider: string
  multiTenancyEnabled: boolean
  modules: string[]
}>()

useHead({ title: `Features — ${props.appName}` })

const { resolvedTheme, setTheme } = useTheme()

const activeTab = ref('ui')
const tabItems: TabItem[] = [
  { id: 'ui', label: 'UI Kit & Icons' },
  { id: 'ai', label: 'Gemini AI Service' },
  { id: 'security', label: 'Security & Tenancy' },
  { id: 'ops', label: 'Tailscale & Swarm Ops' },
]

// Interactive table + pagination demo
const page = ref(1)
const switchEnabled = ref(true)
const demoModalOpen = ref(false)
const droppedNames = ref<string[]>([])

const featureColumns: DataTableColumn[] = [
  { key: 'capability', label: 'Capability', sortable: true },
  { key: 'layer', label: 'Layer', sortable: true },
  { key: 'status', label: 'Status', sortable: true },
]

const allFeatureRows = [
  { capability: 'Fail-Closed TenantAwareModel', layer: 'crapload.orm', status: 'Ready' },
  { capability: 'Encrypt-then-MAC EncryptedField', layer: 'crapload.utils.crypto', status: 'Ready' },
  { capability: 'RFC 6238 TOTP 2FA + Lockout', layer: 'crapload.auth', status: 'Ready' },
  { capability: 'SQL Profiler + N+1 Detector', layer: 'crapload.db.profiler', status: 'Ready' },
  { capability: 'Gemini Default + Drop-In AIService', layer: 'crapload.ai', status: 'Ready' },
  { capability: 'In-App Bug Reporter + pull-bugs', layer: 'crapload.bugs', status: 'Ready' },
  { capability: 'Tailscale Serve + Single-Node Swarm', layer: 'ops/', status: 'Ready' },
  { capability: '8-Tool Stdio MCP + App Manifest', layer: 'crapload.mcp_server', status: 'Ready' },
]

const pagedRows = computed(() => {
  const size = 4
  const start = (page.value - 1) * size
  return allFeatureRows.slice(start, start + size)
})

// Gemini AI Playground
const prompt = ref('Summarize 3 security hardening rules for deploying Crapload on a VPS.')
const provider = ref(props.aiProvider || 'gemini')
const aiReply = ref('')
const aiMeta = ref('')
const aiError = ref('')
const aiBusy = ref(false)

function readCsrf(): string {
  if (typeof document === 'undefined') return ''
  for (const part of document.cookie.split(';')) {
    const t = part.trim()
    if (t.startsWith('csrftoken=')) return decodeURIComponent(t.slice(10))
    if (t.startsWith('crapload_csrf=')) return decodeURIComponent(t.slice(14))
  }
  return ''
}

async function askAI() {
  if (!prompt.value.trim()) return
  aiBusy.value = true
  aiError.value = ''
  try {
    const csrf = readCsrf()
    const headers: Record<string, string> = { 'Content-Type': 'application/json' }
    if (csrf) headers['X-CSRF-Token'] = csrf
    const res = await fetch('/api/ai/assist', {
      method: 'POST',
      credentials: 'same-origin',
      headers,
      body: JSON.stringify({ prompt: prompt.value, provider: provider.value }),
    })
    const data = await res.json()
    if (!res.ok) {
      aiError.value = data.error || 'AI request failed'
      return
    }
    aiReply.value = data.content || ''
    aiMeta.value = `${data.provider} · ${data.model || 'default'} (${data.total_tokens || 0} tokens)`
  } catch {
    aiError.value = 'Network error reaching /api/ai/assist'
  } finally {
    aiBusy.value = false
  }
}
</script>

<template>
  <main class="mx-auto max-w-6xl space-y-8 px-6 py-10 text-foreground">
    <div class="flex flex-wrap items-center justify-between gap-4">
      <div class="space-y-1">
        <Breadcrumbs :items="[{ label: 'Home', href: '/' }, { label: 'Features Showcase' }]" />
        <div class="flex items-center gap-3">
          <h1 class="text-3xl font-bold tracking-tight">Enterprise Batteries Showcase</h1>
          <Badge color="primary">v{{ version }}</Badge>
          <Badge :color="multiTenancyEnabled ? 'success' : 'secondary'">
            {{ multiTenancyEnabled ? 'Multi-Tenant' : 'Single-Tenant' }}
          </Badge>
        </div>
      </div>

      <div class="flex flex-wrap items-center gap-2 text-sm">
        <Button
          variant="outline"
          size="sm"
          @click="setTheme(resolvedTheme === 'dark' ? 'light' : 'dark')"
        >
          Theme: {{ resolvedTheme }}
        </Button>
        <a href="/bugs" class="rounded-lg border border-border px-3 py-1.5 hover:bg-muted">
          Bug Triage (/bugs)
        </a>
        <a href="/dashboard" class="rounded-lg border border-border px-3 py-1.5 hover:bg-muted">
          Dashboard
        </a>
      </div>
    </div>

    <div class="grid gap-4 sm:grid-cols-4">
      <StatCard label="Python Runtime Deps" :value="3" hint="psycopg, uvicorn, wsproto" :icon="PhLightning" />
      <StatCard label="Enabled Modules" :value="modules.length" hint="Clean-room MIT batteries" :icon="PhDatabase" />
      <StatCard label="AI Default Provider" :value="aiProvider.toUpperCase()" hint="Drop-in protocol registry" :icon="PhSparkle" />
      <StatCard label="Target Stack" :value="environment" hint="127.0.0.1 + Tailscale + Swarm" :icon="PhRocketLaunch" />
    </div>

    <Tabs v-model="activeTab" :items="tabItems">
      <template #ui>
        <div class="grid gap-6 pt-4 lg:grid-cols-2">
          <Card padding="lg" class="space-y-4">
            <h2 class="text-lg font-semibold">Interactive UI Kit &amp; Phosphor Icons</h2>
            <p class="text-sm text-muted-foreground">
              Zero external component frameworks — pure Vue 3 + Tailwind v4 + @phosphor-icons/vue.
            </p>
            <div class="flex flex-wrap gap-3 text-primary">
              <PhShieldCheck class="size-6" weight="duotone" />
              <PhSparkle class="size-6" weight="duotone" />
              <PhBug class="size-6" weight="duotone" />
              <PhUsers class="size-6" weight="duotone" />
              <PhGear class="size-6" weight="duotone" />
              <PhLockKey class="size-6" weight="duotone" />
              <PhKey class="size-6" weight="duotone" />
              <PhEnvelopeSimple class="size-6" weight="duotone" />
            </div>
            <div class="flex flex-wrap items-center gap-4">
              <Switch v-model="switchEnabled" label="Strict N+1 Detection" />
              <Button size="sm" @click="demoModalOpen = true">Open Modal</Button>
            </div>
            <DropZone
              accept="image/*,.pdf"
              label="Test drag-and-drop or clipboard paste"
              hint="Accepted locally in browser state"
              @files="droppedNames = $event.map((f) => f.name)"
            />
            <Alert
              v-if="droppedNames.length"
              color="success"
              :title="`Selected: ${droppedNames.join(', ')}`"
            />
          </Card>

          <Card padding="lg" class="space-y-4">
            <h2 class="text-lg font-semibold">Searchable DataTable &amp; Pagination</h2>
            <DataTable :columns="featureColumns" :rows="pagedRows" searchable />
            <Pagination :page="page" :total-pages="2" @update:page="page = $event" />
          </Card>
        </div>
      </template>

      <template #ai>
        <Card padding="lg" class="mt-4 space-y-4">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 class="text-lg font-semibold">Gemini-Default Pluggable AI Service Layer</h2>
              <p class="text-sm text-muted-foreground">
                Calls <code>POST /api/ai/assist</code> -&gt; <code>server/services.py:generate_ai_assist</code>.
                Works immediately in demo mode if <code>GEMINI_API_KEY</code> is unset.
              </p>
            </div>
            <Badge color="primary">{{ provider }}</Badge>
          </div>
          <div class="grid gap-3 sm:grid-cols-4">
            <div class="sm:col-span-3">
              <Textarea v-model="prompt" :rows="3" placeholder="Ask Gemini..." />
            </div>
            <div class="space-y-2">
              <Input v-model="provider" placeholder="gemini | openai | anthropic" />
              <Button class="w-full" :loading="aiBusy" @click="askAI">
                <PhSparkle class="size-4" />
                <span>Run AI Assist</span>
              </Button>
            </div>
          </div>
          <Alert v-if="aiError" color="error" :title="aiError" />
          <div
            v-if="aiReply"
            class="rounded-xl border border-border bg-muted/40 p-4 text-sm whitespace-pre-wrap"
          >
            <div class="mb-2 font-mono text-xs text-muted-foreground">{{ aiMeta }}</div>
            {{ aiReply }}
          </div>
        </Card>
      </template>

      <template #security>
        <div class="grid gap-4 pt-4 md:grid-cols-2">
          <Card padding="lg" class="space-y-2">
            <h3 class="font-semibold">Fail-Closed Opt-Out Multi-Tenancy</h3>
            <p class="text-sm text-muted-foreground">
              Models subclassing <code>TenantAwareModel</code> require an active
              <code>tenant_context(ws)</code> and fail closed with 0 rows otherwise, or use
              <code>.all_objects</code> explicitly. Flip <code>MULTI_TENANCY_ENABLED=false</code> to
              opt out completely for single-tenant apps.
            </p>
          </Card>
          <Card padding="lg" class="space-y-2">
            <h3 class="font-semibold">Zero-Exposure Networking + AEAD + 2FA</h3>
            <p class="text-sm text-muted-foreground">
              Dev Compose binds strictly to <code>127.0.0.1</code> (Postgres/Valkey never exposed to
              LAN/WAN), encrypts fields with HKDF + HMAC-SHA256, and includes built-in RFC 6238
              TOTP 2FA and Valkey login lockout.
            </p>
          </Card>
        </div>
      </template>

      <template #ops>
        <Card padding="lg" class="mt-4 space-y-3">
          <h3 class="font-semibold">Single Command Local -&gt; Tailscale -&gt; Multi-Node Swarm</h3>
          <pre class="overflow-x-auto rounded-lg bg-muted p-4 font-mono text-xs">
make setup          # Create .env (chmod 600) + CSPRNG secrets + data/ dirs
make up ts          # Start dev stack on 127.0.0.1 + auto tailscale serve :443
make pull-bugs      # Export captured bugs + console traces + server logs for AI triage
make verify-backup  # Decrypt & verify SHA-256 + pg_restore archive integrity
make swarm-up       # Scale to single-node or multi-node encrypted Docker Swarm</pre>
        </Card>
      </template>
    </Tabs>

    <Card padding="lg">
      <EmptyState
        title="Need to report an issue on any page?"
        description="Click the floating 'Report Bug' button in the bottom-right corner — it captures console errors, failed fetches, and server logs automatically."
      >
        <a
          href="/bugs"
          class="inline-flex items-center gap-2 rounded-xl bg-primary px-4 py-2 text-sm font-medium text-primary-foreground"
        >
          Open Bug Triage (/bugs)
        </a>
      </EmptyState>
    </Card>

    <Modal :open="demoModalOpen" title="Crapload UI Modal" @update:open="demoModalOpen = $event">
      <p class="text-sm text-muted-foreground">
        Keyboard Escape, backdrop dismiss, focus isolation, and dark/light tokens work out of the box.
      </p>
      <div class="mt-4 flex justify-end">
        <Button @click="demoModalOpen = false">Got it</Button>
      </div>
    </Modal>
  </main>
</template>
