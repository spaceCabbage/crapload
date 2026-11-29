<script setup lang="ts">
import type { Component } from 'vue'
import { PhTrendDown, PhTrendUp } from '@phosphor-icons/vue'

const {
  label,
  value,
  hint = '',
  delta = '',
  trend = 'neutral',
  icon,
} = defineProps<{
  label: string
  value: string | number
  hint?: string
  delta?: string
  trend?: 'up' | 'down' | 'neutral'
  icon?: Component
}>()
</script>

<template>
  <div class="rounded-2xl border border-border bg-card p-5 shadow-xs">
    <div class="flex items-start justify-between gap-3">
      <span class="text-xs font-semibold uppercase tracking-wider text-muted-foreground">
        {{ label }}
      </span>
      <div
        v-if="icon"
        class="flex size-8 items-center justify-center rounded-xl bg-primary/10 text-primary"
      >
        <component :is="icon" class="size-4" weight="duotone" />
      </div>
    </div>

    <div class="mt-3 flex items-baseline justify-between gap-2">
      <span class="text-2xl font-bold tracking-tight text-foreground">{{ value }}</span>
      <span
        v-if="delta"
        :class="[
          'inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-medium',
          trend === 'up'
            ? 'bg-emerald-500/15 text-emerald-500'
            : trend === 'down'
              ? 'bg-rose-500/15 text-rose-500'
              : 'bg-muted text-muted-foreground',
        ]"
      >
        <PhTrendUp v-if="trend === 'up'" class="size-3.5" />
        <PhTrendDown v-else-if="trend === 'down'" class="size-3.5" />
        <span>{{ delta }}</span>
      </span>
    </div>

    <p v-if="hint" class="mt-1.5 text-xs text-muted-foreground">{{ hint }}</p>
  </div>
</template>
