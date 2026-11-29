<script lang="ts">
import type { InjectionKey, Ref } from 'vue'
import type { VariantSize } from '../../runtime/composables'

export type RadioColor =
  'primary' | 'secondary' | 'accent' | 'success' | 'warning' | 'error' | 'info'

export interface RadioGroupContext {
  modelValue: Readonly<Ref<string | number | null>>
  name: Readonly<Ref<string>>
  color: Readonly<Ref<RadioColor>>
  size: Readonly<Ref<VariantSize>>
  disabled: Readonly<Ref<boolean>>
  select: (value: string | number) => void
}

export const RadioGroupKey: InjectionKey<RadioGroupContext> = Symbol('crapload:radio-group')
</script>

<script setup lang="ts">
import { computed, provide, useId } from 'vue'

const model = defineModel<string | number | null>({ default: null })

const {
  name,
  label,
  orientation = 'vertical',
  color = 'primary',
  size = 'md',
  disabled = false,
  class: extraClass,
} = defineProps<{
  name?: string
  label?: string
  orientation?: 'vertical' | 'horizontal'
  color?: RadioColor
  size?: VariantSize
  disabled?: boolean
  class?: string
}>()

const autoName = useId()
const resolvedName = computed(() => name ?? `radio-${autoName}`)
const resolvedColor = computed(() => color)
const resolvedSize = computed(() => size)
const resolvedDisabled = computed(() => disabled)

provide(RadioGroupKey, {
  modelValue: model,
  name: resolvedName,
  color: resolvedColor,
  size: resolvedSize,
  disabled: resolvedDisabled,
  select: (val) => {
    if (!disabled) {
      model.value = val
    }
  },
})
</script>

<template>
  <div
    role="radiogroup"
    :aria-label="label"
    :aria-orientation="orientation"
    :class="[
      'flex gap-2',
      orientation === 'horizontal' ? 'flex-row flex-wrap items-center gap-4' : 'flex-col',
      extraClass,
    ]"
  >
    <slot />
  </div>
</template>
