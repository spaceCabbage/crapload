<script setup lang="ts">
import { computed, useId } from 'vue'
import { PhCheck, PhMinus } from '@phosphor-icons/vue'
import {
  useHaptics,
  useVariants,
  type VariantColor,
  type VariantSize,
} from '../../runtime/composables'

export type CheckboxColor =
  'primary' | 'secondary' | 'accent' | 'success' | 'warning' | 'error' | 'info'

const model = defineModel<boolean>({ default: false })

const {
  label,
  description,
  disabled = false,
  indeterminate = false,
  invalid = false,
  color = 'primary',
  size = 'md',
  haptic = false,
  id,
  name,
  value,
  class: extraClass,
} = defineProps<{
  label?: string
  description?: string
  disabled?: boolean
  indeterminate?: boolean
  invalid?: boolean
  color?: CheckboxColor
  size?: VariantSize
  haptic?: boolean
  id?: string
  name?: string
  value?: string
  class?: string
}>()

const autoId = useId()
const resolvedId = computed(() => id ?? autoId)
const { impact } = useHaptics()

const CHECKED_COLORS: Record<CheckboxColor, string> = {
  primary: 'bg-primary border-primary text-primary-foreground',
  secondary: 'bg-secondary-foreground border-secondary-foreground text-background',
  accent: 'bg-accent border-accent text-accent-foreground',
  success: 'bg-success border-success text-success-foreground',
  warning: 'bg-warning border-warning text-warning-foreground',
  error: 'bg-error border-error text-error-foreground',
  info: 'bg-info border-info text-info-foreground',
}

const BOX_SIZES: Record<VariantSize, string> = {
  sm: 'size-4 rounded',
  md: 'size-5 rounded-md',
  lg: 'size-6 rounded-lg',
}

const ICON_SIZES: Record<VariantSize, string> = {
  sm: 'size-3',
  md: 'size-3.5',
  lg: 'size-4',
}

const { classes } = useVariants(
  () => ({
    color: (color === 'error' ? 'danger' : color === 'accent' ? 'primary' : color) as VariantColor,
    variant: 'solid',
    size,
  }),
  {
    base: 'inline-flex shrink-0 items-center justify-center border transition-colors duration-150',
    colors: {
      primary: '',
      secondary: '',
      success: '',
      warning: '',
      danger: '',
      info: '',
    },
    sizes: BOX_SIZES,
  },
)

const isActive = computed(() => model.value || indeterminate)

function onChange(event: Event) {
  const checked = (event.target as HTMLInputElement).checked
  model.value = checked
  if (haptic) impact('light')
}
</script>

<template>
  <label
    :for="resolvedId"
    :class="[
      'inline-flex min-h-11 items-center gap-3 select-none',
      disabled ? 'opacity-50 cursor-not-allowed' : 'cursor-pointer',
      extraClass,
    ]"
  >
    <span class="relative inline-flex items-center justify-center shrink-0">
      <input
        :id="resolvedId"
        type="checkbox"
        :name="name"
        :value="value"
        :checked="model"
        :disabled="disabled"
        :indeterminate="indeterminate"
        :aria-invalid="invalid || undefined"
        class="peer sr-only"
        @change="onChange"
      />
      <span
        :class="[
          classes,
          isActive
            ? CHECKED_COLORS[color]
            : invalid
              ? 'border-error bg-background'
              : 'border-input bg-background',
          'peer-focus-visible:outline-2 peer-focus-visible:outline-offset-2 peer-focus-visible:outline-ring',
        ]"
      >
        <PhMinus v-if="indeterminate" :class="ICON_SIZES[size]" weight="bold" aria-hidden="true" />
        <PhCheck v-else-if="model" :class="ICON_SIZES[size]" weight="bold" aria-hidden="true" />
      </span>
    </span>

    <span v-if="label || description || $slots.default" class="flex flex-col">
      <span v-if="label || $slots.default" class="text-sm font-medium text-foreground leading-snug">
        <slot>{{ label }}</slot>
      </span>
      <span v-if="description" class="text-xs text-muted-foreground leading-snug">
        {{ description }}
      </span>
    </span>
  </label>
</template>
