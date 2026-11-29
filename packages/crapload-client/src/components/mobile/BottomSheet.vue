<script setup lang="ts">
import { computed, onScopeDispose, shallowRef, useId, watch } from 'vue'
import { PhX } from '@phosphor-icons/vue'
import { useHaptics } from '../../runtime/composables'
import { isBrowser } from '../../runtime/context'

const {
  open,
  modelValue,
  title,
  description,
  dismissible = true,
  showHandle = true,
  showClose = false,
  maxHeight = '90dvh',
  class: extraClass,
} = defineProps<{
  open?: boolean
  modelValue?: boolean
  title?: string
  description?: string
  dismissible?: boolean
  showHandle?: boolean
  showClose?: boolean
  maxHeight?: string
  class?: string
}>()

const emit = defineEmits<{
  'update:open': [value: boolean]
  'update:modelValue': [value: boolean]
  close: []
}>()

const titleId = useId()
const { impact } = useHaptics()

const isOpen = computed(() => Boolean(open ?? modelValue))
const dragOffset = shallowRef(0)
const isDragging = shallowRef(false)

let startY = 0
let startTime = 0

function closeSheet() {
  if (!dismissible) return
  dragOffset.value = 0
  isDragging.value = false
  emit('update:open', false)
  emit('update:modelValue', false)
  emit('close')
}

function onTouchStart(event: TouchEvent) {
  if (!dismissible) return
  const touch = event.touches[0]
  if (!touch) return
  startY = touch.clientY
  startTime = Date.now()
  isDragging.value = true
}

function onTouchMove(event: TouchEvent) {
  if (!isDragging.value || !dismissible) return
  const touch = event.touches[0]
  if (!touch) return
  const delta = touch.clientY - startY
  if (delta > 0) {
    dragOffset.value = delta
  } else {
    // Subtle upward resistance
    dragOffset.value = Math.max(-20, delta * 0.2)
  }
}

function onTouchEnd() {
  if (!isDragging.value) return
  const elapsed = Math.max(1, Date.now() - startTime)
  const velocity = dragOffset.value / elapsed
  isDragging.value = false

  if (dismissible && (dragOffset.value > 100 || (dragOffset.value > 36 && velocity > 0.45))) {
    impact('light')
    closeSheet()
  } else {
    dragOffset.value = 0
  }
}

function onKeyDown(event: KeyboardEvent) {
  if (event.key === 'Escape' && dismissible && isOpen.value) {
    event.preventDefault()
    closeSheet()
  }
}

if (isBrowser()) {
  watch(isOpen, (val) => {
    if (val) {
      dragOffset.value = 0
      document.body.style.overflow = 'hidden'
      document.addEventListener('keydown', onKeyDown)
    } else {
      document.body.style.overflow = ''
      document.removeEventListener('keydown', onKeyDown)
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
        class="fixed inset-0 z-50 flex items-end justify-center bg-black/50 backdrop-blur-xs"
        @click.self="closeSheet"
      >
        <div
          role="dialog"
          aria-modal="true"
          :aria-labelledby="title || $slots.header ? titleId : undefined"
          :style="{
            maxHeight,
            transform: `translateY(${dragOffset}px)`,
            transition: isDragging ? 'none' : 'transform 200ms cubic-bezier(0.22, 1, 0.36, 1)',
          }"
          :class="[
            'flex w-full max-w-2xl flex-col overflow-hidden rounded-t-3xl border-t border-x border-border bg-card text-card-foreground shadow-2xl pb-keyboard ps-safe pe-safe',
            extraClass,
          ]"
        >
          <div
            class="touch-none select-none pt-2.5 pb-1"
            @touchstart.passive="onTouchStart"
            @touchmove.passive="onTouchMove"
            @touchend="onTouchEnd"
            @touchcancel="onTouchEnd"
          >
            <div
              v-if="showHandle"
              class="mx-auto mb-2 h-1.5 w-10 rounded-full bg-muted-foreground/30"
            />

            <div
              v-if="title || description || $slots.header || showClose"
              class="flex items-start justify-between gap-3 px-5 pb-3 border-b border-border/70"
            >
              <div class="min-w-0 flex-1">
                <slot name="header">
                  <h2 v-if="title" :id="titleId" class="text-base font-semibold leading-snug">
                    {{ title }}
                  </h2>
                  <p v-if="description" class="mt-0.5 text-xs text-muted-foreground">
                    {{ description }}
                  </p>
                </slot>
              </div>
              <button
                v-if="showClose && dismissible"
                type="button"
                class="inline-flex min-h-11 min-w-11 shrink-0 items-center justify-center rounded-xl text-muted-foreground hover:bg-muted hover:text-foreground transition-colors cursor-pointer -me-2 -mt-1.5"
                aria-label="Close sheet"
                @click="closeSheet"
              >
                <PhX class="size-5" weight="bold" aria-hidden="true" />
              </button>
            </div>
          </div>

          <div class="flex-1 overflow-y-auto px-5 py-4">
            <slot :close="closeSheet" />
          </div>

          <div
            v-if="$slots.footer"
            class="flex flex-wrap items-center justify-end gap-2.5 border-t border-border/70 bg-muted/25 px-5 py-3.5"
          >
            <slot name="footer" :close="closeSheet" />
          </div>
        </div>
      </div>
    </Transition>
  </Teleport>
</template>
