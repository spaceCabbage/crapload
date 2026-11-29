<script setup lang="ts">
import { computed } from 'vue'
import {
  useVariants,
  type VariantColor,
  type VariantSize,
  type VariantStyle,
} from '../../runtime/composables'

export type BadgeColor =
  'primary' | 'secondary' | 'accent' | 'success' | 'warning' | 'error' | 'info'

const {
  color = 'primary',
  variant = 'soft',
  size = 'md',
  dot = false,
  pill = true,
  class: extraClass,
} = defineProps<{
  color?: BadgeColor
  variant?: VariantStyle
  size?: VariantSize
  dot?: boolean
  pill?: boolean
  class?: string
}>()

const mappedColor = computed<VariantColor>(() => {
  if (color === 'error') return 'danger'
  if (color === 'accent') return 'accent' as VariantColor
  return color
})

const { classes } = useVariants(
  () => ({
    color: mappedColor.value,
    variant,
    size,
    class: extraClass,
  }),
  {
    base: 'inline-flex items-center font-medium leading-none whitespace-nowrap transition-colors',
    sizes: {
      sm: 'px-2 py-0.5 text-[11px] gap-1',
      md: 'px-2.5 py-1 text-xs gap-1.5',
      lg: 'px-3 py-1.5 text-sm gap-2',
    },
    colors: {
      ['accent' as VariantColor]: ' ',
    },
    compoundVariants: [
      {
        color: 'accent' as VariantColor,
        variant: 'solid',
        class: 'bg-accent text-accent-foreground',
      },
      {
        color: 'accent' as VariantColor,
        variant: 'outline',
        class: 'border border-accent text-accent',
      },
      {
        color: 'accent' as VariantColor,
        variant: 'ghost',
        class: 'text-accent',
      },
      {
        color: 'accent' as VariantColor,
        variant: 'soft',
        class: 'bg-accent/15 text-accent',
      },
    ],
  },
)
</script>

<template>
  <span :class="[classes, pill ? 'rounded-full' : 'rounded-md']">
    <span v-if="dot" class="size-1.5 rounded-full bg-current shrink-0" aria-hidden="true" />
    <slot name="leading" />
    <slot />
    <slot name="trailing" />
  </span>
</template>
