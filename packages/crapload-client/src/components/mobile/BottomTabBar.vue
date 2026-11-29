<script setup lang="ts">
import type { Component } from 'vue'
import { useHaptics } from '../../runtime/composables'
import { Link } from '../../runtime/navigation'

export interface BottomTabItem {
  id: string
  label: string
  href?: string
  icon?: Component
  activeIcon?: Component
  badge?: string | number
  disabled?: boolean
}

const {
  items,
  activeId,
  haptic = true,
  showLabels = true,
  fixed = true,
  hideOnDesktop = true,
  class: extraClass,
} = defineProps<{
  items: BottomTabItem[]
  activeId?: string
  haptic?: boolean
  showLabels?: boolean
  fixed?: boolean
  hideOnDesktop?: boolean
  class?: string
}>()

const emit = defineEmits<{
  select: [item: BottomTabItem]
}>()

const { impact } = useHaptics()

function isActive(item: BottomTabItem): boolean {
  return activeId === item.id
}

function onSelect(item: BottomTabItem, event: MouseEvent) {
  if (item.disabled) {
    event.preventDefault()
    return
  }
  if (haptic) {
    impact('light')
  }
  emit('select', item)
}
</script>

<template>
  <nav
    aria-label="Primary navigation"
    :class="[
      'w-full border-t border-border/80 bg-background/85 backdrop-blur-lg supports-[backdrop-filter]:bg-background/75 pb-safe ps-safe pe-safe',
      fixed ? 'fixed inset-x-0 bottom-0 z-40' : 'relative',
      hideOnDesktop ? 'md:hidden' : '',
      extraClass,
    ]"
  >
    <div class="flex min-h-14 items-stretch justify-around px-1">
      <template v-for="item in items" :key="item.id">
        <Link
          v-if="item.href && !item.disabled"
          :href="item.href"
          :aria-current="isActive(item) ? 'page' : undefined"
          :class="[
            'relative flex flex-1 min-h-11 min-w-11 flex-col items-center justify-center gap-0.5 px-2 py-1.5 text-[11px] font-medium transition-colors select-none rounded-xl',
            isActive(item) ? 'text-primary' : 'text-muted-foreground hover:text-foreground',
          ]"
          @click="onSelect(item, $event)"
        >
          <span
            v-if="isActive(item)"
            class="absolute top-0.5 h-0.5 w-6 rounded-full bg-primary"
            aria-hidden="true"
          />
          <span class="relative inline-flex items-center justify-center">
            <component
              :is="isActive(item) && item.activeIcon ? item.activeIcon : item.icon"
              v-if="item.icon || item.activeIcon"
              class="size-5"
              :weight="isActive(item) ? 'fill' : 'regular'"
              aria-hidden="true"
            />
            <span
              v-if="item.badge !== undefined && item.badge !== '' && item.badge !== 0"
              class="absolute -top-1.5 -end-2.5 inline-flex min-w-4 h-4 items-center justify-center rounded-full bg-error px-1 text-[10px] font-bold leading-none text-error-foreground"
            >
              {{ item.badge }}
            </span>
          </span>
          <span v-if="showLabels" class="truncate max-w-full">{{ item.label }}</span>
        </Link>

        <button
          v-else
          type="button"
          :disabled="item.disabled"
          :aria-current="isActive(item) ? 'page' : undefined"
          :class="[
            'relative flex flex-1 min-h-11 min-w-11 flex-col items-center justify-center gap-0.5 px-2 py-1.5 text-[11px] font-medium transition-colors select-none rounded-xl cursor-pointer disabled:opacity-40 disabled:pointer-events-none',
            isActive(item) ? 'text-primary' : 'text-muted-foreground hover:text-foreground',
          ]"
          @click="onSelect(item, $event)"
        >
          <span
            v-if="isActive(item)"
            class="absolute top-0.5 h-0.5 w-6 rounded-full bg-primary"
            aria-hidden="true"
          />
          <span class="relative inline-flex items-center justify-center">
            <component
              :is="isActive(item) && item.activeIcon ? item.activeIcon : item.icon"
              v-if="item.icon || item.activeIcon"
              class="size-5"
              :weight="isActive(item) ? 'fill' : 'regular'"
              aria-hidden="true"
            />
            <span
              v-if="item.badge !== undefined && item.badge !== '' && item.badge !== 0"
              class="absolute -top-1.5 -end-2.5 inline-flex min-w-4 h-4 items-center justify-center rounded-full bg-error px-1 text-[10px] font-bold leading-none text-error-foreground"
            >
              {{ item.badge }}
            </span>
          </span>
          <span v-if="showLabels" class="truncate max-w-full">{{ item.label }}</span>
        </button>
      </template>
    </div>
  </nav>
</template>
