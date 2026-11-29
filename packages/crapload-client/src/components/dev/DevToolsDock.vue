<script setup lang="ts">
import { computed, onScopeDispose, shallowRef, watch } from 'vue'
import {
  PhArrowsClockwise,
  PhBroadcast,
  PhDatabase,
  PhLightning,
  PhMoon,
  PhSun,
  PhTerminalWindow,
  PhTranslate,
  PhX,
} from '@phosphor-icons/vue'
import { useI18n, useTheme } from '../../runtime/composables'
import { isBrowser } from '../../runtime/context'
import { Link } from '../../runtime/navigation'
import { useNetwork } from '../../runtime/offline'
import { getDefaultQueryClient, type QueryClient } from '../../runtime/query'
import { getDefaultTransport, type CraploadTransport } from '../../runtime/transport'
import Badge from '../ui/Badge.vue'
import Button from '../ui/Button.vue'

interface CacheSnapshotEntry {
  key: string
  stale: boolean
  observers: number
  tags: string[]
  updatedAt: number
}

interface InternalCacheEntryLike {
  key: string
  updatedAt: number
  staleTime: number
  invalidated: boolean
  tags: Set<string>
  observers: Set<unknown>
}

const {
  enabled = true,
  position = 'bottom-end',
  queryClient: queryClientProp,
  transport: transportProp,
  class: extraClass,
} = defineProps<{
  enabled?: boolean
  position?: 'bottom-end' | 'bottom-start'
  queryClient?: QueryClient
  transport?: CraploadTransport
  class?: string
}>()

const isOpen = shallowRef(false)
const activeTab = shallowRef<'overview' | 'queries' | 'links'>('overview')
const liveViewNames = shallowRef<string[]>([])
const cacheSnapshot = shallowRef<CacheSnapshotEntry[]>([])

const activeClient = computed(() => queryClientProp ?? getDefaultQueryClient())
const activeTransport = computed(() => transportProp ?? getDefaultTransport())

const { resolvedTheme, toggleTheme } = useTheme()
const { locale, dir, setLocale } = useI18n()
const { isOnline, pendingMutations, isFlushing, flushQueue } = useNetwork()

const wsState = computed(() => activeTransport.value.connectionState.value)

const wsBadgeColor = computed(() => {
  switch (wsState.value) {
    case 'connected':
      return 'success'
    case 'connecting':
    case 'reconnecting':
      return 'warning'
    case 'closed':
      return 'error'
    default:
      return 'secondary'
  }
})

function refreshDiagnostics() {
  if (isBrowser()) {
    const nodes = Array.from(document.querySelectorAll<HTMLElement>('[data-live-view]'))
    liveViewNames.value = nodes.map((el) => el.dataset.liveView ?? 'unnamed')
  }

  const client = activeClient.value
  const rawCache = (client as unknown as { cache?: Map<string, InternalCacheEntryLike> }).cache
  if (rawCache instanceof Map) {
    const entries: CacheSnapshotEntry[] = []
    for (const entry of rawCache.values()) {
      const stale =
        entry.invalidated ||
        entry.updatedAt === 0 ||
        Date.now() - entry.updatedAt >= entry.staleTime
      entries.push({
        key: entry.key,
        stale,
        observers: entry.observers.size,
        tags: Array.from(entry.tags),
        updatedAt: entry.updatedAt,
      })
    }
    cacheSnapshot.value = entries
  } else {
    cacheSnapshot.value = []
  }
}

let pollTimer: ReturnType<typeof setInterval> | null = null

if (isBrowser()) {
  watch(
    isOpen,
    (open) => {
      refreshDiagnostics()
      if (pollTimer) {
        clearInterval(pollTimer)
        pollTimer = null
      }
      if (open) {
        pollTimer = setInterval(refreshDiagnostics, 1500)
      }
    },
    { immediate: true },
  )

  onScopeDispose(() => {
    if (pollTimer) {
      clearInterval(pollTimer)
      pollTimer = null
    }
  })
}

