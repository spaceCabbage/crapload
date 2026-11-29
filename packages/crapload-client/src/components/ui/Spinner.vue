<script setup lang="ts">
import { computed } from 'vue'
import { PhSpinnerGap } from '@phosphor-icons/vue'
import { useVariants, type VariantColor, type VariantSize } from '../../runtime/composables'

export type SpinnerColor =
  'primary' | 'secondary' | 'accent' | 'success' | 'warning' | 'error' | 'info' | 'current'

const {
  color = 'primary',
  size = 'md',
  label = 'Loading...',
  class: extraClass,
} = defineProps<{
  color?: SpinnerColor
  size?: VariantSize | 'xs'
  label?: string
  class?: string
}>()

const COLOR_MAP: Record<SpinnerColor, string> = {
  primary: 'text-primary',
  secondary: 'text-secondary-foreground',
  accent: 'text-accent',
  success: 'text-success',
  warning: 'text-warning',
  error: 'text-error',
  info: 'text-info',
  current: 'text-current',
}

const SIZE_MAP: Record<VariantSize | 'xs', string> = {
  xs: 'size-3.5',
  sm: 'size-4',
  md: 'size-5',
  lg: 'size-7',
}

const { classes } = useVariants(
  () => ({
    color: (color === 'error'
      ? 'danger'
      : color === 'accent' || color === 'current'
        ? 'primary'
        : color) as VariantColor,
    variant: 'ghost',
    size: size === 'xs' ? 'sm' : size,
    class: extraClass,
  }),
  {
    base: 'inline-flex items-center justify-center shrink-0',
    colors: {
      primary: COLOR_MAP[color],
      secondary: COLOR_MAP.secondary,
      success: COLOR_MAP.success,
      warning: COLOR_MAP.warning,
      danger: COLOR_MAP.error,
      info: COLOR_MAP.info,
    },
    sizes: {
      sm: SIZE_MAP[size],
      md: SIZE_MAP.md,
      lg: SIZE_MAP.lg,
    },
  },
)

const iconSizeClass = computed(() => SIZE_MAP[size])
</script>

<template>
  <span role="status" :aria-label="label" :class="[classes, COLOR_MAP[color]]">
    <PhSpinnerGap :class="['animate-spin', iconSizeClass]" weight="bold" aria-hidden="true" />
    <span class="sr-only">{{ label }}</span>
  </span>
</template>
