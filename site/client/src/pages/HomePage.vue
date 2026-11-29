<script setup lang="ts">
import { useHead, useTheme } from '@crapload/client'
import { PhBookOpen, PhCopy, PhTerminalWindow } from '@phosphor-icons/vue'
import { ref } from 'vue'

defineProps<{
  version: string
}>()

useHead({
  title: 'crapload — The fullstack framework that ages well.',
  description:
    'Clean-room MIT async Python 3.13+ and Vue 3 fullstack framework with 3 Python deps.',
})

const { resolvedTheme, setTheme } = useTheme()
const copied = ref(false)
const command = 'curl -fsSL https://crapload.dev/install.sh | sh'

async function copyInstall() {
  await navigator.clipboard?.writeText(command)
  copied.value = true
  setTimeout(() => {
    copied.value = false
  }, 1500)
}
</script>

<template>
  <main class="min-h-dvh bg-background px-6 py-16 text-foreground">
    <div class="mx-auto max-w-4xl space-y-8">
      <div class="flex items-center justify-between">
        <span class="font-mono text-sm font-semibold text-primary">crapload v{{ version }}</span>
        <button
          type="button"
          class="rounded-lg border border-border px-3 py-1.5 text-sm hover:bg-muted"
          @click="setTheme(resolvedTheme === 'dark' ? 'light' : 'dark')"
        >
          Toggle Theme
        </button>
      </div>

      <h1 class="text-5xl font-extrabold tracking-tight">
        The fullstack framework that ages well.
      </h1>

      <div class="flex items-center justify-between rounded-xl border border-border bg-card p-4">
        <div class="flex items-center gap-3 font-mono text-sm">
          <PhTerminalWindow class="size-5 text-primary" />
          <span>{{ command }}</span>
        </div>
        <button
          type="button"
          class="inline-flex items-center gap-1.5 rounded-lg bg-primary px-3 py-1.5 text-xs font-semibold text-primary-foreground"
          @click="copyInstall"
        >
          <PhCopy class="size-4" />
          <span>{{ copied ? 'Copied' : 'Copy' }}</span>
        </button>
      </div>

      <div class="flex gap-3">
        <a
          href="/docs"
          class="inline-flex items-center gap-2 rounded-lg bg-primary px-4 py-2 text-sm font-semibold text-primary-foreground"
        >
          <PhBookOpen class="size-4" />
          <span>Documentation</span>
        </a>
      </div>
    </div>
  </main>
</template>
