<script setup lang="ts">
import { ref } from 'vue'
import { Alert, Badge, Breadcrumbs, Button, Card, EmptyState, useHead } from '@crapload/client'
import { PhCreditCard, PhReceipt } from '@phosphor-icons/vue'

defineProps<{
  plans: Array<{ id: string; name: string; price_cents: number }>
  subscription: { id: string; status: string } | null
}>()

useHead({ title: 'Billing & Subscriptions' })

const error = ref('')

function readCsrf(): string {
  if (typeof document === 'undefined') return ''
  for (const part of document.cookie.split(';')) {
    const t = part.trim()
    if (t.startsWith('csrftoken=')) return decodeURIComponent(t.slice(10))
  }
  return ''
}

async function openPortal() {
  error.value = ''
  const csrf = readCsrf()
  const headers: Record<string, string> = {}
  if (csrf) headers['X-CSRF-Token'] = csrf
  const res = await fetch('/api/billing/portal', {
    method: 'POST',
    credentials: 'same-origin',
    headers,
  })
  const data = await res.json()
  if (!res.ok) {
    error.value = data.error || 'Stripe portal unavailable'
    return
  }
  if (data.url) window.location.href = data.url
}
</script>

<template>
  <main class="mx-auto max-w-4xl space-y-6 px-6 py-10 text-foreground">
    <Breadcrumbs
      :items="[
        { label: 'Home', href: '/' },
        { label: 'Dashboard', href: '/dashboard' },
        { label: 'Billing' },
      ]"
    />

    <div class="flex flex-wrap items-center justify-between gap-4">
      <div class="flex items-center gap-3">
        <PhCreditCard class="size-7 text-primary" weight="duotone" />
        <div>
          <h1 class="text-2xl font-bold tracking-tight">Plans &amp; Billing</h1>
          <p class="text-sm text-muted-foreground">
            Customer-first Stripe checkout &amp; webhook sync.
          </p>
        </div>
      </div>
      <div class="flex items-center gap-2">
        <Badge :color="subscription?.status === 'active' ? 'success' : 'secondary'">
          Status: {{ subscription?.status || 'free' }}
        </Badge>
        <Button size="sm" variant="outline" @click="openPortal">Customer Portal</Button>
      </div>
    </div>

    <Alert v-if="error" color="error" :title="error" />

    <div v-if="plans.length" class="grid gap-4 sm:grid-cols-2">
      <Card v-for="plan in plans" :key="plan.id" class="space-y-3">
        <h2 class="text-lg font-semibold">{{ plan.name }}</h2>
        <div class="text-2xl font-bold">${{ (plan.price_cents / 100).toFixed(2) }} / mo</div>
      </Card>
    </div>

    <EmptyState
      v-else
      title="No billing plans configured yet"
      description="Configure STRIPE_API_KEY and seed billing plans via `make seed` or /admin/billing."
      :icon="PhReceipt"
    />
  </main>
</template>
