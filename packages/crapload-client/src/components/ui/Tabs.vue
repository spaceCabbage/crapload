<script setup lang="ts">
import type { Component } from 'vue'

export interface TabItem {
  value: string
  label: string
  badge?: string | number
  icon?: Component
  disabled?: boolean
}

const modelValue = defineModel<string>({ required: true })

const {
  items,
  variant = 'underline',
  class: extraClass = '',
} = defineProps<{
  items: TabItem[]
  variant?: 'underline' | 'pills'
  class?: string
}>()
</script>

<template>
  <div :class="['flex flex-col gap-4', extraClass]">
    <div
      role="tablist"
      :class="[
        'flex flex-wrap items-center gap-1.5',
        variant === 'underline' ? 'border-b border-border pb-0' : 'rounded-xl bg-muted/70 p-1',
      ]"
    >
      <button
        v-for="tab in items"
        :key="tab.value"
        type="button"
        role="tab"
        :aria-selected="modelValue === tab.value"
        :disabled="tab.disabled"
        :class="[
          'inline-flex items-center gap-2 text-sm font-medium transition-all focus-visible:outline-none disabled:opacity-45',
          variant === 'underline'
            ? [
                '-mb-px border-b-2 px-3.5 py-2.5',
                modelValue === tab.value
                  ? 'border-primary text-primary'
                  : 'border-transparent text-muted-foreground hover:text-foreground',
              ]
            : [
                'rounded-lg px-3 py-1.5',
                modelValue === tab.value
                  ? 'bg-card text-foreground shadow-xs'
                  : 'text-muted-foreground hover:text-foreground',
              ],
        ]"
        @click="!tab.disabled && (modelValue = tab.value)"
      >
        <component :is="tab.icon" v-if="tab.icon" class="size-4 shrink-0" />
        <span>{{ tab.label }}</span>
        <span
          v-if="tab.badge !== undefined"
          class="rounded-full bg-primary/15 px-1.5 py-0.5 text-[11px] font-semibold text-primary"
        >
          {{ tab.badge }}
        </span>
      </button>
    </div>

    <div>
      <slot :active="modelValue" />
    </div>
  </div>
</template>
