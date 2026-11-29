<script setup lang="ts">
import { ref } from 'vue'
import { Alert, Badge, Breadcrumbs, Button, Card, Input, useHead } from '@crapload/client'
import { PhKey, PhShieldCheck, PhUserCircle } from '@phosphor-icons/vue'

const props = defineProps<{
  user: { id: string; email: string; is_staff: boolean } | null
}>()

useHead({ title: 'Account & Security' })

const setupSecret = ref('')
const otpauthUri = ref('')
const recoveryCodes = ref<string[]>([])
const totpCode = ref('')
const statusMsg = ref('')
const errorMsg = ref('')

function readCsrf(): string {
  if (typeof document === 'undefined') return ''
  for (const part of document.cookie.split(';')) {
    const t = part.trim()
    if (t.startsWith('csrftoken=')) return decodeURIComponent(t.slice(10))
  }
  return ''
}

async function startTotp() {
  errorMsg.value = ''
  statusMsg.value = ''
  const csrf = readCsrf()
  const headers: Record<string, string> = {}
  if (csrf) headers['X-CSRF-Token'] = csrf
  const res = await fetch('/api/auth/totp/setup', {
    method: 'POST',
    credentials: 'same-origin',
    headers,
  })
  const data = await res.json()
  if (!res.ok) {
    errorMsg.value = data.error || 'Could not start 2FA setup'
    return
  }
  setupSecret.value = data.secret || ''
  otpauthUri.value = data.otpauth_uri || ''
  recoveryCodes.value = data.recovery_codes || []
}

async function confirmTotp() {
  errorMsg.value = ''
  statusMsg.value = ''
  const csrf = readCsrf()
  const headers: Record<string, string> = { 'Content-Type': 'application/json' }
  if (csrf) headers['X-CSRF-Token'] = csrf
  const res = await fetch('/api/auth/totp/confirm', {
    method: 'POST',
    credentials: 'same-origin',
    headers,
    body: JSON.stringify({ code: totpCode.value }),
  })
  const data = await res.json()
  if (!res.ok) {
    errorMsg.value = data.error || 'Invalid verification code'
    return
  }
  statusMsg.value = 'Two-factor authentication is now enabled.'
  setupSecret.value = ''
  totpCode.value = ''
}
</script>

<template>
  <main class="mx-auto max-w-4xl space-y-6 px-6 py-10 text-foreground">
    <Breadcrumbs
      :items="[
        { label: 'Home', href: '/' },
        { label: 'Dashboard', href: '/dashboard' },
        { label: 'Account & Security' },
      ]"
    />

    <div class="flex flex-wrap items-center justify-between gap-4">
      <div class="flex items-center gap-3">
        <PhUserCircle class="size-8 text-primary" weight="duotone" />
        <div>
          <h1 class="text-2xl font-bold tracking-tight">Account &amp; Security</h1>
          <p class="text-sm text-muted-foreground">
            {{ user ? user.email : 'Sign in to manage 2FA, sessions, and API keys.' }}
          </p>
        </div>
      </div>
      <Badge v-if="user?.is_staff" color="success">Staff Access</Badge>
    </div>

    <Alert v-if="statusMsg" color="success" :title="statusMsg" />
    <Alert v-if="errorMsg" color="error" :title="errorMsg" />

    <Card v-if="user" class="space-y-4">
      <div class="flex items-center justify-between gap-4">
        <div class="flex items-center gap-2.5">
          <PhShieldCheck class="size-5 text-primary" weight="duotone" />
          <div>
            <h2 class="font-semibold">Authenticator 2FA (RFC 6238 TOTP)</h2>
            <p class="text-xs text-muted-foreground">
              TOTP secrets are stored via ORM EncryptedField with single-use recovery codes.
            </p>
          </div>
        </div>
        <Button color="primary" size="sm" @click="startTotp">
          <PhKey class="size-4" />
          <span>Configure 2FA</span>
        </Button>
      </div>

      <div v-if="setupSecret" class="space-y-3 rounded-xl border border-border bg-muted/40 p-4">
        <p class="text-xs text-muted-foreground">Add secret to your authenticator app:</p>
        <code class="block rounded-lg bg-card px-3 py-2 font-mono text-xs">{{ setupSecret }}</code>
        <p v-if="otpauthUri" class="break-all font-mono text-[11px] text-muted-foreground">
          {{ otpauthUri }}
        </p>
        <div v-if="recoveryCodes.length" class="flex flex-wrap gap-2">
          <Badge v-for="code in recoveryCodes" :key="code" color="secondary">{{ code }}</Badge>
        </div>
        <div class="flex items-center gap-2 pt-2">
          <Input v-model="totpCode" placeholder="6-digit code" class="max-w-44" />
          <Button color="primary" size="sm" @click="confirmTotp">Confirm Code</Button>
        </div>
      </div>
    </Card>

    <Card v-else class="flex items-center justify-between">
      <p class="text-sm text-muted-foreground">You are not signed in.</p>
      <a href="/login" class="rounded-xl bg-primary px-4 py-2 text-sm font-medium text-primary-foreground">
        Sign In
      </a>
    </Card>
  </main>
</template>
