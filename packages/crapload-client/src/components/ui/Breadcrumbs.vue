<script setup lang="ts">
import { PhCaretRight } from '@phosphor-icons/vue'

export interface BreadcrumbItem {
  label: string
  href?: string
}

const { items } = defineProps<{
  items: BreadcrumbItem[]
}>()
</script>

<template>
  <nav
    aria-label="Breadcrumb"
    class="flex flex-wrap items-center gap-1.5 text-sm text-muted-foreground"
  >
    <template v-for="(item, idx) in items" :key="item.label">
      <a
        v-if="item.href && idx < items.length - 1"
        :href="item.href"
        class="transition-colors hover:text-foreground"
      >
        {{ item.label }}
      </a>
      <span
        v-else
        :class="idx === items.length - 1 ? 'font-medium text-foreground' : ''"
        :aria-current="idx === items.length - 1 ? 'page' : undefined"
      >
        {{ item.label }}
      </span>
      <PhCaretRight
        v-if="idx < items.length - 1"
        class="size-3.5 shrink-0 text-muted-foreground/70"
      />
    </template>
  </nav>
</template>
