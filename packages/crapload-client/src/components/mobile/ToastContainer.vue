<script lang="ts">
import { readonly, shallowRef } from 'vue'
import { useHaptics } from '../../runtime/composables'
import { generateId } from '../../runtime/context'

export type ToastType = 'success' | 'error' | 'warning' | 'info'

export interface ToastAction {
  label: string
  onClick: () => void
}

export interface ToastOptions {
  id?: string
  title?: string
  description?: string
  type?: ToastType
  duration?: number
  haptic?: boolean
  action?: ToastAction
}

export interface ToastItem {
  id: string
  title?: string
  description?: string
  type: ToastType
  duration: number
  createdAt: number
  action?: ToastAction
}

const toasts = shallowRef<ToastItem[]>([])
const timers = new Map<string, ReturnType<typeof setTimeout>>()

function dismissToast(id: string) {
  const timer = timers.get(id)
  if (timer) {
    clearTimeout(timer)
    timers.delete(id)
  }
  toasts.value = toasts.value.filter((item) => item.id !== id)
}

function clearToasts() {
  for (const timer of timers.values()) {
    clearTimeout(timer)
  }
  timers.clear()
  toasts.value = []
}

function addToast(options: ToastOptions | string): string {
  const normalized: ToastOptions = typeof options === 'string' ? { title: options } : options
  const id = normalized.id ?? generateId()
  const type: ToastType = normalized.type ?? 'info'
  const duration = normalized.duration ?? 4000

  const existingTimer = timers.get(id)
  if (existingTimer) {
    clearTimeout(existingTimer)
    timers.delete(id)
  }

  const item: ToastItem = {
    id,
    title: normalized.title,
    description: normalized.description,
    type,
    duration,
    createdAt: Date.now(),
    action: normalized.action,
  }

  toasts.value = [...toasts.value.filter((t) => t.id !== id), item]

  if (
    normalized.haptic !== false &&
    (type === 'success' || type === 'warning' || type === 'error')
  ) {
    useHaptics().notify(type)
  }

  if (duration > 0) {
    const timer = setTimeout(() => {
      dismissToast(id)
    }, duration)
    timers.set(id, timer)
  }

  return id
}

export function useToast() {
  return {
    toasts: readonly(toasts),
    toast: addToast,
    show: addToast,
    success: (title: string, opts: Omit<ToastOptions, 'title' | 'type'> = {}) =>
      addToast({ ...opts, title, type: 'success' }),
    error: (title: string, opts: Omit<ToastOptions, 'title' | 'type'> = {}) =>
      addToast({ ...opts, title, type: 'error' }),
    warning: (title: string, opts: Omit<ToastOptions, 'title' | 'type'> = {}) =>
      addToast({ ...opts, title, type: 'warning' }),
    info: (title: string, opts: Omit<ToastOptions, 'title' | 'type'> = {}) =>
      addToast({ ...opts, title, type: 'info' }),
    dismiss: dismissToast,
    clear: clearToasts,
  }
}
</script>

<script setup lang="ts">
import { computed, reactive } from 'vue'
import { PhCheckCircle, PhInfo, PhWarning, PhX, PhXCircle } from '@phosphor-icons/vue'

const {
  position = 'top',
  maxVisible = 5,
  class: extraClass,
} = defineProps<{
  position?: 'top' | 'bottom'
  maxVisible?: number
  class?: string
}>()

const { toasts: allToasts, dismiss } = useToast()

const visibleToasts = computed(() => {
  const list = allToasts.value
  return list.slice(Math.max(0, list.length - maxVisible))
})

const TYPE_STYLES: Record<ToastType, string> = {
  success: 'border-success/35 bg-card text-foreground',
  error: 'border-error/35 bg-card text-foreground',
  warning: 'border-warning/35 bg-card text-foreground',
  info: 'border-info/35 bg-card text-foreground',
}

const ICON_COLORS: Record<ToastType, string> = {
  success: 'text-success',
  error: 'text-error',
  warning: 'text-warning',
  info: 'text-info',
}

