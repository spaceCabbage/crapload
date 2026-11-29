<script setup lang="ts">
import { computed, inject, useId } from 'vue'
import { PhCaretUpDown } from '@phosphor-icons/vue'
import { useVariants, type VariantColor, type VariantSize } from '../../runtime/composables'
import { FormFieldKey } from './FormField.vue'

export interface SelectOption {
  label: string
  value: string | number
  disabled?: boolean
}

export type SelectColor =
  'primary' | 'secondary' | 'accent' | 'success' | 'warning' | 'error' | 'info'

const model = defineModel<string | number | null>({ default: null })

const {
  options = [],
  placeholder,
  disabled,
  invalid,
  required,
  size = 'md',
  color = 'primary',
  id,
  name,
  class: extraClass,
} = defineProps<{
  options?: SelectOption[]
  placeholder?: string
  disabled?: boolean
  invalid?: boolean
  required?: boolean
  size?: VariantSize
  color?: SelectColor
  id?: string
  name?: string
  class?: string
}>()

const fieldCtx = inject(FormFieldKey, undefined)
const autoId = useId()

const resolvedId = computed(() => id ?? fieldCtx?.id.value ?? autoId)
const isInvalid = computed(() => invalid ?? fieldCtx?.invalid.value ?? false)
const isDisabled = computed(() => disabled ?? fieldCtx?.disabled.value ?? false)
const isRequired = computed(() => required ?? fieldCtx?.required.value ?? false)

const FOCUS_CLASSES: Record<SelectColor, string> = {
  primary: 'focus:border-primary focus:ring-2 focus:ring-primary/20',
  secondary: 'focus:border-secondary-foreground focus:ring-2 focus:ring-secondary/30',
  accent: 'focus:border-accent focus:ring-2 focus:ring-accent/20',
  success: 'focus:border-success focus:ring-2 focus:ring-success/20',
  warning: 'focus:border-warning focus:ring-2 focus:ring-warning/20',
  error: 'focus:border-error focus:ring-2 focus:ring-error/20',
  info: 'focus:border-info focus:ring-2 focus:ring-info/20',
}

const { classes } = useVariants(
  () => ({
    color: (color === 'error' ? 'danger' : color === 'accent' ? 'primary' : color) as VariantColor,
    variant: 'outline',
    size,
    class: extraClass,
  }),
  {
    base: 'w-full appearance-none bg-background text-foreground border border-input transition-colors duration-150 focus:outline-none disabled:opacity-50 disabled:cursor-not-allowed disabled:bg-muted/40 cursor-pointer',
    colors: {
      primary: 'border-input',
      secondary: 'border-input',
      success: 'border-input',
      warning: 'border-input',
      danger: 'border-input',
      info: 'border-input',
    },
    sizes: {
      sm: 'min-h-11 sm:min-h-9 ps-3 pe-9 text-xs rounded-lg',
      md: 'min-h-11 ps-3.5 pe-10 text-sm rounded-xl',
      lg: 'min-h-12 ps-4 pe-11 text-base rounded-xl',
    },
  },
)

function onChange(event: Event) {
  const target = event.target as HTMLSelectElement
  const raw = target.value
  const matched = options.find((opt) => String(opt.value) === raw)
  model.value = matched ? matched.value : raw === '' ? null : raw
}
</script>

<template>
  <div class="relative w-full">
    <select
      :id="resolvedId"
      :name="name"
      :value="model === null ? '' : String(model)"
      :disabled="isDisabled"
      :required="isRequired"
      :aria-invalid="isInvalid || undefined"
      :aria-describedby="isInvalid && fieldCtx ? `${resolvedId}-error` : undefined"
      :class="[
        classes,
        isInvalid
          ? 'border-error focus:border-error focus:ring-2 focus:ring-error/20'
          : FOCUS_CLASSES[color],
        model === null || model === '' ? 'text-muted-foreground' : '',
      ]"
      @change="onChange"
    >
      <option v-if="placeholder" value="" disabled>{{ placeholder }}</option>
      <option
        v-for="opt in options"
        :key="String(opt.value)"
        :value="String(opt.value)"
        :disabled="opt.disabled"
      >
        {{ opt.label }}
      </option>
      <slot />
    </select>

    <PhCaretUpDown
      class="pointer-events-none absolute top-1/2 end-3 -translate-y-1/2 size-4 text-muted-foreground"
      aria-hidden="true"
    />
  </div>
</template>
