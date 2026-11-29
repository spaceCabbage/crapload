<script setup lang="ts">
import { computed, shallowRef, type Component } from 'vue'
import { useHaptics, useI18n } from '../../runtime/composables'

export type SwipeActionColor =
  'primary' | 'secondary' | 'accent' | 'success' | 'warning' | 'error' | 'info'

export interface SwipeActionItem {
  id: string
  label: string
  color?: SwipeActionColor
  icon?: Component
  onClick?: () => void
}

const {
  leadingActions = [],
  trailingActions = [],
  threshold = 60,
  disabled = false,
  class: extraClass,
} = defineProps<{
  leadingActions?: SwipeActionItem[]
  trailingActions?: SwipeActionItem[]
  threshold?: number
  disabled?: boolean
  class?: string
}>()

const emit = defineEmits<{
  action: [actionId: string]
}>()

const { impact } = useHaptics()
const { isRtl } = useI18n()

const COLOR_CLASSES: Record<SwipeActionColor, string> = {
  primary: 'bg-primary text-primary-foreground',
  secondary: 'bg-secondary text-secondary-foreground',
  accent: 'bg-accent text-accent-foreground',
  success: 'bg-success text-success-foreground',
  warning: 'bg-warning text-warning-foreground',
  error: 'bg-error text-error-foreground',
  info: 'bg-info text-info-foreground',
}

const offsetX = shallowRef(0)
const isSwiping = shallowRef(false)

let startX = 0
let startY = 0
let baseOffset = 0
let horizontalLocked: boolean | null = null

const maxLeadingReveal = computed(() => leadingActions.length * 76)
const maxTrailingReveal = computed(() => trailingActions.length * 76)

function reset() {
  offsetX.value = 0
}

function triggerAction(item: SwipeActionItem) {
  impact('medium')
  item.onClick?.()
  emit('action', item.id)
  reset()
}

function onTouchStart(event: TouchEvent) {
  if (disabled) return
  const touch = event.touches[0]
  if (!touch) return
  startX = touch.clientX
  startY = touch.clientY
  baseOffset = offsetX.value
  horizontalLocked = null
  isSwiping.value = true
}

function onTouchMove(event: TouchEvent) {
  if (!isSwiping.value || disabled) return
  const touch = event.touches[0]
  if (!touch) return
  const dx = touch.clientX - startX
  const dy = touch.clientY - startY

  if (horizontalLocked === null && (Math.abs(dx) > 6 || Math.abs(dy) > 6)) {
    horizontalLocked = Math.abs(dx) >= Math.abs(dy)
  }
  if (!horizontalLocked) return

  // Normalize logical delta so positive always reveals leading, negative reveals trailing
  const logicalDelta = isRtl.value ? -dx : dx
  const rawNext = baseOffset + logicalDelta
  const minVal = -maxTrailingReveal.value
  const maxVal = maxLeadingReveal.value
  offsetX.value = Math.min(maxVal, Math.max(minVal, rawNext))
}

function onTouchEnd() {
  if (!isSwiping.value) return
  isSwiping.value = false

  if (offsetX.value >= threshold && maxLeadingReveal.value > 0) {
    offsetX.value = maxLeadingReveal.value
  } else if (offsetX.value <= -threshold && maxTrailingReveal.value > 0) {
    offsetX.value = -maxTrailingReveal.value
  } else {
    offsetX.value = 0
  }
}

const visualTranslateX = computed(() => (isRtl.value ? -offsetX.value : offsetX.value))

defineExpose({ reset })
</script>

<template>
  <div :class="['relative overflow-hidden rounded-2xl', extraClass]">
    <!-- Leading actions -->
    <div
      v-if="leadingActions.length > 0 || $slots.leading"
      class="absolute inset-y-0 start-0 flex items-stretch"
    >
      <slot name="leading" :reset="reset">
        <button
          v-for="item in leadingActions"
          :key="item.id"
          type="button"
          :class="[
            'flex min-h-11 w-[76px] flex-col items-center justify-center gap-1 px-2 text-xs font-semibold transition-opacity cursor-pointer',
            COLOR_CLASSES[item.color ?? 'primary'],
          ]"
          @click="triggerAction(item)"
        >
          <component :is="item.icon" v-if="item.icon" class="size-4" aria-hidden="true" />
          <span class="truncate max-w-full">{{ item.label }}</span>
        </button>
      </slot>
    </div>

    <!-- Trailing actions -->
    <div
      v-if="trailingActions.length > 0 || $slots.trailing"
      class="absolute inset-y-0 end-0 flex items-stretch"
    >
      <slot name="trailing" :reset="reset">
        <button
          v-for="item in trailingActions"
          :key="item.id"
          type="button"
          :class="[
            'flex min-h-11 w-[76px] flex-col items-center justify-center gap-1 px-2 text-xs font-semibold transition-opacity cursor-pointer',
            COLOR_CLASSES[item.color ?? 'error'],
          ]"
          @click="triggerAction(item)"
        >
          <component :is="item.icon" v-if="item.icon" class="size-4" aria-hidden="true" />
          <span class="truncate max-w-full">{{ item.label }}</span>
        </button>
      </slot>
    </div>

    <!-- Swipeable foreground row -->
    <div
      class="relative z-10 bg-card touch-pan-y"
      :style="{
        transform: `translateX(${visualTranslateX}px)`,
        transition: isSwiping ? 'none' : 'transform 200ms cubic-bezier(0.22, 1, 0.36, 1)',
      }"
      @touchstart.passive="onTouchStart"
      @touchmove.passive="onTouchMove"
      @touchend="onTouchEnd"
      @touchcancel="onTouchEnd"
    >
      <slot :offset="offsetX" :reset="reset" />
    </div>
  </div>
</template>
