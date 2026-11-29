<script setup lang="ts">
const {
  variant = 'text',
  width,
  height,
  lines = 1,
  animated = true,
  class: extraClass,
} = defineProps<{
  variant?: 'text' | 'circle' | 'rect' | 'card'
  width?: string
  height?: string
  lines?: number
  animated?: boolean
  class?: string
}>()
</script>

<template>
  <div
    v-if="variant === 'card'"
    aria-hidden="true"
    :class="['rounded-2xl border border-border bg-card p-4 space-y-3', extraClass]"
  >
    <div class="flex items-center gap-3">
      <div :class="['size-10 rounded-full bg-muted shrink-0', animated ? 'animate-pulse' : '']" />
      <div class="flex-1 space-y-2">
        <div :class="['h-3.5 w-2/5 rounded-md bg-muted', animated ? 'animate-pulse' : '']" />
        <div :class="['h-3 w-3/5 rounded-md bg-muted', animated ? 'animate-pulse' : '']" />
      </div>
    </div>
    <div :class="['h-20 w-full rounded-xl bg-muted', animated ? 'animate-pulse' : '']" />
  </div>

  <div
    v-else-if="variant === 'text' && lines > 1"
    aria-hidden="true"
    :class="['flex flex-col gap-2 w-full', extraClass]"
  >
    <div
      v-for="idx in lines"
      :key="idx"
      :class="[
        'h-3.5 rounded-md bg-muted',
        animated ? 'animate-pulse' : '',
        idx === lines ? 'w-3/4' : 'w-full',
      ]"
    />
  </div>

  <div
    v-else
    aria-hidden="true"
    :style="{ width, height }"
    :class="[
      'bg-muted',
      animated ? 'animate-pulse' : '',
      variant === 'circle'
        ? 'rounded-full size-10'
        : variant === 'rect'
          ? 'rounded-xl h-24 w-full'
          : 'rounded-md h-4 w-full',
      extraClass,
    ]"
  />
</template>
