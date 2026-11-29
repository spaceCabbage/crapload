<script setup lang="ts">
import { ref } from 'vue'
import { Alert, Button, Card, FormField, Input, useHead } from '@crapload/client'
import { PhArrowRight, PhLockKey, PhSignIn } from '@phosphor-icons/vue'

const props = defineProps<{
  appName: string
  allowRegistration?: boolean
}>()

useHead({ title: `Sign In — ${props.appName}` })

const email = ref('')
const password = ref('')
const error = ref('')
const loading = ref(false)

function readCsrf(): string {
  if (typeof document === 'undefined') return ''
  for (const part of document.cookie.split(';')) {
    const t = part.trim()
    if (t.startsWith('csrftoken=')) return decodeURIComponent(t.slice(10))
  }
  return ''
}

async function submitLogin() {
  error.value = ''
  loading.value = true
  try {
    const csrf = readCsrf()
    const headers: Record<string, string> = { 'Content-Type': 'application/json' }
    if (csrf) headers['X-CSRF-Token'] = csrf
    const res = await fetch('/api/auth/login', {
      method: 'POST',
      credentials: 'same-origin',
      headers,
      body: JSON.stringify({ email: email.value, password: password.value }),
    })
    const data = await res.json()
    if (!res.ok) {
      error.value = data.error || 'Sign-in failed'
      return
    }
    window.location.href = '/dashboard'
  } catch {
    error.value = 'Network error signing in'
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <main class="flex min-h-dvh items-center justify-center bg-background px-4 py-12 text-foreground">
    <Card class="w-full max-w-md space-y-5" padding="lg">
      <div class="space-y-1.5">
        <div class="inline-flex items-center gap-2 text-sm font-semibold text-primary">
          <PhLockKey class="size-5" weight="duotone" />
          <span>{{ appName }}</span>
        </div>
        <h1 class="text-2xl font-bold tracking-tight">Sign in to your account</h1>
        <p class="text-sm text-muted-foreground">
          Protected with CSRF tokens, scrypt hashing, and brute-force lockout.
        </p>
      </div>

      <Alert v-if="error" color="error" :title="error" />

      <form class="space-y-4" @submit.prevent="submitLogin">
        <FormField label="Email address">
          <Input v-model="email" type="email" required placeholder="you@company.com" />
        </FormField>

        <FormField label="Password">
          <Input v-model="password" type="password" required placeholder="••••••••••" />
        </FormField>

        <Button type="submit" color="primary" class="w-full justify-center" :loading="loading">
          <PhSignIn class="size-4" />
          <span>Sign In</span>
          <PhArrowRight class="size-4" />
        </Button>
      </form>

      <div class="flex items-center justify-between border-t border-border pt-4 text-xs text-muted-foreground">
        <a href="/" class="hover:text-foreground">Back home</a>
        <a v-if="allowRegistration" href="/register" class="font-medium text-primary hover:underline">
          Create an account
        </a>
      </div>
    </Card>
  </main>
</template>
