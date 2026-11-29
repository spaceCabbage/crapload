<script setup lang="ts">
import { PhCaretLeft, PhCaretRight } from '@phosphor-icons/vue'

const {
  page = 1,
  totalPages = 1,
  hasNext = false,
  hasPrev = false,
  totalItems,
  mode = 'offset',
} = defineProps<{
  page?: number
  totalPages?: number
  hasNext?: boolean
  hasPrev?: boolean
  totalItems?: number
  mode?: 'offset' | 'cursor'
}>()

const emit = defineEmits<{
  prev: []
  next: []
  'update:page': [page: number]
}>()

function goPrev() {
  if (mode === 'cursor') {
    if (hasPrev) emit('prev')
    return
  }
  if (page > 1) {
    emit('prev')
    emit('update:page', page - 1)
  }
}

function goNext() {
  if (mode === 'cursor') {
    if (hasNext) emit('next')
    return
  }
  if (page < totalPages || hasNext) {
    emit('next')
    emit('update:page', page + 1)
  }
}
</script>

<template>
  <nav
    aria-label="Pagination"
    class="flex flex-wrap items-center justify-between gap-3 py-2 text-sm text-muted-foreground"
  >
    <div>
      <template v-if="mode === 'cursor'">Cursor page</template>
      <template v-else>
        Page <strong class="text-foreground">{{ page }}</strong> of
        <strong class="text-foreground">{{ Math.max(1, totalPages) }}</strong>
        <span v-if="totalItems !== undefined" class="ms-1">({{ totalItems }} total)</span>
      </template>
    </div>

    <div class="flex items-center gap-2">
      <button
        type="button"
        :disabled="mode === 'cursor' ? !hasPrev : page <= 1"
        class="inline-flex items-center gap-1 rounded-xl border border-border bg-card px-3 py-1.5 font-medium text-foreground hover:bg-muted disabled:pointer-events-none disabled:opacity-40"
        @click="goPrev"
      >
        <PhCaretLeft class="size-4" />
        <span>Previous</span>
      </button>
      <button
        type="button"
        :disabled="mode === 'cursor' ? !hasNext : page >= totalPages && !hasNext"
        class="inline-flex items-center gap-1 rounded-xl border border-border bg-card px-3 py-1.5 font-medium text-foreground hover:bg-muted disabled:pointer-events-none disabled:opacity-40"
        @click="goNext"
      >
        <span>Next</span>
        <PhCaretRight class="size-4" />
      </button>
    </div>
  </nav>
</template>
