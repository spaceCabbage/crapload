<script setup lang="ts">
import { computed, useSlots } from 'vue'
import { useKeyboardInset } from '../../runtime/composables'

const {
  sidebarCollapsed = false,
  sidebarPosition = 'start',
  hasBottomBar = false,
  maxWidth = 'full',
  class: extraClass,
} = defineProps<{
  sidebarCollapsed?: boolean
  sidebarPosition?: 'start' | 'end'
  hasBottomBar?: boolean
  maxWidth?: 'full' | 'xl' | '2xl' | '7xl'
  class?: string
}>()

const slots = useSlots()
useKeyboardInset()

const MAX_WIDTH_CLASSES = {
  full: 'max-w-none',
  xl: 'max-w-xl mx-auto',
  '2xl': 'max-w-2xl mx-auto',
  '7xl': 'max-w-7xl mx-auto',
} as const

const hasSidebar = computed(() => Boolean(slots.sidebar))
const showBottomPadding = computed(() => hasBottomBar || Boolean(slots['bottom-bar']))
</script>

<template>
  <div :class="['min-h-[100dvh] flex flex-col bg-background text-foreground', extraClass]">
    <slot name="banner" />

    <div v-if="slots['top-bar']" class="sticky top-0 z-30">
      <slot name="top-bar" />
    </div>

    <div class="flex flex-1 min-h-0">
      <aside
        v-if="hasSidebar && sidebarPosition === 'start'"
        :class="[
          'hidden md:flex flex-col shrink-0 border-e border-border bg-card/50 ps-safe transition-all duration-200',
          sidebarCollapsed ? 'w-16' : 'w-64',
        ]"
      >
        <slot name="sidebar" :collapsed="sidebarCollapsed" />
      </aside>

      <main
        :class="[
          'flex-1 min-w-0 overflow-y-auto ps-safe pe-safe',
          showBottomPadding
            ? 'pb-[calc(4.5rem+env(safe-area-inset-bottom,0px)+var(--keyboard-height,0px))] md:pb-6'
            : 'pb-keyboard',
        ]"
      >
        <div :class="['w-full h-full', MAX_WIDTH_CLASSES[maxWidth]]">
          <slot />
        </div>
      </main>

      <aside
        v-if="hasSidebar && sidebarPosition === 'end'"
        :class="[
          'hidden md:flex flex-col shrink-0 border-s border-border bg-card/50 pe-safe transition-all duration-200',
          sidebarCollapsed ? 'w-16' : 'w-64',
        ]"
      >
        <slot name="sidebar" :collapsed="sidebarCollapsed" />
      </aside>
    </div>

    <slot name="bottom-bar" />
  </div>
</template>
