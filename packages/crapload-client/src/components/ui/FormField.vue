<script lang="ts">
import type { InjectionKey, Ref } from 'vue'

export interface FormFieldContext {
  id: Readonly<Ref<string>>
  invalid: Readonly<Ref<boolean>>
  disabled: Readonly<Ref<boolean>>
  required: Readonly<Ref<boolean>>
}

export const FormFieldKey: InjectionKey<FormFieldContext> = Symbol('crapload:form-field')
</script>

<script setup lang="ts">
import { computed, provide, useId } from 'vue'
import type { VariantSize } from '../../runtime/composables'
import Label from './Label.vue'

const {
  label,
  for: htmlFor,
  hint,
  error,
  required = false,
  disabled = false,
  size = 'md',
  class: extraClass,
} = defineProps<{
  label?: string
  for?: string
  hint?: string
  error?: string
  required?: boolean
  disabled?: boolean
  size?: VariantSize
  class?: string
}>()

const autoId = useId()
const fieldId = computed(() => htmlFor ?? autoId)
const isInvalid = computed(() => Boolean(error))
const isDisabled = computed(() => disabled)
const isRequired = computed(() => required)

provide(FormFieldKey, {
  id: fieldId,
  invalid: isInvalid,
  disabled: isDisabled,
  required: isRequired,
})
</script>

<template>
  <div :class="['flex flex-col gap-1.5 w-full', extraClass]">
    <slot name="label">
      <Label v-if="label" :for="fieldId" :required="required" :disabled="disabled" :size="size">
        {{ label }}
      </Label>
    </slot>

    <slot />

    <slot v-if="error" name="error">
      <p :id="`${fieldId}-error`" role="alert" class="text-xs font-medium text-error leading-snug">
        {{ error }}
      </p>
    </slot>
    <slot v-else-if="hint || $slots.hint" name="hint">
      <p :id="`${fieldId}-hint`" class="text-xs text-muted-foreground leading-snug">
        {{ hint }}
      </p>
    </slot>
  </div>
</template>
