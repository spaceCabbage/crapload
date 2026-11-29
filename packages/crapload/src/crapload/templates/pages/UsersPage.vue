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
  Link,
  Modal,
  useHead,
  useMutation,
  useTransport,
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

const transport = useTransport()
const inviteOpen = ref(false)
const inviteEmail = ref('')
const inviteStatus = ref('')
const inviteError = ref('')

const { mutateAsync: createInvite } = useMutation<unknown, { email: string; role: string }>(
  (vars) => transport.post('/api/workspaces/invite', vars),
)

async function sendInvite() {
  inviteError.value = ''
  inviteStatus.value = ''
  try {
    await createInvite({ email: inviteEmail.value, role: 'member' })
    inviteStatus.value = `Invite created for ${inviteEmail.value}`
    inviteEmail.value = ''
  } catch (err) {
    inviteError.value =
      err instanceof Error
        ? err.message
        : 'Could not send invite (check workspace header/auth).'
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
        <Link
          href="/login"
          class="inline-flex rounded-xl bg-primary px-4 py-2 text-sm font-medium text-primary-foreground"
        >
          Sign In
        </Link>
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
