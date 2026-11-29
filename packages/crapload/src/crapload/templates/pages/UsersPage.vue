<script setup lang="ts">
import { ref } from 'vue'
import {
  Alert,
  Badge,
  Breadcrumbs,
  Button,
  Card,
  DataTable,
  EmptyState,
  Input,
  Modal,
  useHead,
  type DataTableColumn,
} from '@crapload/client'
import { PhUsers } from '@phosphor-icons/vue'

interface UserRow {
  id: string
  email: string
  is_staff: boolean
  is_active: boolean
}

const props = defineProps<{
  appName: string
  multiTenancyEnabled: boolean
  isAuthenticated: boolean
  users: UserRow[]
}>()

useHead({ title: `Team & Users — ${props.appName}` })

const columns: DataTableColumn[] = [
  { key: 'email', label: 'Email', sortable: true },
  { key: 'is_staff', label: 'Staff', sortable: true },
  { key: 'is_active', label: 'Active', sortable: true },
]

const inviteOpen = ref(false)
const inviteEmail = ref('')
const inviteStatus = ref('')
const inviteError = ref('')

function readCsrf(): string {
  if (typeof document === 'undefined') return ''
  for (const part of document.cookie.split(';')) {
    const t = part.trim()
    if (t.startsWith('csrftoken=')) return decodeURIComponent(t.slice(10))
  }
  return ''
}

async function sendInvite() {
  inviteError.value = ''
  inviteStatus.value = ''
  try {
    const csrf = readCsrf()
    const headers: Record<string, string> = { 'Content-Type': 'application/json' }
    if (csrf) headers['X-CSRF-Token'] = csrf
    const res = await fetch('/api/workspaces/invite', {
      method: 'POST',
      credentials: 'same-origin',
      headers,
      body: JSON.stringify({ email: inviteEmail.value, role: 'member' }),
    })
    const data = await res.json()
    if (!res.ok) {
      inviteError.value = data.error || 'Could not send invite (check workspace header/auth).'
      return
    }
    inviteStatus.value = `Invite created for ${inviteEmail.value}`
    inviteEmail.value = ''
  } catch {
    inviteError.value = 'Network error sending invite'
  }
}
</script>

<template>
  <main class="mx-auto max-w-5xl space-y-6 px-6 py-10 text-foreground">
    <Breadcrumbs :items="[{ label: 'Home', href: '/' }, { label: 'Team & Users' }]" />
    <div class="flex flex-wrap items-center justify-between gap-4">
      <div class="flex items-center gap-3">
        <PhUsers class="size-6 text-primary" weight="duotone" />
        <h1 class="text-2xl font-bold tracking-tight">Team Directory</h1>
        <Badge :color="multiTenancyEnabled ? 'success' : 'secondary'">
          {{ multiTenancyEnabled ? 'Workspaces Enabled' : 'Single-Tenant Mode' }}
        </Badge>
      </div>
      <Button v-if="multiTenancyEnabled && isAuthenticated" @click="inviteOpen = true">
        Invite Teammate
      </Button>
    </div>

    <Alert
      v-if="!isAuthenticated"
      color="info"
      title="Sign in at /login to inspect workspace members and manage invitations."
    />

    <DataTable v-if="users.length" :columns="columns" :rows="users" searchable />
    <Card v-else padding="lg">
      <EmptyState
        title="No directory members visible"
        description="Sign in as a staff or workspace member to view active accounts."
      >
        <a
          href="/login"
          class="inline-flex rounded-xl bg-primary px-4 py-2 text-sm font-medium text-primary-foreground"
        >
          Sign In
        </a>
      </EmptyState>
    </Card>

    <Modal :open="inviteOpen" title="Invite Workspace Member" @update:open="inviteOpen = $event">
      <div class="space-y-4">
        <Alert v-if="inviteStatus" color="success" :title="inviteStatus" />
        <Alert v-if="inviteError" color="error" :title="inviteError" />
        <Input v-model="inviteEmail" type="email" placeholder="teammate@company.com" />
        <div class="flex justify-end gap-2">
          <Button variant="ghost" @click="inviteOpen = false">Cancel</Button>
          <Button @click="sendInvite">Send Invite</Button>
        </div>
      </div>
    </Modal>
  </main>
</template>
