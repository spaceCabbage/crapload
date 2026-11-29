<script setup lang="ts">
import { useHead, useTheme } from '@crapload/client'
import { PhLightning, PhMoon, PhShieldCheck, PhSun } from '@phosphor-icons/vue'

const props = defineProps<{
  appName: string
  environment: string
  version: string
  modules: string[]
  features: string[]
}>()

useHead({
  title: `${props.appName} — Powered by Crapload`,
  description: 'Minimal-dependency async Python 3.13+ and Vue 3 fullstack starter.',
})

const { resolvedTheme, setTheme } = useTheme()

function toggleTheme() {
  setTheme(resolvedTheme.value === 'dark' ? 'light' : 'dark')
}
</script>

<template>
  <div class="min-h-dvh bg-background text-foreground">
    <header class="border-b border-border bg-card/80 backdrop-blur">
      <div class="mx-auto flex max-w-5xl items-center justify-between px-6 py-4">
        <div class="flex items-center gap-3">
          <PhLightning class="size-6 text-primary" weight="duotone" />
          <span class="font-semibold tracking-tight">{{ appName }}</span>
          <span
            class="rounded-full border border-border bg-muted px-2.5 py-0.5 font-mono text-xs text-muted-foreground"
          >
            v{{ version }} · {{ environment }}
          </span>
        </div>

        <div class="flex flex-wrap items-center gap-2">
          <a
            href="/features"
            class="rounded-lg border border-primary/40 bg-primary/10 px-3 py-1.5 text-sm font-medium text-primary hover:bg-primary/20"
          >
            Features
          </a>
          <a
            href="/dashboard"
            class="rounded-lg border border-border px-3 py-1.5 text-sm font-medium hover:bg-muted"
          >
            Dashboard
          </a>
          <a
            href="/bugs"
            class="rounded-lg border border-border px-3 py-1.5 text-sm font-medium hover:bg-muted"
          >
            Bugs
          </a>
          <a
            href="/users"
            class="rounded-lg border border-border px-3 py-1.5 text-sm font-medium hover:bg-muted"
          >
            Users
          </a>
          <a
            href="/settings"
            class="rounded-lg border border-border px-3 py-1.5 text-sm font-medium hover:bg-muted"
          >
            Settings
          </a>
          <a
            href="/login"
            class="rounded-lg border border-border px-3 py-1.5 text-sm font-medium hover:bg-muted"
          >
            Sign In
          </a>
          <a
            href="/account"
            class="rounded-lg border border-border px-3 py-1.5 text-sm font-medium hover:bg-muted"
          >
            Account
          </a>
          <a
            href="/billing"
            class="rounded-lg border border-border px-3 py-1.5 text-sm font-medium hover:bg-muted"
          >
            Billing
          </a>
          <a
            href="/admin"
            class="rounded-lg border border-border px-3 py-1.5 text-sm font-medium hover:bg-muted"
          >
            /admin
          </a>
          <button
            type="button"
            class="inline-flex items-center gap-2 rounded-lg border border-border px-3 py-1.5 text-sm font-medium hover:bg-muted"
            @click="toggleTheme"
          >
            <PhSun v-if="resolvedTheme === 'dark'" class="size-4" />
            <PhMoon v-else class="size-4" />
            <span>{{ resolvedTheme === 'dark' ? 'Light' : 'Dark' }}</span>
          </button>
        </div>
      </div>
    </header>

    <main class="mx-auto max-w-5xl space-y-10 px-6 py-12">
      <section class="space-y-4">
        <div
          class="inline-flex items-center gap-2 rounded-full border border-primary/25 bg-primary/10 px-3 py-1 text-xs font-medium text-primary"
        >
          <PhShieldCheck class="size-4" />
          <span>Clean-Room MIT · Valkey 8 · Postgres 17 · Caddy 2</span>
        </div>
        <h1 class="text-4xl font-bold tracking-tight sm:text-5xl">
          Your Crapload starter is live.
        </h1>
        <p class="max-w-2xl text-base leading-relaxed text-muted-foreground">
          Edit <code class="font-mono text-foreground">server/models.py</code>,
          <code class="font-mono text-foreground">server/views.py</code>, and
          <code class="font-mono text-foreground">client/src/pages/HomePage.vue</code> to build your
          product without dependency bloat.
        </p>
      </section>

      <section class="grid gap-4 sm:grid-cols-2">
        <article
          v-for="feature in features"
          :key="feature"
          class="rounded-xl border border-border bg-card p-5 shadow-xs"
        >
          <h2 class="font-semibold">{{ feature }}</h2>
        </article>
      </section>

      <section class="rounded-xl border border-border bg-card p-6">
        <h2 class="mb-3 text-sm font-semibold tracking-wider text-muted-foreground uppercase">
          Enabled Modules
        </h2>
        <div class="flex flex-wrap gap-2">
          <span
            v-for="mod in modules"
            :key="mod"
            class="rounded-md bg-muted px-2.5 py-1 font-mono text-xs text-foreground"
          >
            {{ mod }}
          </span>
        </div>
      </section>
    </main>
  </div>
</template>
