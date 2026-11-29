<script setup lang="ts">
import { ref } from 'vue'
import { Alert, Button, Card, Input, useHead } from '@crapload/client'
import { PhEnvelopeSimple } from '@phosphor-icons/vue'

const props = defineProps<{
  appName: string
  multiTenancyEnabled: boolean
  token: string
}>()

useHead({ title: `Workspace Invite — ${props.appName}` })

const inviteToken = ref(props.token || '')
const status = ref('')
const error = ref('')
const busy = ref(false)

function readCsrf(): string {
  if (typeof document === 'undefined') return ''
  for (const part of document.cookie.split(';')) {
    const t = part.trim()
    if (t.startsWith('csrftoken=')) return decodeURIComponent(t.slice(10))
  }
  return ''
}

async function acceptInvite() {
  busy.value = true
  error.value = ''
  status.value = ''
  try {
    const csrf = readCsrf()
    const headers: Record<string, string> = { 'Content-Type': 'application/json' }
    if (csrf) headers['X-CSRF-Token'] = csrf
    const res = await fetch('/api/workspaces/invites/accept', {
      method: 'POST',
      credentials: 'same-origin',
      headers,
      body: JSON.stringify({ token: inviteToken.value }),
    })
    const data = await res.json().catch(() => ({}))
    if (!res.ok) {
      error.value = data.error || 'Could not accept invitation.'
      return
    }
    status.value = 'Invitation accepted! Open Dashboard to switch workspaces.'
  } catch {
    error.value = 'Network error accepting invitation'
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <main class="mx-auto max-w-md px-6 py-12 text-foreground">
    <Card padding="lg" class="space-y-4">
      <div class="flex items-center gap-2">
        <PhEnvelopeSimple class="size-6 text-primary" weight="duotone" />
        <h1 class="text-xl font-bold tracking-tight">Accept Workspace Invite</h1>
      </div>

      <Alert
        v-if="!multiTenancyEnabled"
        color="warning"
        title="Multi-tenancy is currently opted out via MULTI_TENANCY_ENABLED=false."
      />
      <Alert v-if="status" color="success" :title="status" />
      <Alert v-if="error" color="error" :title="error" />

      <div class="space-y-2">
        <label class="block text-xs font-medium text-muted-foreground">Invitation Token</label>
        <Input v-model="inviteToken" placeholder="Paste workspace invitation token" />
        <Button class="w-full" :loading="busy" :disabled="!multiTenancyEnabled" @click="acceptInvite">
          Join Workspace
        </Button>
      </div>
    </Card>
  </main>
</template>
