<script setup lang="ts">
import { ref } from 'vue'
import {
  Alert,
  Breadcrumbs,
  Button,
  Card,
  DataTable,
  EmptyState,
  Link,
  StatCard,
  Textarea,
  useHead,
  useMutation,
  useTransport,
  type DataTableColumn,
} from '@crapload/client'
import { PhChartBar, PhFolderOpen, PhNotePencil, PhSparkle } from '@phosphor-icons/vue'

const props = defineProps<{
  appName: string
  aiProvider: string
  isAuthenticated?: boolean
  projects: Array<{ id: string; name: string; slug: string; status: string }>
  notes: Array<{ id: string; title: string; pinned: boolean }>
  analytics: { total_events: number; unique_visitors: number }
}>()

useHead({ title: `Dashboard — ${props.appName}` })

const columns: DataTableColumn[] = [
  { key: 'name', label: 'Project', sortable: true },
  { key: 'slug', label: 'Slug', sortable: true },
  { key: 'status', label: 'Status', sortable: true },
]

const transport = useTransport()
const aiPrompt = ref('')
const aiReply = ref('')
const aiProviderUsed = ref(props.aiProvider || 'gemini')
const aiError = ref('')

const { mutateAsync: requestAssist, isPending: aiBusy } = useMutation<
  { content?: string; provider?: string },
  { prompt: string }
>((vars) => transport.post('/api/ai/assist', vars))

async function runAssist() {
  if (!aiPrompt.value.trim()) return
  aiError.value = ''
  try {
    const data = await requestAssist({ prompt: aiPrompt.value })
    aiReply.value = data.content || ''
    aiProviderUsed.value = data.provider || props.aiProvider
  } catch (err) {
    aiError.value = err instanceof Error ? err.message : 'AI assist request failed'
  }
}
</script>

<template>
  <main class="mx-auto max-w-5xl space-y-6 px-6 py-10 text-foreground">
    <div class="flex flex-wrap items-center justify-between gap-4">
      <div class="space-y-1">
        <Breadcrumbs :items="[{ label: 'Home', href: '/' }, { label: 'Dashboard' }]" />
        <h1 class="text-2xl font-bold tracking-tight">{{ appName }} Workspace</h1>
      </div>
      <div class="flex items-center gap-2 text-sm">
        <Link href="/billing" class="rounded-xl border border-border px-3 py-1.5 hover:bg-muted"
          >Billing</Link
        >
        <Link href="/account" class="rounded-xl border border-border px-3 py-1.5 hover:bg-muted"
          >Account</Link
        >
        <a href="/admin" class="rounded-xl border border-border px-3 py-1.5 hover:bg-muted"
          >/admin</a
        >
      </div>
    </div>

    <div class="grid gap-4 sm:grid-cols-3">
      <StatCard label="Projects" :value="projects.length" :icon="PhFolderOpen" />
      <StatCard label="Notes" :value="notes.length" :icon="PhNotePencil" />
      <StatCard
        label="Events (7d)"
        :value="analytics.total_events"
        :hint="`${analytics.unique_visitors} unique daily visitors`"
        :icon="PhChartBar"
      />
    </div>

    <DataTable v-if="projects.length" :columns="columns" :rows="projects" searchable />
    <EmptyState
      v-else
      title="No projects created yet"
      description="Authenticate at /login and POST to /api/projects to populate your workspace."
      :icon="PhFolderOpen"
    />

    <Card class="space-y-3">
      <div class="flex items-center justify-between gap-2">
        <div class="flex items-center gap-2 font-semibold">
          <PhSparkle class="size-5 text-primary" weight="duotone" />
          <span>AI Service Assist (Default: {{ aiProviderUsed }})</span>
        </div>
      </div>
      <template v-if="isAuthenticated">
        <Alert v-if="aiError" color="error" :title="aiError" />
        <Textarea v-model="aiPrompt" placeholder="Ask the pluggable AI service layer..." />
        <Button color="primary" size="sm" :loading="aiBusy" @click="runAssist"
          >Run AI Assist</Button
        >
        <pre v-if="aiReply" class="rounded-xl bg-muted p-4 text-xs whitespace-pre-wrap">{{
          aiReply
        }}</pre>
      </template>
      <div
        v-else
        class="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-border bg-muted/40 p-4"
      >
        <p class="text-sm text-muted-foreground">
          Sign in to run authenticated, rate-limited AI service completions.
        </p>
        <Link
          href="/login"
          class="inline-flex rounded-xl bg-primary px-4 py-2 text-sm font-medium text-primary-foreground"
        >
          Sign in to use AI Assist
        </Link>
      </div>
    </Card>
  </main>
</template>
