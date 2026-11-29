<script setup lang="ts">
import { computed } from 'vue'
import {
  useHaptics,
  useVariants,
  type VariantColor,
  type VariantSize,
  type VariantStyle,
} from '../../runtime/composables'
import Spinner from './Spinner.vue'

export type ButtonColor =
  'primary' | 'secondary' | 'accent' | 'success' | 'warning' | 'error' | 'info'

const {
  color = 'primary',
  variant = 'solid',
  size = 'md',
  type = 'button',
  disabled = false,
  loading = false,
  block = false,
  iconOnly = false,
  haptic = false,
  class: extraClass,
} = defineProps<{
  color?: ButtonColor
  variant?: VariantStyle
  size?: VariantSize
  type?: 'button' | 'submit' | 'reset'
  disabled?: boolean
  loading?: boolean
  block?: boolean
  iconOnly?: boolean
  haptic?: boolean
  class?: string
}>()

const emit = defineEmits<{
  click: [event: MouseEvent]
}>()

const { impact } = useHaptics()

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
    base: 'inline-flex items-center justify-center font-medium transition-colors duration-150 select-none cursor-pointer focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring disabled:opacity-50 disabled:pointer-events-none active:scale-[0.98]',
    sizes: {
      sm: iconOnly
        ? 'min-h-11 min-w-11 sm:min-h-8 sm:min-w-8 p-0 text-xs rounded-lg'
        : 'min-h-11 sm:min-h-8 px-3 py-1.5 text-xs gap-1.5 rounded-lg',
      md: iconOnly
        ? 'min-h-11 min-w-11 p-0 text-sm rounded-xl'
        : 'min-h-11 px-4 py-2 text-sm gap-2 rounded-xl',
      lg: iconOnly
        ? 'min-h-12 min-w-12 p-0 text-base rounded-xl'
        : 'min-h-12 px-5 py-2.5 text-base gap-2.5 rounded-xl',
    },
    colors: {
      ['accent' as VariantColor]: ' ',
    },
    compoundVariants: [
      {
        color: 'accent' as VariantColor,
        variant: 'solid',
        class: 'bg-accent text-accent-foreground hover:bg-accent/90 shadow-xs',
      },
      {
        color: 'accent' as VariantColor,
        variant: 'outline',
        class: 'border border-accent text-accent hover:bg-accent/10',
      },
      {
        color: 'accent' as VariantColor,
        variant: 'ghost',
        class: 'text-accent hover:bg-accent/10',
      },
      {
        color: 'accent' as VariantColor,
        variant: 'soft',
        class: 'bg-accent/15 text-accent hover:bg-accent/25',
      },
    ],
  },
)

const isDisabled = computed(() => disabled || loading)

function onClick(event: MouseEvent) {
  if (isDisabled.value) {
    event.preventDefault()
    return
  }
  if (haptic) {
    impact('light')
  }
  emit('click', event)
}
</script>

<template>
  <button
    :type="type"
    :disabled="isDisabled"
    :aria-busy="loading || undefined"
    :class="[classes, block ? 'w-full' : '']"
    @click="onClick"
  >
    <Spinner v-if="loading" color="current" :size="size === 'lg' ? 'md' : 'sm'" />
    <slot v-else name="leading" />
    <slot />
    <slot name="trailing" />
  </button>
</template>
