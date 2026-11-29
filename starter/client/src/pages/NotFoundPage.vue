<script setup lang="ts">
import { Card, useHead } from '@crapload/client'
import { PhWarningCircle } from '@phosphor-icons/vue'

useHead({ title: '404 — Page Not Found' })
</script>

<template>
  <main class="mx-auto flex min-h-[70dvh] max-w-lg items-center px-6 py-12 text-foreground">
    <Card padding="lg" class="w-full space-y-4 text-center">
      <PhWarningCircle class="mx-auto size-12 text-warning" weight="duotone" />
      <h1 class="text-2xl font-bold tracking-tight">404 — Page Not Found</h1>
      <p class="text-sm text-muted-foreground">
        The route you requested could not be found on this Crapload server.
      </p>
      <div class="flex justify-center gap-3">
        <a
          href="/"
          class="rounded-xl bg-primary px-4 py-2 text-sm font-medium text-primary-foreground"
        >
          Back Home
        </a>
        <a href="/features" class="rounded-xl border border-border px-4 py-2 text-sm font-medium">
          Explore Features
        </a>
      </div>
    </Card>
  </main>
</template>
