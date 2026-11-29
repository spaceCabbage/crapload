<script setup lang="ts">
import type { Component } from 'vue'
import { PhTray } from '@phosphor-icons/vue'

const {
  title = 'Nothing here yet',
  description = '',
  icon,
} = defineProps<{
  title?: string
  description?: string
  icon?: Component
}>()
</script>

<template>
  <div
    class="flex flex-col items-center justify-center rounded-2xl border border-dashed border-border bg-muted/35 px-6 py-12 text-center"
  >
    <div
      class="mb-4 flex size-12 items-center justify-center rounded-2xl bg-primary/10 text-primary"
    >
      <component :is="icon || PhTray" class="size-6" weight="duotone" />
    </div>
    <h3 class="text-base font-semibold text-foreground">{{ title }}</h3>
    <p v-if="description" class="mt-1.5 max-w-md text-sm text-muted-foreground">
      {{ description }}
    </p>
    <div v-if="$slots.action" class="mt-5">
      <slot name="action" />
    </div>
  </div>
</template>
