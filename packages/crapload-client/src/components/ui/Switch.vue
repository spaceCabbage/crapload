<script setup lang="ts">
import { computed, useId } from 'vue'
import {
  useHaptics,
  useVariants,
  type VariantColor,
  type VariantSize,
} from '../../runtime/composables'

export type SwitchColor =
  'primary' | 'secondary' | 'accent' | 'success' | 'warning' | 'error' | 'info'

const model = defineModel<boolean>({ default: false })

const {
  label,
  description,
  disabled = false,
  color = 'primary',
  size = 'md',
  haptic = true,
  id,
  name,
  class: extraClass,
} = defineProps<{
  label?: string
  description?: string
  disabled?: boolean
  color?: SwitchColor
  size?: VariantSize
  haptic?: boolean
  id?: string
  name?: string
  class?: string
}>()

const autoId = useId()
const resolvedId = computed(() => id ?? autoId)
const { impact } = useHaptics()

const TRACK_ACTIVE_COLORS: Record<SwitchColor, string> = {
  primary: 'bg-primary',
  secondary: 'bg-secondary-foreground',
  accent: 'bg-accent',
  success: 'bg-success',
  warning: 'bg-warning',
  error: 'bg-error',
  info: 'bg-info',
}

const TRACK_SIZES: Record<VariantSize, string> = {
  sm: 'h-5 w-9',
  md: 'h-6 w-11',
  lg: 'h-7 w-13',
}

const THUMB_SIZES: Record<VariantSize, string> = {
  sm: 'size-4',
  md: 'size-5',
  lg: 'size-6',
}

const THUMB_TRANSLATE: Record<VariantSize, string> = {
  sm: 'translate-x-4 rtl:-translate-x-4',
  md: 'translate-x-5 rtl:-translate-x-5',
  lg: 'translate-x-6 rtl:-translate-x-6',
}

const { classes } = useVariants(
  () => ({
    color: (color === 'error' ? 'danger' : color === 'accent' ? 'primary' : color) as VariantColor,
    variant: 'solid',
    size,
  }),
  {
    base: 'relative inline-flex shrink-0 items-center rounded-full p-0.5 transition-colors duration-200 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring',
    colors: {
      primary: '',
      secondary: '',
      success: '',
      warning: '',
      danger: '',
      info: '',
    },
    sizes: TRACK_SIZES,
  },
)

function toggle() {
  if (disabled) return
  model.value = !model.value
  if (haptic) impact('light')
}
</script>

<template>
  <div
    :class="[
      'inline-flex min-h-11 items-center gap-3 select-none',
      disabled ? 'opacity-50 cursor-not-allowed' : 'cursor-pointer',
      extraClass,
    ]"
    @click="toggle"
  >
    <button
      :id="resolvedId"
      type="button"
      role="switch"
      :name="name"
      :aria-checked="model"
      :aria-label="label"
      :disabled="disabled"
      :class="[classes, model ? TRACK_ACTIVE_COLORS[color] : 'bg-input']"
      @click.stop="toggle"
    >
      <span
        :class="[
          'pointer-events-none inline-block rounded-full bg-white shadow-sm transition-transform duration-200',
          THUMB_SIZES[size],
          model ? THUMB_TRANSLATE[size] : 'translate-x-0',
        ]"
      />
    </button>

    <div v-if="label || description || $slots.default" class="flex flex-col">
      <span v-if="label || $slots.default" class="text-sm font-medium text-foreground leading-snug">
        <slot>{{ label }}</slot>
      </span>
      <span v-if="description" class="text-xs text-muted-foreground leading-snug">
        {{ description }}
      </span>
    </div>
  </div>
</template>
