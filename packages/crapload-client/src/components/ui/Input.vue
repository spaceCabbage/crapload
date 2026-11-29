<script setup lang="ts">
import { computed, inject, useId, useSlots } from 'vue'
import { PhX } from '@phosphor-icons/vue'
import { useVariants, type VariantColor, type VariantSize } from '../../runtime/composables'
import { FormFieldKey } from './FormField.vue'

export type InputColor =
  'primary' | 'secondary' | 'accent' | 'success' | 'warning' | 'error' | 'info'

const model = defineModel<string | number>({ default: '' })

const {
  type = 'text',
  placeholder,
  disabled,
  readonly = false,
  invalid,
  required,
  size = 'md',
  color = 'primary',
  clearable = false,
  id,
  name,
  autocomplete,
  inputmode,
  class: extraClass,
} = defineProps<{
  type?: string
  placeholder?: string
  disabled?: boolean
  readonly?: boolean
  invalid?: boolean
  required?: boolean
  size?: VariantSize
  color?: InputColor
  clearable?: boolean
  id?: string
  name?: string
  autocomplete?: string
  inputmode?: 'none' | 'text' | 'tel' | 'url' | 'email' | 'numeric' | 'decimal' | 'search'
  class?: string
}>()

const emit = defineEmits<{
  focus: [event: FocusEvent]
  blur: [event: FocusEvent]
  clear: []
}>()

const slots = useSlots()
const fieldCtx = inject(FormFieldKey, undefined)
const autoId = useId()

const resolvedId = computed(() => id ?? fieldCtx?.id.value ?? autoId)
const isInvalid = computed(() => invalid ?? fieldCtx?.invalid.value ?? false)
const isDisabled = computed(() => disabled ?? fieldCtx?.disabled.value ?? false)
const isRequired = computed(() => required ?? fieldCtx?.required.value ?? false)

const FOCUS_RING_COLORS: Record<InputColor, string> = {
  primary: 'focus-within:border-primary focus-within:ring-2 focus-within:ring-primary/20',
  secondary:
    'focus-within:border-secondary-foreground focus-within:ring-2 focus-within:ring-secondary/30',
  accent: 'focus-within:border-accent focus-within:ring-2 focus-within:ring-accent/20',
  success: 'focus-within:border-success focus-within:ring-2 focus-within:ring-success/20',
  warning: 'focus-within:border-warning focus-within:ring-2 focus-within:ring-warning/20',
  error: 'focus-within:border-error focus-within:ring-2 focus-within:ring-error/20',
  info: 'focus-within:border-info focus-within:ring-2 focus-within:ring-info/20',
}

const { classes } = useVariants(
  () => ({
    color: (color === 'error' ? 'danger' : color === 'accent' ? 'primary' : color) as VariantColor,
    variant: 'outline',
    size,
    class: extraClass,
  }),
  {
    base: 'flex w-full items-center bg-background text-foreground border transition-colors duration-150',
    colors: {
      primary: 'border-input',
      secondary: 'border-input',
      success: 'border-input',
      warning: 'border-input',
      danger: 'border-input',
      info: 'border-input',
    },
    sizes: {
      sm: 'min-h-11 sm:min-h-9 px-3 text-xs rounded-lg gap-2',
      md: 'min-h-11 px-3.5 text-sm rounded-xl gap-2',
      lg: 'min-h-12 px-4 text-base rounded-xl gap-2.5',
    },
  },
)

const hasValue = computed(
  () => model.value !== '' && model.value !== null && model.value !== undefined,
)
const showClear = computed(() => clearable && hasValue.value && !isDisabled.value && !readonly)

function clearInput() {
  model.value = ''
  emit('clear')
}
</script>

<template>
  <div
    :class="[
      classes,
      isInvalid
        ? 'border-error focus-within:border-error focus-within:ring-2 focus-within:ring-error/20'
        : FOCUS_RING_COLORS[color],
      isDisabled ? 'opacity-50 cursor-not-allowed bg-muted/40' : '',
    ]"
  >
    <span v-if="slots.leading" class="inline-flex shrink-0 items-center text-muted-foreground">
      <slot name="leading" />
    </span>

    <input
      :id="resolvedId"
      v-model="model"
      :type="type"
      :name="name"
      :placeholder="placeholder"
      :disabled="isDisabled"
      :readonly="readonly"
      :required="isRequired"
      :autocomplete="autocomplete"
      :inputmode="inputmode"
      :aria-invalid="isInvalid || undefined"
      :aria-describedby="isInvalid && fieldCtx ? `${resolvedId}-error` : undefined"
      class="w-full min-w-0 flex-1 bg-transparent py-2 text-inherit placeholder:text-muted-foreground focus:outline-none disabled:cursor-not-allowed"
      @focus="emit('focus', $event)"
      @blur="emit('blur', $event)"
    />

    <button
      v-if="showClear"
      type="button"
      class="inline-flex size-7 shrink-0 items-center justify-center rounded-md text-muted-foreground hover:text-foreground hover:bg-muted transition-colors cursor-pointer"
      aria-label="Clear input"
      @click="clearInput"
    >
      <PhX class="size-3.5" weight="bold" aria-hidden="true" />
    </button>

    <span v-if="slots.trailing" class="inline-flex shrink-0 items-center text-muted-foreground">
      <slot name="trailing" />
    </span>
  </div>
</template>
