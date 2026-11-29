<script setup lang="ts">
import { computed, ref } from 'vue'
import {
  Alert,
  Button,
  Card,
  Input,
  Link,
  useHead,
  useMutation,
  useTransport,
} from '@crapload/client'
import { PhLockKey } from '@phosphor-icons/vue'

const props = defineProps<{ appName: string }>()
useHead({ title: `Reset Password — ${props.appName}` })

const transport = useTransport()
const email = ref('')
const token = ref('')
const newPassword = ref('')
const status = ref('')
const error = ref('')

const { mutateAsync: sendResetRequest, isPending: reqPending } = useMutation<
  unknown,
  { email: string }
>((vars) => transport.post('/api/auth/password-reset/request', vars))

const { mutateAsync: sendResetConfirm, isPending: confPending } = useMutation<
  unknown,
  { token: string; password: string }
>((vars) => transport.post('/api/auth/password-reset/confirm', vars))

const busy = computed(() => reqPending.value || confPending.value)

async function requestReset() {
  error.value = ''
  status.value = ''
  try {
    await sendResetRequest({ email: email.value })
    status.value = 'If that account exists, a reset email has been queued.'
  } catch (err) {
    error.value = err instanceof Error ? err.message : 'Password reset endpoint returned an error.'
  }
}

async function confirmReset() {
  error.value = ''
  status.value = ''
  try {
    await sendResetConfirm({ token: token.value, password: newPassword.value })
    status.value = 'Password updated! You can now sign in at /login.'
  } catch (err) {
    error.value = err instanceof Error ? err.message : 'Invalid or expired reset token.'
  }
}
</script>

<template>
  <main class="mx-auto max-w-md space-y-6 px-6 py-12 text-foreground">
    <Card padding="lg" class="space-y-4">
      <div class="flex items-center gap-2">
        <PhLockKey class="size-6 text-primary" weight="duotone" />
        <h1 class="text-xl font-bold tracking-tight">Reset Password</h1>
      </div>

      <Alert v-if="status" color="success" :title="status" />
      <Alert v-if="error" color="error" :title="error" />

      <div class="space-y-2 border-b border-border pb-4">
        <label class="block text-xs font-medium text-muted-foreground">Account Email</label>
        <Input v-model="email" type="email" placeholder="you@company.com" />
        <Button class="w-full" :loading="busy" @click="requestReset">Send Reset Email</Button>
      </div>

      <div class="space-y-2">
        <label class="block text-xs font-medium text-muted-foreground">Reset Token</label>
        <Input v-model="token" placeholder="Paste token from email / dev mailbox" />
        <label class="block text-xs font-medium text-muted-foreground">New Password</label>
        <Input v-model="newPassword" type="password" placeholder="At least 10 characters" />
        <Button variant="outline" class="w-full" :loading="busy" @click="confirmReset">
          Confirm New Password
        </Button>
      </div>

      <p class="text-center text-xs text-muted-foreground">
        Remembered it? <Link href="/login" class="text-primary underline">Back to Sign In</Link>
      </p>
    </Card>
  </main>
</template>
