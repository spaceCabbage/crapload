<script setup lang="ts">
import {
  computed,
  nextTick,
  onScopeDispose,
  shallowRef,
  useTemplateRef,
  watch,
  type Component,
} from 'vue'
import { PhMagnifyingGlass, PhX } from '@phosphor-icons/vue'
import { isBrowser } from '../../runtime/context'
import { router } from '../../runtime/navigation'

export interface CommandPaletteItem {
  id: string
  title: string
  subtitle?: string
  group?: string
  icon?: Component
  shortcut?: string
  keywords?: string[]
  href?: string
  disabled?: boolean
  action?: () => void
}

const {
  open,
  modelValue,
  items = [],
  placeholder = 'Search commands...',
  emptyText = 'No matching commands.',
  shortcut = true,
  class: extraClass,
} = defineProps<{
  open?: boolean
  modelValue?: boolean
  items: CommandPaletteItem[]
  placeholder?: string
  emptyText?: string
  shortcut?: boolean
  class?: string
}>()

const emit = defineEmits<{
  'update:open': [value: boolean]
  'update:modelValue': [value: boolean]
  select: [item: CommandPaletteItem]
  close: []
}>()

const query = shallowRef('')
const activeIndex = shallowRef(0)
const inputRef = useTemplateRef<HTMLInputElement>('searchInput')

const isOpen = computed(() => Boolean(open ?? modelValue))

const filteredItems = computed(() => {
  const q = query.value.trim().toLowerCase()
  if (!q) return items
  return items.filter((item) => {
    const haystack = [item.title, item.subtitle, item.group, ...(item.keywords ?? [])]
      .filter(Boolean)
      .join(' ')
      .toLowerCase()
    return haystack.includes(q)
  })
})

const groupedSections = computed(() => {
  const groups = new Map<string, CommandPaletteItem[]>()
  for (const item of filteredItems.value) {
    const groupName = item.group ?? 'Actions'
    const bucket = groups.get(groupName) ?? []
    bucket.push(item)
    groups.set(groupName, bucket)
  }
  return Array.from(groups.entries())
})

function setOpen(next: boolean) {
  emit('update:open', next)
  emit('update:modelValue', next)
  if (!next) emit('close')
}

function selectItem(item: CommandPaletteItem) {
  if (item.disabled) return
  emit('select', item)
  item.action?.()
  if (item.href) {
    void router.visit(item.href)
  }
  setOpen(false)
}

function flatIndexOf(item: CommandPaletteItem): number {
  return filteredItems.value.findIndex((entry) => entry.id === item.id)
}

function onGlobalKeyDown(event: KeyboardEvent) {
  if (shortcut && (event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
    event.preventDefault()
    setOpen(!isOpen.value)
    return
  }
  if (!isOpen.value) return

  if (event.key === 'Escape') {
    event.preventDefault()
    setOpen(false)
  } else if (event.key === 'ArrowDown') {
    event.preventDefault()
    if (filteredItems.value.length > 0) {
      activeIndex.value = (activeIndex.value + 1) % filteredItems.value.length
    }
  } else if (event.key === 'ArrowUp') {
    event.preventDefault()
    if (filteredItems.value.length > 0) {
      activeIndex.value =
        (activeIndex.value - 1 + filteredItems.value.length) % filteredItems.value.length
    }
  } else if (event.key === 'Enter') {
    const selected = filteredItems.value[activeIndex.value]
    if (selected && !selected.disabled) {
      event.preventDefault()
      selectItem(selected)
    }
  }
}

watch(filteredItems, () => {
  activeIndex.value = 0
})

watch(isOpen, (val) => {
  if (val) {
    query.value = ''
    activeIndex.value = 0
    void nextTick(() => inputRef.value?.focus())
  }
})

if (isBrowser()) {
  document.addEventListener('keydown', onGlobalKeyDown)
  onScopeDispose(() => {
    document.removeEventListener('keydown', onGlobalKeyDown)
  })
}
</script>

<template>
  <Teleport to="body">
    <Transition
      enter-active-class="transition duration-150 ease-out"
      enter-from-class="opacity-0"
      enter-to-class="opacity-100"
      leave-active-class="transition duration-100 ease-in"
      leave-from-class="opacity-100"
      leave-to-class="opacity-0"
    >
      <div
        v-if="isOpen"
        class="fixed inset-0 z-50 flex items-end sm:items-start justify-center bg-black/55 backdrop-blur-xs sm:pt-[14vh] sm:px-4 pt-safe pb-keyboard ps-safe pe-safe"
        @click.self="setOpen(false)"
      >
        <div
          role="dialog"
          aria-modal="true"
          aria-label="Command palette"
          :class="[
            'flex w-full sm:max-w-xl max-h-[85dvh] sm:max-h-[70dvh] flex-col overflow-hidden rounded-t-3xl sm:rounded-2xl border border-border bg-popover text-popover-foreground shadow-2xl',
            extraClass,
          ]"
        >
          <div class="flex items-center gap-2.5 border-b border-border px-4 py-2.5">
            <PhMagnifyingGlass class="size-5 shrink-0 text-muted-foreground" aria-hidden="true" />
            <input
              ref="searchInput"
              v-model="query"
              type="search"
              :placeholder="placeholder"
              class="w-full min-h-11 bg-transparent text-sm text-foreground placeholder:text-muted-foreground focus:outline-none"
            />
            <button
              type="button"
              class="inline-flex min-h-11 min-w-11 shrink-0 items-center justify-center rounded-xl text-muted-foreground hover:bg-muted hover:text-foreground transition-colors cursor-pointer -me-2"
              aria-label="Close command palette"
              @click="setOpen(false)"
            >
              <PhX class="size-4" weight="bold" aria-hidden="true" />
            </button>
          </div>

          <div class="flex-1 overflow-y-auto p-2">
            <div
              v-if="filteredItems.length === 0"
              class="py-10 text-center text-sm text-muted-foreground"
            >
              {{ emptyText }}
            </div>

            <div v-else class="space-y-3">
              <div v-for="[groupName, groupItems] in groupedSections" :key="groupName">
                <div
                  class="px-3 py-1 text-[11px] font-semibold uppercase tracking-wider text-muted-foreground"
                >
                  {{ groupName }}
                </div>
                <div class="space-y-0.5">
                  <button
                    v-for="item in groupItems"
                    :key="item.id"
                    type="button"
                    :disabled="item.disabled"
                    :class="[
                      'flex w-full min-h-11 items-center gap-3 rounded-xl px-3 py-2 text-start text-sm transition-colors cursor-pointer disabled:opacity-40 disabled:pointer-events-none',
                      flatIndexOf(item) === activeIndex
                        ? 'bg-primary/12 text-primary font-medium'
                        : 'text-foreground hover:bg-muted',
                    ]"
                    @mouseenter="activeIndex = flatIndexOf(item)"
                    @click="selectItem(item)"
                  >
                    <component
                      :is="item.icon"
                      v-if="item.icon"
                      class="size-4 shrink-0 opacity-80"
                      aria-hidden="true"
                    />
                    <span class="min-w-0 flex-1">
                      <span class="block truncate">{{ item.title }}</span>
                      <span
                        v-if="item.subtitle"
                        class="block truncate text-xs text-muted-foreground"
                      >
                        {{ item.subtitle }}
                      </span>
                    </span>
                    <kbd
                      v-if="item.shortcut"
                      class="hidden sm:inline-flex items-center rounded-md border border-border bg-muted px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground"
                    >
                      {{ item.shortcut }}
                    </kbd>
                  </button>
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>
    </Transition>
  </Teleport>
</template>
