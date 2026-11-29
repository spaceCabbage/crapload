<script setup lang="ts">
import { computed } from 'vue'
import { PhArrowsClockwise, PhWifiSlash } from '@phosphor-icons/vue'
import { useNetwork } from '../../runtime/offline'
import Button from '../ui/Button.vue'
import Spinner from '../ui/Spinner.vue'

const {
  offlineText = 'You are offline. Changes will sync when reconnected.',
  syncingText = 'Syncing queued changes...',
  queuedLabel = 'queued',
  showWhenOnlineWithQueue = true,
  safeTop = false,
  forceOffline,
  forcePendingCount,
  class: extraClass,
} = defineProps<{
  offlineText?: string
  syncingText?: string
  queuedLabel?: string
  showWhenOnlineWithQueue?: boolean
  safeTop?: boolean
  forceOffline?: boolean
  forcePendingCount?: number
  class?: string
}>()

const { isOnline, pendingMutations, isFlushing, flushQueue } = useNetwork()

const effectiveOnline = computed(() => (forceOffline ? false : isOnline.value))
const effectivePending = computed(() =>
  forcePendingCount !== undefined ? forcePendingCount : pendingMutations.value,
)

const isVisible = computed(() => {
  if (!effectiveOnline.value) return true
  if (showWhenOnlineWithQueue && (effectivePending.value > 0 || isFlushing.value)) return true
  return false
})
</script>

<template>
  <div
    v-if="isVisible"
    role="status"
    aria-live="polite"
    :class="[
      'w-full border-b px-4 py-2 text-xs font-medium transition-colors ps-safe pe-safe',
      safeTop ? 'pt-safe' : '',
      !effectiveOnline
        ? 'border-warning/30 bg-warning/15 text-foreground'
        : 'border-info/30 bg-info/15 text-foreground',
      extraClass,
    ]"
  >
    <div class="mx-auto flex max-w-5xl items-center justify-between gap-3">
      <div class="flex items-center gap-2 min-w-0">
        <Spinner v-if="isFlushing" size="xs" color="info" :label="syncingText" />
        <PhWifiSlash
          v-else-if="!effectiveOnline"
          class="size-4 shrink-0 text-warning"
          weight="bold"
          aria-hidden="true"
        />
        <PhArrowsClockwise
          v-else
          class="size-4 shrink-0 text-info"
          weight="bold"
          aria-hidden="true"
        />

        <span class="truncate">
          <template v-if="isFlushing">{{ syncingText }}</template>
          <template v-else-if="!effectiveOnline">{{ offlineText }}</template>
          <template v-else>Back online with pending changes ready to sync.</template>
        </span>

        <span
          v-if="effectivePending > 0"
          class="inline-flex shrink-0 items-center rounded-full bg-background/80 px-2 py-0.5 text-[11px] font-semibold tabular-nums"
        >
          {{ effectivePending }} {{ queuedLabel }}
        </span>
      </div>

      <Button
        v-if="effectiveOnline && effectivePending > 0 && !isFlushing"
        size="sm"
        color="info"
        variant="soft"
        @click="flushQueue()"
      >
        Sync now
      </Button>
    </div>
  </div>
</template>