const DEV_ROUTES = [
  { label: 'UI Showcase', href: '/dev/showcase', hint: 'Components & Mobile Kit' },
  { label: 'Mailbox', href: '/dev/mailbox', hint: 'Dev Email Preview' },
  { label: 'Logs', href: '/dev/logs', hint: 'Structured Log Tail' },
  { label: 'Queries', href: '/dev/queries', hint: 'ORM / SQL Inspector' },
  { label: 'OpenAPI Docs', href: '/api/docs', hint: 'Interactive API Spec' },
] as const

function toggleRtl() {
  setLocale(dir.value === 'rtl' ? 'en' : 'he')
}
</script>

<template>
  <div
    v-if="enabled"
    :class="[
      'fixed bottom-3 z-40 pb-safe',
      position === 'bottom-start' ? 'start-3 ps-safe' : 'end-3 pe-safe',
      extraClass,
    ]"
  >
    <Transition
      enter-active-class="transition duration-150 ease-out"
      enter-from-class="opacity-0 translate-y-2 scale-95"
      enter-to-class="opacity-100 translate-y-0 scale-100"
      leave-active-class="transition duration-100 ease-in"
      leave-from-class="opacity-100 translate-y-0 scale-100"
      leave-to-class="opacity-0 translate-y-2 scale-95"
    >
      <div
        v-if="isOpen"
        role="region"
        aria-label="Crapload DevTools"
        class="mb-2 w-[min(24rem,calc(100vw-1.5rem))] overflow-hidden rounded-2xl border border-border bg-card text-card-foreground shadow-2xl"
      >
        <div
          class="flex items-center justify-between gap-2 border-b border-border bg-muted/40 px-3.5 py-2.5"
        >
          <div class="flex items-center gap-2 min-w-0">
            <PhTerminalWindow
              class="size-4 text-primary shrink-0"
              weight="bold"
              aria-hidden="true"
            />
            <span class="text-xs font-semibold tracking-tight truncate">Crapload DevTools</span>
            <Badge size="sm" :color="wsBadgeColor" variant="soft" dot>
              {{ wsState }}
            </Badge>
          </div>
          <div class="flex items-center gap-1 shrink-0">
            <button
              type="button"
              class="inline-flex min-h-9 min-w-9 items-center justify-center rounded-lg text-muted-foreground hover:bg-muted hover:text-foreground transition-colors cursor-pointer"
              aria-label="Refresh diagnostics"
              @click="refreshDiagnostics"
            >
              <PhArrowsClockwise class="size-3.5" weight="bold" aria-hidden="true" />
            </button>
            <button
              type="button"
              class="inline-flex min-h-9 min-w-9 items-center justify-center rounded-lg text-muted-foreground hover:bg-muted hover:text-foreground transition-colors cursor-pointer"
              aria-label="Close DevTools"
              @click="isOpen = false"
            >
              <PhX class="size-3.5" weight="bold" aria-hidden="true" />
            </button>
          </div>
        </div>

        <div class="flex border-b border-border px-2 pt-1.5 gap-1">
          <button
            v-for="tab in ['overview', 'queries', 'links'] as const"
            :key="tab"
            type="button"
            :class="[
              'min-h-9 rounded-t-lg px-3 text-xs font-medium capitalize transition-colors cursor-pointer',
              activeTab === tab
                ? 'bg-background text-primary border-b-2 border-primary'
                : 'text-muted-foreground hover:text-foreground',
            ]"
            @click="activeTab = tab"
          >
            {{ tab }}
          </button>
        </div>

        <div class="max-h-72 overflow-y-auto p-3.5 text-xs">
          <div v-if="activeTab === 'overview'" class="space-y-3">
            <div class="grid grid-cols-2 gap-2">
              <div class="rounded-xl border border-border bg-muted/30 p-2.5">
                <div class="flex items-center gap-1.5 text-muted-foreground">
                  <PhDatabase class="size-3.5" aria-hidden="true" />
                  <span>Query Cache</span>
                </div>
                <p class="mt-1 text-base font-bold tabular-nums">{{ cacheSnapshot.length }}</p>
              </div>
              <div class="rounded-xl border border-border bg-muted/30 p-2.5">
                <div class="flex items-center gap-1.5 text-muted-foreground">
                  <PhLightning class="size-3.5" aria-hidden="true" />
                  <span>LiveViews</span>
                </div>
                <p class="mt-1 text-base font-bold tabular-nums">{{ liveViewNames.length }}</p>
              </div>
            </div>

            <div
              class="flex items-center justify-between rounded-xl border border-border px-3 py-2"
            >
              <div>
                <p class="font-medium text-foreground">Offline Queue</p>
                <p class="text-[11px] text-muted-foreground">
                  {{ isOnline ? 'Online' : 'Offline' }} &middot; {{ pendingMutations }} pending
                </p>
              </div>
              <Button
                v-if="pendingMutations > 0"
                size="sm"
                variant="soft"
                color="info"
                :loading="isFlushing"
                @click="flushQueue()"
              >
                Flush
              </Button>
            </div>

            <div v-if="liveViewNames.length > 0" class="space-y-1">
              <p class="text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">
                Active LiveViews
              </p>
              <div class="flex flex-wrap gap-1.5">
                <Badge
                  v-for="(name, idx) in liveViewNames"
                  :key="`${name}-${idx}`"
                  size="sm"
                  color="accent"
                >
                  {{ name }}
                </Badge>
              </div>
            </div>

            <div class="flex items-center gap-2 pt-1">
              <Button
                size="sm"
                variant="outline"
                color="secondary"
                class="flex-1"
                @click="toggleTheme"
              >
                <template #leading>
                  <PhSun v-if="resolvedTheme === 'dark'" class="size-3.5" aria-hidden="true" />
                  <PhMoon v-else class="size-3.5" aria-hidden="true" />
                </template>
                {{ resolvedTheme === 'dark' ? 'Light' : 'Dark' }}
              </Button>
              <Button
                size="sm"
                variant="outline"
                color="secondary"
                class="flex-1"
                @click="toggleRtl"
              >
                <template #leading>
                  <PhTranslate class="size-3.5" aria-hidden="true" />
                </template>
                {{ dir.toUpperCase() }} ({{ locale }})
              </Button>
            </div>
          </div>

          <div v-else-if="activeTab === 'queries'" class="space-y-2">
            <p v-if="cacheSnapshot.length === 0" class="py-6 text-center text-muted-foreground">
              No cached query entries yet.
            </p>
            <div
              v-for="entry in cacheSnapshot"
              :key="entry.key"
              class="rounded-xl border border-border bg-muted/25 p-2.5 space-y-1"
            >
              <div class="flex items-center justify-between gap-2">
                <span class="font-mono text-[11px] font-medium truncate">{{ entry.key }}</span>
                <Badge size="sm" :color="entry.stale ? 'warning' : 'success'" variant="soft">
                  {{ entry.stale ? 'stale' : 'fresh' }}
                </Badge>
              </div>
              <div class="flex items-center justify-between text-[11px] text-muted-foreground">
                <span>Observers: {{ entry.observers }}</span>
                <span v-if="entry.tags.length > 0">Tags: {{ entry.tags.join(', ') }}</span>
              </div>
            </div>
          </div>

          <div v-else class="space-y-1.5">
            <Link
              v-for="route in DEV_ROUTES"
              :key="route.href"
              :href="route.href"
              class="flex min-h-11 items-center justify-between rounded-xl border border-border/70 px-3 py-2 hover:bg-muted transition-colors"
            >
              <span class="font-medium text-foreground">{{ route.label }}</span>
              <span class="text-[11px] text-muted-foreground">{{ route.hint }}</span>
            </Link>
          </div>
        </div>
      </div>
    </Transition>

    <button
      type="button"
      class="inline-flex min-h-11 items-center gap-2 rounded-full border border-border bg-card/95 px-3.5 text-xs font-semibold text-foreground shadow-lg backdrop-blur-md hover:bg-muted transition-colors cursor-pointer"
      :aria-expanded="isOpen"
      aria-label="Toggle Crapload DevTools"
      @click="isOpen = !isOpen"
    >
      <PhBroadcast
        :class="['size-4', wsState === 'connected' ? 'text-success' : 'text-warning']"
        weight="bold"
        aria-hidden="true"
      />
      <span>Dev</span>
      <span
        v-if="pendingMutations > 0"
        class="inline-flex min-w-4 h-4 items-center justify-center rounded-full bg-warning px-1 text-[10px] font-bold text-warning-foreground"
      >
        {{ pendingMutations }}
      </span>
    </button>
  </div>
</template>
