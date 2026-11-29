<script setup lang="ts">
import { ref } from 'vue'
import { Alert, Button, Card, Input, useHead, useMutation, useTransport } from '@crapload/client'
import { PhEnvelopeSimple } from '@phosphor-icons/vue'

const props = defineProps<{
  appName: string
  multiTenancyEnabled: boolean
  token: string
}>()

useHead({ title: `Workspace Invite — ${props.appName}` })

const transport = useTransport()
const inviteToken = ref(props.token || '')
const status = ref('')
const error = ref('')

const { mutateAsync: submitAcceptInvite, isPending: busy } = useMutation<
  unknown,
  { token: string }
>((vars) => transport.post('/api/workspaces/invites/accept', vars))

async function acceptInvite() {
  error.value = ''
  status.value = ''
  try {
    await submitAcceptInvite({ token: inviteToken.value })
    status.value = 'Invitation accepted! Open Dashboard to switch workspaces.'
  } catch (err) {
    error.value = err instanceof Error ? err.message : 'Could not accept invitation.'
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
        <Button
          class="w-full"
          :loading="busy"
          :disabled="!multiTenancyEnabled"
          @click="acceptInvite"
        >
          Join Workspace
        </Button>
      </div>
    </Card>
  </main>
</template>
