<script setup lang="ts">
import { computed, inject, useId } from 'vue'
import {
  useHaptics,
  useVariants,
  type VariantColor,
  type VariantSize,
} from '../../runtime/composables'
import { RadioGroupKey, type RadioColor } from './RadioGroup.vue'

const model = defineModel<string | number | null>({ default: null })

const {
  value,
  label,
  description,
  disabled,
  color,
  size,
  haptic = false,
  id,
  name,
  class: extraClass,
} = defineProps<{
  value: string | number
  label?: string
  description?: string
  disabled?: boolean
  color?: RadioColor
  size?: VariantSize
  haptic?: boolean
  id?: string
  name?: string
  class?: string
}>()

const groupCtx = inject(RadioGroupKey, undefined)
const autoId = useId()
const { impact } = useHaptics()

const resolvedId = computed(() => id ?? autoId)
const resolvedName = computed(() => name ?? groupCtx?.name.value)
const resolvedColor = computed<RadioColor>(() => color ?? groupCtx?.color.value ?? 'primary')
const resolvedSize = computed<VariantSize>(() => size ?? groupCtx?.size.value ?? 'md')
const isDisabled = computed(() => disabled ?? groupCtx?.disabled.value ?? false)

const isChecked = computed(() => {
  const current = groupCtx ? groupCtx.modelValue.value : model.value
  return current === value
})

const RING_ACTIVE_COLORS: Record<RadioColor, string> = {
  primary: 'border-primary text-primary',
  secondary: 'border-secondary-foreground text-secondary-foreground',
  accent: 'border-accent text-accent',
  success: 'border-success text-success',
  warning: 'border-warning text-warning',
  error: 'border-error text-error',
  info: 'border-info text-info',
}

const OUTER_SIZES: Record<VariantSize, string> = {
  sm: 'size-4',
  md: 'size-5',
  lg: 'size-6',
}

const DOT_SIZES: Record<VariantSize, string> = {
  sm: 'size-2',
  md: 'size-2.5',
  lg: 'size-3',
}

const { classes } = useVariants(
  () => ({
    color: (resolvedColor.value === 'error'
      ? 'danger'
      : resolvedColor.value === 'accent'
        ? 'primary'
        : resolvedColor.value) as VariantColor,
    variant: 'outline',
    size: resolvedSize.value,
  }),
  {
    base: 'inline-flex shrink-0 items-center justify-center rounded-full border-2 bg-background transition-colors duration-150',
    colors: {
      primary: '',
      secondary: '',
      success: '',
      warning: '',
      danger: '',
      info: '',
    },
    sizes: OUTER_SIZES,
  },
)

function onChange() {
  if (isDisabled.value) return
  if (groupCtx) {
    groupCtx.select(value)
  } else {
    model.value = value
  }
  if (haptic) impact('light')
}
</script>

<template>
  <label
    :for="resolvedId"
    :class="[
      'inline-flex min-h-11 items-center gap-3 select-none',
      isDisabled ? 'opacity-50 cursor-not-allowed' : 'cursor-pointer',
      extraClass,
    ]"
  >
    <span class="relative inline-flex items-center justify-center shrink-0">
      <input
        :id="resolvedId"
        type="radio"
        :name="resolvedName"
        :value="value"
        :checked="isChecked"
        :disabled="isDisabled"
        class="peer sr-only"
        @change="onChange"
      />
      <span
        :class="[
          classes,
          isChecked ? RING_ACTIVE_COLORS[resolvedColor] : 'border-input',
          'peer-focus-visible:outline-2 peer-focus-visible:outline-offset-2 peer-focus-visible:outline-ring',
        ]"
      >
        <span
          v-if="isChecked"
          :class="['rounded-full bg-current transition-transform', DOT_SIZES[resolvedSize]]"
        />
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
