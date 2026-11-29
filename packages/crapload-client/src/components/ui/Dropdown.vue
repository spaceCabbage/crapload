<script lang="ts">
import type { InjectionKey } from 'vue'

export interface DropdownContext {
  close: () => void
  closeOnSelect: boolean
}

export const DropdownKey: InjectionKey<DropdownContext> = Symbol('crapload:dropdown')
</script>

<script setup lang="ts">
import { computed, onScopeDispose, provide, shallowRef, useId, useTemplateRef, watch } from 'vue'
import { isBrowser } from '../../runtime/context'

const {
  align = 'start',
  placement = 'bottom',
  disabled = false,
  closeOnSelect = true,
  class: extraClass,
} = defineProps<{
  align?: 'start' | 'end'
  placement?: 'bottom' | 'top'
  disabled?: boolean
  closeOnSelect?: boolean
  class?: string
}>()

const emit = defineEmits<{
  open: []
  close: []
}>()

const isOpen = shallowRef(false)
const rootRef = useTemplateRef<HTMLElement>('root')
const menuRef = useTemplateRef<HTMLElement>('menu')
const menuId = useId()

function open() {
  if (disabled || isOpen.value) return
  isOpen.value = true
  emit('open')
}

function close() {
  if (!isOpen.value) return
  isOpen.value = false
  emit('close')
}

function toggle() {
  if (isOpen.value) close()
  else open()
}

provide(DropdownKey, {
  close,
  closeOnSelect,
})

function onDocumentPointerDown(event: PointerEvent) {
  const target = event.target as Node | null
  if (rootRef.value && target && !rootRef.value.contains(target)) {
    close()
  }
}

function onKeyDown(event: KeyboardEvent) {
  if (!isOpen.value) return
  if (event.key === 'Escape') {
    event.preventDefault()
    close()
    return
  }
  if (
    event.key === 'ArrowDown' ||
    event.key === 'ArrowUp' ||
    event.key === 'Home' ||
    event.key === 'End'
  ) {
    const items = Array.from(
      menuRef.value?.querySelectorAll<HTMLElement>('[role="menuitem"]:not([disabled])') ?? [],
    )
    if (items.length === 0) return
    event.preventDefault()
    const currentIndex = items.indexOf(document.activeElement as HTMLElement)
    let nextIndex = 0
    if (event.key === 'ArrowDown') {
      nextIndex = currentIndex < items.length - 1 ? currentIndex + 1 : 0
    } else if (event.key === 'ArrowUp') {
      nextIndex = currentIndex > 0 ? currentIndex - 1 : items.length - 1
    } else if (event.key === 'End') {
      nextIndex = items.length - 1
    }
    items[nextIndex]?.focus()
  }
}

if (isBrowser()) {
  watch(isOpen, (val) => {
    if (val) {
      document.addEventListener('pointerdown', onDocumentPointerDown)
      document.addEventListener('keydown', onKeyDown)
    } else {
      document.removeEventListener('pointerdown', onDocumentPointerDown)
      document.removeEventListener('keydown', onKeyDown)
    }
  })

  onScopeDispose(() => {
    document.removeEventListener('pointerdown', onDocumentPointerDown)
    document.removeEventListener('keydown', onKeyDown)
  })
}

const positionClasses = computed(() => [
  placement === 'top' ? 'bottom-full mb-2' : 'top-full mt-2',
  align === 'end' ? 'end-0' : 'start-0',
])
</script>

<template>
  <div ref="root" :class="['relative inline-block text-start', extraClass]">
    <div :aria-expanded="isOpen" :aria-controls="menuId" aria-haspopup="menu" @click="toggle">
      <slot name="trigger" :open="isOpen" :toggle="toggle" :close="close" />
    </div>

    <Transition
      enter-active-class="transition duration-150 ease-out"
      enter-from-class="opacity-0 scale-95"
      enter-to-class="opacity-100 scale-100"
      leave-active-class="transition duration-100 ease-in"
      leave-from-class="opacity-100 scale-100"
      leave-to-class="opacity-0 scale-95"
    >
      <div
        v-if="isOpen"
        :id="menuId"
        ref="menu"
        role="menu"
        :class="[
          'absolute z-50 min-w-48 max-w-xs rounded-2xl border border-border bg-popover p-1.5 text-popover-foreground shadow-lg focus:outline-none',
          positionClasses,
        ]"
      >
        <slot :close="close" />
      </div>
    </Transition>
  </div>
</template>
