<script setup lang="ts">
import { computed } from 'vue'
import type { VariantSize } from '../../runtime/composables'

const {
  for: htmlFor,
  required = false,
  disabled = false,
  size = 'md',
  class: extraClass,
} = defineProps<{
  for?: string
  required?: boolean
  disabled?: boolean
  size?: VariantSize
  class?: string
}>()

const SIZE_CLASSES: Record<VariantSize, string> = {
  sm: 'text-xs',
  md: 'text-sm',
  lg: 'text-base',
}

const labelClass = computed(() => [
  'inline-flex items-center font-medium text-foreground select-none leading-snug',
  SIZE_CLASSES[size],
  disabled ? 'opacity-50 cursor-not-allowed' : 'cursor-pointer',
  extraClass,
])
</script>

<template>
  <label :for="htmlFor" :class="labelClass">
    <slot />
    <span v-if="required" class="ms-1 text-error" aria-hidden="true">*</span>
  </label>
</template>
