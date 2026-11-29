<script setup lang="ts">
import { computed, inject, type Component } from 'vue'
import { Link } from '../../runtime/navigation'
import { DropdownKey } from './Dropdown.vue'

const {
  disabled = false,
  destructive = false,
  icon,
  href,
  class: extraClass,
} = defineProps<{
  disabled?: boolean
  destructive?: boolean
  icon?: Component
  href?: string
  class?: string
}>()

const emit = defineEmits<{
  select: [event: MouseEvent]
}>()

const dropdownCtx = inject(DropdownKey, undefined)

const itemClasses = computed(() => [
  'flex w-full min-h-11 items-center gap-2.5 rounded-xl px-3 py-2 text-start text-sm font-medium transition-colors duration-150 focus:outline-none focus-visible:bg-muted',
  disabled
    ? 'opacity-50 pointer-events-none'
    : destructive
      ? 'text-error hover:bg-error/10 cursor-pointer'
      : 'text-foreground hover:bg-muted cursor-pointer',
  extraClass,
])

function onSelect(event: MouseEvent) {
  if (disabled) {
    event.preventDefault()
    return
  }
  emit('select', event)
  if (dropdownCtx?.closeOnSelect) {
    dropdownCtx.close()
  }
}
</script>

<template>
  <Link
    v-if="href && !disabled"
    :href="href"
    role="menuitem"
    :class="itemClasses"
    @click="onSelect"
  >
    <slot name="leading">
      <component :is="icon" v-if="icon" class="size-4 shrink-0 opacity-80" aria-hidden="true" />
    </slot>
    <span class="flex-1 truncate">
      <slot />
    </span>
    <slot name="trailing" />
  </Link>

  <button
    v-else
    type="button"
    role="menuitem"
    :disabled="disabled"
    :class="itemClasses"
    @click="onSelect"
  >
    <slot name="leading">
      <component :is="icon" v-if="icon" class="size-4 shrink-0 opacity-80" aria-hidden="true" />
    </slot>
    <span class="flex-1 truncate">
      <slot />
    </span>
    <slot name="trailing" />
  </button>
</template>
