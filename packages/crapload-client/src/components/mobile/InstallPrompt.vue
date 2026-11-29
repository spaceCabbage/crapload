<script setup lang="ts">
import { computed, onScopeDispose, shallowRef } from 'vue'
import { PhDownloadSimple, PhShareNetwork, PhX } from '@phosphor-icons/vue'
import { isBrowser } from '../../runtime/context'
import Button from '../ui/Button.vue'

interface BeforeInstallPromptEvent extends Event {
  prompt: () => Promise<void>
  userChoice: Promise<{ outcome: 'accepted' | 'dismissed' }>
}

const {
  appName = 'Crapload App',
  description = 'Install for faster launch, full-screen view, and offline access.',
  storageKey = 'crapload-install-dismissed',
  forceIosHint = false,
  class: extraClass,
} = defineProps<{
  appName?: string
  description?: string
  storageKey?: string
  forceIosHint?: boolean
  class?: string
}>()

const emit = defineEmits<{
  install: [outcome: 'accepted' | 'dismissed']
  dismiss: []
}>()

const deferredPrompt = shallowRef<BeforeInstallPromptEvent | null>(null)
const dismissed = shallowRef(false)
const isIosSafari = shallowRef(false)
const isStandalone = shallowRef(false)

function readDismissed(): boolean {
  if (!isBrowser()) return false
  try {
    return window.localStorage.getItem(storageKey) === '1'
  } catch {
    return false
  }
}

function dismissBanner() {
  dismissed.value = true
  if (isBrowser()) {
    try {
      window.localStorage.setItem(storageKey, '1')
    } catch {
      // Ignore storage errors
    }
  }
  emit('dismiss')
}

async function triggerInstall() {
  const promptEv = deferredPrompt.value
  if (!promptEv) return
  await promptEv.prompt()
  const choice = await promptEv.userChoice
  emit('install', choice.outcome)
  deferredPrompt.value = null
  if (choice.outcome === 'accepted') {
    dismissed.value = true
  }
}

function onBeforeInstallPrompt(event: Event) {
  event.preventDefault()
  deferredPrompt.value = event as BeforeInstallPromptEvent
}

if (isBrowser()) {
  dismissed.value = readDismissed()
  const nav = window.navigator as Navigator & { standalone?: boolean }
  const ua = nav.userAgent ?? ''
  const standaloneMedia = window.matchMedia?.('(display-mode: standalone)').matches ?? false
  isStandalone.value = standaloneMedia || Boolean(nav.standalone)
  const isIos = /iPad|iPhone|iPod/.test(ua)
  const isSafari = /Safari/.test(ua) && !/CriOS|FxiOS|EdgiOS/.test(ua)
  isIosSafari.value = isIos && isSafari && !isStandalone.value

  window.addEventListener('beforeinstallprompt', onBeforeInstallPrompt)
  onScopeDispose(() => {
    window.removeEventListener('beforeinstallprompt', onBeforeInstallPrompt)
  })
}

const showIosHint = computed(() => forceIosHint || isIosSafari.value)
const isVisible = computed(() => {
  if (forceIosHint) return !dismissed.value
  if (dismissed.value || isStandalone.value) return false
  return Boolean(deferredPrompt.value) || isIosSafari.value
})
</script>

<template>
  <div
    v-if="isVisible"
    role="region"
    aria-label="Install application"
    :class="[
      'w-full rounded-2xl border border-border bg-card p-3.5 text-card-foreground shadow-lg pb-safe ps-safe pe-safe',
      extraClass,
    ]"
  >
    <div class="flex items-start gap-3">
      <div
        class="flex size-10 shrink-0 items-center justify-center rounded-xl bg-primary/12 text-primary"
      >
        <PhShareNetwork v-if="showIosHint && !deferredPrompt" class="size-5" aria-hidden="true" />
        <PhDownloadSimple v-else class="size-5" weight="bold" aria-hidden="true" />
      </div>

      <div class="min-w-0 flex-1">
        <p class="text-sm font-semibold text-foreground">{{ appName }}</p>
        <p
          v-if="showIosHint && !deferredPrompt"
          class="mt-0.5 text-xs text-muted-foreground leading-relaxed"
        >
          Tap <span class="font-semibold text-foreground">Share</span> then
          <span class="font-semibold text-foreground">Add to Home Screen</span> to install.
        </p>
        <p v-else class="mt-0.5 text-xs text-muted-foreground leading-relaxed">
          {{ description }}
        </p>

        <div v-if="deferredPrompt" class="mt-2.5 flex items-center gap-2">
          <Button size="sm" color="primary" variant="solid" @click="triggerInstall">
            Install
          </Button>
          <Button size="sm" color="secondary" variant="ghost" @click="dismissBanner">
            Not now
          </Button>
        </div>
      </div>

      <button
        type="button"
        class="inline-flex min-h-11 min-w-11 shrink-0 items-center justify-center rounded-xl text-muted-foreground hover:bg-muted hover:text-foreground transition-colors cursor-pointer -me-1.5 -mt-1.5"
        aria-label="Dismiss install prompt"
        @click="dismissBanner"
      >
        <PhX class="size-4" weight="bold" aria-hidden="true" />
      </button>
    </div>
  </div>
</template>
