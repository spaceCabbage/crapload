<script setup lang="ts" generic="T extends Record<string, any>">
import { computed, ref } from 'vue'
import { PhCaretDown, PhCaretUp, PhMagnifyingGlass } from '@phosphor-icons/vue'

export interface DataTableColumn {
  key: string
  label: string
  sortable?: boolean
  align?: 'start' | 'center' | 'end'
  class?: string
}

const {
  columns,
  rows,
  rowKey = 'id',
  searchable = false,
  searchPlaceholder = 'Filter rows...',
  emptyText = 'No records found.',
  loading = false,
} = defineProps<{
  columns: DataTableColumn[]
  rows: T[]
  rowKey?: string
  searchable?: boolean
  searchPlaceholder?: string
  emptyText?: string
  loading?: boolean
}>()

const emit = defineEmits<{
  'row-click': [row: T]
}>()

const searchQuery = ref('')
const sortKey = ref<string>('')
const sortAsc = ref(true)

function toggleSort(col: DataTableColumn) {
  if (!col.sortable) return
  if (sortKey.value === col.key) {
    sortAsc.value = !sortAsc.value
  } else {
    sortKey.value = col.key
    sortAsc.value = true
  }
}

const filteredRows = computed<T[]>(() => {
  const q = searchQuery.value.trim().toLowerCase()
  let out = rows
  if (q) {
    out = out.filter((r) =>
      columns.some((c) =>
        String(r[c.key] ?? '')
          .toLowerCase()
          .includes(q),
      ),
    )
  }
  if (sortKey.value) {
    const key = sortKey.value
    const dir = sortAsc.value ? 1 : -1
    out = [...out].sort((a, b) => {
      const av = String(a[key] ?? '')
      const bv = String(b[key] ?? '')
      return av.localeCompare(bv, undefined, { numeric: true }) * dir
    })
  }
  return out
})
</script>

<template>
  <div class="overflow-hidden rounded-2xl border border-border bg-card shadow-xs">
    <div
      v-if="searchable || $slots.toolbar"
      class="flex flex-wrap items-center justify-between gap-3 border-b border-border px-4 py-3"
    >
      <div v-if="searchable" class="relative w-full max-w-xs">
        <PhMagnifyingGlass
          class="pointer-events-none absolute start-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground"
        />
        <input
          v-model="searchQuery"
          type="search"
          :placeholder="searchPlaceholder"
          class="w-full rounded-xl border border-border bg-background py-1.5 pe-3 ps-9 text-sm text-foreground placeholder:text-muted-foreground focus:border-primary focus:outline-none"
        />
      </div>
      <slot name="toolbar" />
    </div>

    <div class="overflow-x-auto">
      <table class="w-full border-collapse text-start text-sm">
        <thead
          class="bg-muted/60 text-xs font-semibold uppercase tracking-wider text-muted-foreground"
        >
          <tr>
            <th
              v-for="col in columns"
              :key="col.key"
              :class="[
                'border-b border-border px-4 py-3 text-start whitespace-nowrap',
                col.sortable ? 'cursor-pointer select-none hover:text-foreground' : '',
                col.align === 'end' ? 'text-end' : col.align === 'center' ? 'text-center' : '',
                col.class,
              ]"
              @click="toggleSort(col)"
            >
              <span class="inline-flex items-center gap-1">
                {{ col.label }}
                <template v-if="col.sortable && sortKey === col.key">
                  <PhCaretUp v-if="sortAsc" class="size-3.5 text-primary" />
                  <PhCaretDown v-else class="size-3.5 text-primary" />
                </template>
              </span>
            </th>
          </tr>
        </thead>

        <tbody class="divide-y divide-border/70">
          <tr v-if="loading">
            <td :colspan="columns.length" class="px-4 py-8 text-center text-muted-foreground">
              Loading records...
            </td>
          </tr>
          <tr v-else-if="filteredRows.length === 0">
            <td :colspan="columns.length" class="px-4 py-8 text-center text-muted-foreground">
              <slot name="empty">{{ emptyText }}</slot>
            </td>
          </tr>
          <tr
            v-for="(row, idx) in filteredRows"
            v-else
            :key="String(row[rowKey] ?? idx)"
            class="transition-colors hover:bg-muted/40"
            @click="emit('row-click', row)"
          >
            <td
              v-for="col in columns"
              :key="col.key"
              :class="[
                'px-4 py-3 text-foreground',
                col.align === 'end' ? 'text-end' : col.align === 'center' ? 'text-center' : '',
                col.class,
              ]"
            >
              <slot :name="`cell-${col.key}`" :row="row" :value="row[col.key]">
                {{ row[col.key] ?? '—' }}
              </slot>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>
</template>
