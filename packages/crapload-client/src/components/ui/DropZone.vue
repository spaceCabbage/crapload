<script setup lang="ts">
import { ref } from 'vue'
import { PhFile, PhUploadSimple, PhX } from '@phosphor-icons/vue'

const {
  accept = '',
  maxSizeBytes = 5 * 1024 * 1024,
  multiple = false,
  label = 'Drop files here, paste from clipboard, or click to browse',
  hint = 'PNG, JPG, WebP, or GIF up to 5 MB',
  disabled = false,
  class: extraClass,
} = defineProps<{
  accept?: string
  maxSizeBytes?: number
  multiple?: boolean
  label?: string
  hint?: string
  disabled?: boolean
  class?: string
}>()

const emit = defineEmits<{
  files: [files: File[]]
  error: [message: string]
}>()

const inputRef = ref<HTMLInputElement | null>(null)
const isDragging = ref(false)
const selectedFiles = ref<File[]>([])

function matchesAccept(file: File): boolean {
  if (!accept.trim()) return true
  const tokens = accept
    .split(',')
    .map((s) => s.trim().toLowerCase())
    .filter(Boolean)
  if (tokens.length === 0) return true
  const mime = file.type.toLowerCase()
  const name = file.name.toLowerCase()
  return tokens.some((tok) => {
    if (tok.endsWith('/*')) {
      return mime.startsWith(tok.slice(0, -1))
    }
    if (tok.startsWith('.')) {
      return name.endsWith(tok)
    }
    return mime === tok
  })
}

function handleIncoming(list: FileList | File[] | null | undefined) {
  if (disabled || !list) return
  const arr = Array.from(list)
  const accepted: File[] = []
  for (const f of arr) {
    if (!matchesAccept(f)) {
      emit('error', `Unsupported file type: ${f.name}`)
      continue
    }
    if (f.size > maxSizeBytes) {
      const mb = (maxSizeBytes / (1024 * 1024)).toFixed(1)
      emit('error', `${f.name} exceeds ${mb} MB limit`)
      continue
    }
    accepted.push(f)
  }
  if (accepted.length === 0) return
  selectedFiles.value = multiple ? [...selectedFiles.value, ...accepted] : accepted.slice(0, 1)
  emit('files', [...selectedFiles.value])
}

function onInputChange(ev: Event) {
  const target = ev.target as HTMLInputElement
  handleIncoming(target.files)
  target.value = ''
}

function onDrop(ev: DragEvent) {
  isDragging.value = false
  handleIncoming(ev.dataTransfer?.files)
}

function onPaste(ev: ClipboardEvent) {
  const items = ev.clipboardData?.files
  if (items && items.length > 0) {
    handleIncoming(items)
  }
}

function removeFile(idx: number) {
  selectedFiles.value = selectedFiles.value.filter((_, i) => i !== idx)
  emit('files', [...selectedFiles.value])
}

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}
</script>

<template>
  <div class="space-y-2" :class="extraClass">
    <div
      role="button"
      tabindex="0"
      :aria-disabled="disabled"
      class="flex cursor-pointer flex-col items-center justify-center rounded-xl border-2 border-dashed px-4 py-6 text-center transition"
      :class="[
        isDragging
          ? 'border-primary bg-primary/10'
          : 'border-border bg-muted/30 hover:border-primary/60 hover:bg-muted/50',
        disabled ? 'cursor-not-allowed opacity-50' : '',
      ]"
      @click="!disabled && inputRef?.click()"
      @keydown.enter.prevent="!disabled && inputRef?.click()"
      @keydown.space.prevent="!disabled && inputRef?.click()"
      @dragover.prevent="isDragging = true"
      @dragleave.prevent="isDragging = false"
      @drop.prevent="onDrop"
      @paste="onPaste"
    >
      <input
        ref="inputRef"
        type="file"
        class="sr-only"
        :accept="accept"
        :multiple="multiple"
        :disabled="disabled"
        @change="onInputChange"
      />
      <PhUploadSimple class="mb-2 size-7 text-primary" weight="duotone" />
      <p class="text-sm font-medium text-foreground">{{ label }}</p>
      <p class="mt-1 text-xs text-muted-foreground">{{ hint }}</p>
    </div>

    <ul v-if="selectedFiles.length > 0" class="space-y-1.5">
      <li
        v-for="(file, idx) in selectedFiles"
        :key="`${file.name}-${idx}`"
        class="flex items-center justify-between rounded-lg border border-border bg-card px-3 py-2 text-xs"
      >
        <div class="flex min-w-0 items-center gap-2">
          <PhFile class="size-4 shrink-0 text-primary" />
          <span class="truncate font-medium">{{ file.name }}</span>
          <span class="shrink-0 text-muted-foreground">({{ formatSize(file.size) }})</span>
        </div>
        <button
          type="button"
          class="rounded p-1 text-muted-foreground hover:bg-muted hover:text-foreground"
          aria-label="Remove file"
          @click.stop="removeFile(idx)"
        >
          <PhX class="size-3.5" />
        </button>
      </li>
    </ul>
  </div>
</template>
