<script setup lang="ts">
import { computed, shallowRef, useTemplateRef } from 'vue'
import { PhArrowsClockwise } from '@phosphor-icons/vue'
import { useHaptics } from '../../runtime/composables'
import Spinner from '../ui/Spinner.vue'

const {
  disabled = false,
  threshold = 72,
  maxPull = 120,
  pullingText = 'Pull to refresh',
  releaseText = 'Release to refresh',
  refreshingText = 'Refreshing...',
  onRefresh,
  class: extraClass,
} = defineProps<{
  disabled?: boolean
  threshold?: number
  maxPull?: number
  pullingText?: string
  releaseText?: string
  refreshingText?: string
  onRefresh?: () => Promise<void> | void
  class?: string
}>()

const emit = defineEmits<{
  refresh: [done: () => void]
}>()

const { impact } = useHaptics()
const containerRef = useTemplateRef<HTMLElement>('container')

const pullDistance = shallowRef(0)
const isRefreshing = shallowRef(false)
const isPulling = shallowRef(false)

let startY = 0
let crossedThreshold = false

const isReady = computed(() => pullDistance.value >= threshold)

const statusLabel = computed(() => {
  if (isRefreshing.value) return refreshingText
  if (isReady.value) return releaseText
  return pullingText
})

function finishRefresh() {
  isRefreshing.value = false
  pullDistance.value = 0
}

function onTouchStart(event: TouchEvent) {
  if (disabled || isRefreshing.value) return
  const el = containerRef.value
  if (el && el.scrollTop > 0) return
  const touch = event.touches[0]
  if (!touch) return
  startY = touch.clientY
  crossedThreshold = false
  isPulling.value = true
}

function onTouchMove(event: TouchEvent) {
  if (!isPulling.value || disabled || isRefreshing.value) return
  const touch = event.touches[0]
  if (!touch) return
  const rawDelta = touch.clientY - startY
  if (rawDelta <= 0) {
    pullDistance.value = 0
    return
  }
  const damped = Math.min(maxPull, Math.round(rawDelta * 0.5))
  pullDistance.value = damped
  if (damped >= threshold && !crossedThreshold) {
    crossedThreshold = true
    impact('light')
  } else if (damped < threshold) {
    crossedThreshold = false
  }
}

async function onTouchEnd() {
  if (!isPulling.value) return
  isPulling.value = false

  if (pullDistance.value >= threshold && !isRefreshing.value) {
    isRefreshing.value = true
    pullDistance.value = 52
    impact('medium')

    if (onRefresh) {
      try {
        await onRefresh()
      } finally {
        finishRefresh()
      }
    } else {
      emit('refresh', finishRefresh)
    }
  } else {
    pullDistance.value = 0
  }
}
</script>

<template>
  <div
    ref="container"
    :class="['relative overflow-y-auto overscroll-y-contain', extraClass]"
    @touchstart.passive="onTouchStart"
    @touchmove.passive="onTouchMove"
    @touchend="onTouchEnd"
    @touchcancel="onTouchEnd"
  >
    <div
      class="flex items-center justify-center overflow-hidden text-xs font-medium text-muted-foreground"
      :style="{
        height: `${pullDistance}px`,
        transition: isPulling ? 'none' : 'height 220ms cubic-bezier(0.22, 1, 0.36, 1)',
      }"
      aria-live="polite"
    >
      <div v-if="pullDistance > 8 || isRefreshing" class="flex items-center gap-2 py-2">
        <Spinner v-if="isRefreshing" size="sm" color="primary" :label="refreshingText" />
        <PhArrowsClockwise
          v-else
          class="size-4 transition-transform duration-150"
          :class="isReady ? 'rotate-180 text-primary' : ''"
          weight="bold"
          aria-hidden="true"
        />
        <span>{{ statusLabel }}</span>
      </div>
    </div>

    <slot :is-refreshing="isRefreshing" :pull-distance="pullDistance" />
  </div>
</template>
