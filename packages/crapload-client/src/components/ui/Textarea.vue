<script setup lang="ts">
import { computed, inject, nextTick, useId, useTemplateRef, watch } from 'vue'
import { useVariants, type VariantColor, type VariantSize } from '../../runtime/composables'
import { FormFieldKey } from './FormField.vue'

export type TextareaColor =
  'primary' | 'secondary' | 'accent' | 'success' | 'warning' | 'error' | 'info'

const model = defineModel<string>({ default: '' })

const {
  placeholder,
  disabled,
  readonly = false,
  invalid,
  required,
  rows = 3,
  autoResize = false,
  maxLength,
  showCount = false,
  size = 'md',
  color = 'primary',
  id,
  name,
  class: extraClass,
} = defineProps<{
  placeholder?: string
  disabled?: boolean
  readonly?: boolean
  invalid?: boolean
  required?: boolean
  rows?: number
  autoResize?: boolean
  maxLength?: number
  showCount?: boolean
  size?: VariantSize
  color?: TextareaColor
  id?: string
  name?: string
  class?: string
}>()

const emit = defineEmits<{
  focus: [event: FocusEvent]
  blur: [event: FocusEvent]
}>()

const fieldCtx = inject(FormFieldKey, undefined)
const autoId = useId()
const textareaRef = useTemplateRef<HTMLTextAreaElement>('textarea')

const resolvedId = computed(() => id ?? fieldCtx?.id.value ?? autoId)
const isInvalid = computed(() => invalid ?? fieldCtx?.invalid.value ?? false)
const isDisabled = computed(() => disabled ?? fieldCtx?.disabled.value ?? false)
const isRequired = computed(() => required ?? fieldCtx?.required.value ?? false)

const FOCUS_CLASSES: Record<TextareaColor, string> = {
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
    base: 'w-full bg-background text-foreground border border-input placeholder:text-muted-foreground transition-colors duration-150 focus:outline-none disabled:opacity-50 disabled:cursor-not-allowed disabled:bg-muted/40',
    colors: {
      primary: 'border-input',
      secondary: 'border-input',
      success: 'border-input',
      warning: 'border-input',
      danger: 'border-input',
      info: 'border-input',
    },
    sizes: {
      sm: 'px-3 py-2 text-xs rounded-lg',
      md: 'px-3.5 py-2.5 text-sm rounded-xl',
      lg: 'px-4 py-3 text-base rounded-xl',
    },
  },
)

function adjustHeight() {
  if (!autoResize || !textareaRef.value) return
  const el = textareaRef.value
  el.style.height = 'auto'
  el.style.height = `${el.scrollHeight}px`
}

watch(
  () => model.value,
  () => {
    if (autoResize) {
      void nextTick(adjustHeight)
    }
  },
  { immediate: true },
)
</script>

<template>
  <div class="w-full">
    <textarea
      :id="resolvedId"
      ref="textarea"
      v-model="model"
      :name="name"
      :rows="rows"
      :maxlength="maxLength"
      :placeholder="placeholder"
      :disabled="isDisabled"
      :readonly="readonly"
      :required="isRequired"
      :aria-invalid="isInvalid || undefined"
      :aria-describedby="isInvalid && fieldCtx ? `${resolvedId}-error` : undefined"
      :class="[
        classes,
        autoResize ? 'resize-none overflow-hidden' : 'resize-y',
        isInvalid
          ? 'border-error focus:border-error focus:ring-2 focus:ring-error/20'
          : FOCUS_CLASSES[color],
      ]"
      @input="adjustHeight"
      @focus="emit('focus', $event)"
      @blur="emit('blur', $event)"
    />
    <div
      v-if="showCount"
      class="mt-1 flex justify-end text-[11px] tabular-nums text-muted-foreground"
    >
      {{ model.length }}<span v-if="maxLength !== undefined"> / {{ maxLength }}</span>
    </div>
  </div>
</template>