function iconFor(type: ToastType) {
  switch (type) {
    case 'success':
      return PhCheckCircle
    case 'warning':
      return PhWarning
    case 'error':
      return PhXCircle
    default:
      return PhInfo
  }
}

const swipeOffsets = reactive<Record<string, number>>({})
const swipeStart = new Map<string, { x: number; y: number }>()

function onTouchStart(id: string, event: TouchEvent) {
  const touch = event.touches[0]
  if (!touch) return
  swipeStart.set(id, { x: touch.clientX, y: touch.clientY })
}

function onTouchMove(id: string, event: TouchEvent) {
  const start = swipeStart.get(id)
  const touch = event.touches[0]
  if (!start || !touch) return
  const dx = touch.clientX - start.x
  swipeOffsets[id] = dx
}

function onTouchEnd(id: string) {
  const offset = swipeOffsets[id] ?? 0
  swipeStart.delete(id)
  if (Math.abs(offset) > 80) {
    delete swipeOffsets[id]
    dismiss(id)
  } else {
    swipeOffsets[id] = 0
  }
}

function onActionClick(item: ToastItem) {
  item.action?.onClick()
  dismiss(item.id)
}
</script>

<template>
  <Teleport to="body">
    <div
      role="region"
      aria-label="Notifications"
      aria-live="polite"
      :class="[
        'pointer-events-none fixed inset-x-0 z-50 flex flex-col items-center gap-2 px-3 sm:px-4 ps-safe pe-safe',
        position === 'top' ? 'top-3 pt-safe' : 'bottom-3 pb-keyboard',
        extraClass,
      ]"
    >
      <TransitionGroup
        enter-active-class="transition duration-200 ease-out"
        enter-from-class="opacity-0 translate-y-2 scale-95"
        enter-to-class="opacity-100 translate-y-0 scale-100"
        leave-active-class="transition duration-150 ease-in"
        leave-from-class="opacity-100 scale-100"
        leave-to-class="opacity-0 scale-95"
      >
        <div
          v-for="item in visibleToasts"
          :key="item.id"
          role="status"
          :style="{
            transform: swipeOffsets[item.id] ? `translateX(${swipeOffsets[item.id]}px)` : undefined,
          }"
          :class="[
            'pointer-events-auto flex w-full max-w-md items-start gap-3 rounded-2xl border p-3.5 shadow-lg backdrop-blur-md transition-transform duration-150',
            TYPE_STYLES[item.type],
          ]"
          @touchstart.passive="onTouchStart(item.id, $event)"
          @touchmove.passive="onTouchMove(item.id, $event)"
          @touchend="onTouchEnd(item.id)"
        >
          <component
            :is="iconFor(item.type)"
            :class="['size-5 shrink-0 mt-0.5', ICON_COLORS[item.type]]"
            weight="fill"
            aria-hidden="true"
          />

          <div class="min-w-0 flex-1">
            <p v-if="item.title" class="text-sm font-semibold leading-snug text-foreground">
              {{ item.title }}
            </p>
            <p v-if="item.description" class="mt-0.5 text-xs text-muted-foreground leading-relaxed">
              {{ item.description }}
            </p>
            <button
              v-if="item.action"
              type="button"
              class="mt-2 inline-flex min-h-9 items-center rounded-lg px-2.5 text-xs font-semibold text-primary hover:bg-primary/10 transition-colors cursor-pointer"
              @click="onActionClick(item)"
            >
              {{ item.action.label }}
            </button>
          </div>

          <button
            type="button"
            class="inline-flex min-h-11 min-w-11 shrink-0 items-center justify-center rounded-xl text-muted-foreground hover:bg-muted hover:text-foreground transition-colors cursor-pointer -me-1.5 -mt-1.5"
            aria-label="Dismiss notification"
            @click="dismiss(item.id)"
          >
            <PhX class="size-4" weight="bold" aria-hidden="true" />
          </button>
        </div>
      </TransitionGroup>
    </div>
  </Teleport>
</template>
