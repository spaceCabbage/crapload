<script setup lang="ts">
import { computed } from 'vue'
import { useVariants, type VariantColor, type VariantSize } from '../../runtime/composables'

export type ProgressColor =
  'primary' | 'secondary' | 'accent' | 'success' | 'warning' | 'error' | 'info'

const {
  value = 0,
  max = 100,
  indeterminate = false,
  color = 'primary',
  size = 'md',
  showValue = false,
  label,
  class: extraClass,
} = defineProps<{
  value?: number
  max?: number
  indeterminate?: boolean
  color?: ProgressColor
  size?: VariantSize
  showValue?: boolean
  label?: string
  class?: string
}>()

const COLOR_BAR_CLASSES: Record<ProgressColor, string> = {
  primary: 'bg-primary',
  secondary: 'bg-secondary-foreground',
  accent: 'bg-accent',
  success: 'bg-success',
  warning: 'bg-warning',
  error: 'bg-error',
  info: 'bg-info',
}

const SIZE_TRACK_CLASSES: Record<VariantSize, string> = {
  sm: 'h-1.5',
  md: 'h-2.5',
  lg: 'h-3.5',
}

const { classes } = useVariants(
  () => ({
    color: (color === 'error' ? 'danger' : color === 'accent' ? 'primary' : color) as VariantColor,
    variant: 'soft',
    size,
    class: extraClass,
  }),
  {
    base: 'w-full overflow-hidden rounded-full bg-muted',
    colors: {
      primary: 'bg-muted',
      secondary: 'bg-muted',
      success: 'bg-muted',
      warning: 'bg-muted',
      danger: 'bg-muted',
      info: 'bg-muted',
    },
    sizes: SIZE_TRACK_CLASSES,
  },
)

const percentage = computed(() => {
  if (max <= 0) return 0
  return Math.min(100, Math.max(0, Math.round((value / max) * 100)))
})
</script>

<template>
  <div class="w-full">
    <div
      v-if="label || showValue"
      class="mb-1.5 flex items-center justify-between text-xs font-medium text-foreground"
    >
      <span v-if="label">{{ label }}</span>
      <span v-if="showValue && !indeterminate" class="ms-auto tabular-nums text-muted-foreground">
        {{ percentage }}%
      </span>
    </div>
    <div
      role="progressbar"
      :aria-label="label"
      :aria-valuemin="0"
      :aria-valuemax="max"
      :aria-valuenow="indeterminate ? undefined : value"
      :class="classes"
    >
      <div
        :class="[
          'h-full rounded-full transition-all duration-300 ease-out',
          COLOR_BAR_CLASSES[color],
          indeterminate ? 'w-2/5 animate-pulse' : '',
        ]"
        :style="indeterminate ? undefined : { width: `${percentage}%` }"
      />
    </div>
  </div>
</template>
