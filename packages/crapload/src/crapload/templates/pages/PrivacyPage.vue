<script setup lang="ts">
import { Breadcrumbs, Card, useHead } from '@crapload/client'
import { PhShieldCheck } from '@phosphor-icons/vue'

const props = defineProps<{
  appName: string
  version: string
}>()

useHead({ title: `Privacy & Security — ${props.appName}` })
</script>

<template>
  <main class="mx-auto max-w-3xl space-y-6 px-6 py-10 text-foreground">
    <Breadcrumbs :items="[{ label: 'Home', href: '/' }, { label: 'Privacy & Security' }]" />
    <Card padding="lg" class="space-y-4">
      <div class="flex items-center gap-2">
        <PhShieldCheck class="size-6 text-primary" weight="duotone" />
        <h1 class="text-2xl font-bold tracking-tight">Privacy &amp; Security Policy</h1>
      </div>
      <p class="text-sm leading-relaxed text-muted-foreground">
        {{ appName }} (v{{ version }}) runs on a zero-bloat security architecture: first-party
        cookie-free analytics, scrypt password hashing, HttpOnly + SameSite sessions, optional TOTP
        2FA, fail-closed workspace isolation, and redacted proxy logs.
      </p>
      <p class="text-sm leading-relaxed text-muted-foreground">
        Replace this page copy in <code>client/src/pages/PrivacyPage.vue</code> with your legal
        entity details before public production launch.
      </p>
    </Card>
  </main>
</template>
