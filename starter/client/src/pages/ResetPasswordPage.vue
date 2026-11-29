<script setup lang="ts">
import { ref } from 'vue'
import { Alert, Button, Card, Input, useHead } from '@crapload/client'
import { PhLockKey } from '@phosphor-icons/vue'

const props = defineProps<{ appName: string }>()
useHead({ title: `Reset Password — ${props.appName}` })

const email = ref('')
const token = ref('')
const newPassword = ref('')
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

async function requestReset() {
  busy.value = true
  error.value = ''
  status.value = ''
  try {
    const csrf = readCsrf()
    const headers: Record<string, string> = { 'Content-Type': 'application/json' }
    if (csrf) headers['X-CSRF-Token'] = csrf
    const res = await fetch('/api/auth/password-reset/request', {
      method: 'POST',
      credentials: 'same-origin',
      headers,
      body: JSON.stringify({ email: email.value }),
    })
    if (res.ok) {
      status.value = 'If that account exists, a reset email has been queued.'
    } else {
      const data = await res.json().catch(() => ({}))
      error.value = data.error || 'Password reset endpoint returned an error.'
    }
  } catch {
    error.value = 'Network error requesting password reset'
  } finally {
    busy.value = false
  }
}

async function confirmReset() {
  busy.value = true
  error.value = ''
  status.value = ''
  try {
    const csrf = readCsrf()
    const headers: Record<string, string> = { 'Content-Type': 'application/json' }
    if (csrf) headers['X-CSRF-Token'] = csrf
    const res = await fetch('/api/auth/password-reset/confirm', {
      method: 'POST',
      credentials: 'same-origin',
      headers,
      body: JSON.stringify({ token: token.value, password: newPassword.value }),
    })
    if (res.ok) {
      status.value = 'Password updated! You can now sign in at /login.'
    } else {
      const data = await res.json().catch(() => ({}))
      error.value = data.error || 'Invalid or expired reset token.'
    }
  } catch {
    error.value = 'Network error confirming password reset'
  } finally {
    busy.value = false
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
        Remembered it? <a href="/login" class="text-primary underline">Back to Sign In</a>
      </p>
    </Card>
  </main>
</template>
