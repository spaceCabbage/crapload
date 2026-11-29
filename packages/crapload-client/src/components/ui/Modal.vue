<script setup lang="ts">
import { computed, onScopeDispose, useId, watch } from 'vue'
import { PhX } from '@phosphor-icons/vue'
import { isBrowser } from '../../runtime/context'

export type ModalSize = 'sm' | 'md' | 'lg' | 'xl' | 'full'

const {
  open,
  modelValue,
  title,
  description,
  size = 'md',
  closeOnBackdrop = true,
  closeOnEscape = true,
  showClose = true,
  class: extraClass,
} = defineProps<{
  open?: boolean
  modelValue?: boolean
  title?: string
  description?: string
  size?: ModalSize
  closeOnBackdrop?: boolean
  closeOnEscape?: boolean
  showClose?: boolean
  class?: string
}>()

const emit = defineEmits<{
  'update:open': [value: boolean]
  'update:modelValue': [value: boolean]
  close: []
}>()

const titleId = useId()
const descriptionId = useId()

const isOpen = computed(() => Boolean(open ?? modelValue))

const SIZE_CLASSES: Record<ModalSize, string> = {
  sm: 'max-w-sm',
  md: 'max-w-lg',
  lg: 'max-w-2xl',
  xl: 'max-w-4xl',
  full: 'max-w-[calc(100vw-2rem)] max-h-[calc(100dvh-2rem)]',
}

let previousActiveElement: HTMLElement | null = null

function closeModal() {
  emit('update:open', false)
  emit('update:modelValue', false)
  emit('close')
}

function onKeyDown(event: KeyboardEvent) {
  if (event.key === 'Escape' && closeOnEscape && isOpen.value) {
    event.preventDefault()
    closeModal()
  }
}

function onBackdropClick() {
  if (closeOnBackdrop) {
    closeModal()
  }
}

if (isBrowser()) {
  watch(isOpen, (val) => {
    if (val) {
      previousActiveElement = document.activeElement as HTMLElement | null
      document.body.style.overflow = 'hidden'
      document.addEventListener('keydown', onKeyDown)
    } else {
      document.body.style.overflow = ''
      document.removeEventListener('keydown', onKeyDown)
      previousActiveElement?.focus?.()
      previousActiveElement = null
    }
  })

  onScopeDispose(() => {
    document.body.style.overflow = ''
    document.removeEventListener('keydown', onKeyDown)
  })
}
</script>

<template>
  <Teleport to="body">
    <Transition
      enter-active-class="transition duration-200 ease-out"
      enter-from-class="opacity-0"
      enter-to-class="opacity-100"
      leave-active-class="transition duration-150 ease-in"
      leave-from-class="opacity-100"
      leave-to-class="opacity-0"
    >
      <div
        v-if="isOpen"
        class="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/55 backdrop-blur-xs pt-safe pb-keyboard ps-safe pe-safe"
        @click.self="onBackdropClick"
      >
        <div
          role="dialog"
          aria-modal="true"
          :aria-labelledby="title || $slots.header ? titleId : undefined"
          :aria-describedby="description ? descriptionId : undefined"
          :class="[
            'relative flex w-full max-h-[90dvh] flex-col overflow-hidden rounded-2xl border border-border bg-card text-card-foreground shadow-2xl',
            SIZE_CLASSES[size],
            extraClass,
          ]"
        >
          <div
            v-if="title || description || $slots.header || showClose"
            class="flex items-start justify-between gap-3 border-b border-border px-5 py-4"
          >
            <div class="min-w-0 flex-1">
              <slot name="header">
                <h2 v-if="title" :id="titleId" class="text-base font-semibold leading-snug">
                  {{ title }}
                </h2>
                <p
                  v-if="description"
                  :id="descriptionId"
                  class="mt-1 text-sm text-muted-foreground"
                >
                  {{ description }}
                </p>
              </slot>
            </div>
            <button
              v-if="showClose"
              type="button"
              class="inline-flex min-h-11 min-w-11 shrink-0 items-center justify-center rounded-xl text-muted-foreground hover:bg-muted hover:text-foreground transition-colors cursor-pointer -me-2 -mt-2"
              aria-label="Close modal"
              @click="closeModal"
            >
              <PhX class="size-5" weight="bold" aria-hidden="true" />
            </button>
          </div>

          <div class="flex-1 overflow-y-auto px-5 py-4">
            <slot :close="closeModal" />
          </div>

          <div
            v-if="$slots.footer"
            class="flex flex-wrap items-center justify-end gap-2.5 border-t border-border bg-muted/30 px-5 py-3.5"
          >
            <slot name="footer" :close="closeModal" />
          </div>
        </div>
      </div>
    </Transition>
  </Teleport>
</template>
