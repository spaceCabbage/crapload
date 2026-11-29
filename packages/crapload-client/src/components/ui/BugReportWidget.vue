<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { PhBug, PhPaperPlaneRight } from '@phosphor-icons/vue'
import { isBrowser } from '../../runtime/context'
import Alert from './Alert.vue'
import Badge from './Badge.vue'
import Button from './Button.vue'
import DropZone from './DropZone.vue'
import Input from './Input.vue'
import Modal from './Modal.vue'
import Select from './Select.vue'
import Textarea from './Textarea.vue'

interface CapturedErrorEntry {
  message: string
  ts: string
  kind?: string
}

interface CapturedNetworkEntry {
  url: string
  method: string
  status: number
  ts: string
}

const {
  endpoint = '/api/bugs',
  appVersion = '',
  position = 'bottom-right',
} = defineProps<{
  endpoint?: string
  appVersion?: string
  position?: 'bottom-right' | 'bottom-left'
}>()

const open = ref(false)
const title = ref('')
const severity = ref<'low' | 'medium' | 'high' | 'critical'>('medium')
const description = ref('')
const attachmentBase64 = ref('')
const attachmentFilename = ref('')
const submitting = ref(false)
const submitSuccess = ref<string | null>(null)
const submitError = ref<string | null>(null)

const consoleErrors = ref<CapturedErrorEntry[]>([])
const networkErrors = ref<CapturedNetworkEntry[]>([])

let origConsoleError: typeof console.error | null = null
let origFetch: typeof window.fetch | null = null
let onWinError: ((ev: ErrorEvent) => void) | null = null
let onRejection: ((ev: PromiseRejectionEvent) => void) | null = null

function pushBounded<T>(arr: { value: T[] }, item: T, max = 25) {
  const next = [...arr.value, item]
  arr.value = next.length > max ? next.slice(next.length - max) : next
}

function readCookie(name: string): string {
  if (!isBrowser()) return ''
  const target = `${name}=`
  for (const part of document.cookie.split(';')) {
    const trimmed = part.trim()
    if (trimmed.startsWith(target)) {
      return decodeURIComponent(trimmed.slice(target.length))
    }
  }
  return ''
}

onMounted(() => {
  if (!isBrowser()) return

  origConsoleError = console.error.bind(console)
  console.error = (...args: unknown[]) => {
    const msg = args
      .map((a) => (a instanceof Error ? `${a.name}: ${a.message}` : String(a)))
      .join(' ')
      .slice(0, 500)
    pushBounded(consoleErrors, { message: msg, ts: new Date().toISOString(), kind: 'console' })
    origConsoleError?.(...args)
  }

  onWinError = (ev: ErrorEvent) => {
    pushBounded(consoleErrors, {
      message: `${ev.message || 'Uncaught error'} (${ev.filename || 'unknown'}:${ev.lineno || 0})`,
      ts: new Date().toISOString(),
      kind: 'window',
    })
  }
  window.addEventListener('error', onWinError)

  onRejection = (ev: PromiseRejectionEvent) => {
    pushBounded(consoleErrors, {
      message: `Unhandled rejection: ${String(ev.reason).slice(0, 400)}`,
      ts: new Date().toISOString(),
      kind: 'rejection',
    })
  }
  window.addEventListener('unhandledrejection', onRejection)

  origFetch = window.fetch.bind(window)
  window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
    const method = (init?.method || 'GET').toUpperCase()
    try {
      const resp = await origFetch!(input, init)
      if (!resp.ok && !url.endsWith(endpoint)) {
        pushBounded(networkErrors, {
          url: url.slice(0, 300),
          method,
          status: resp.status,
          ts: new Date().toISOString(),
        })
      }
      return resp
    } catch (err) {
      if (!url.endsWith(endpoint)) {
        pushBounded(networkErrors, {
          url: `${url.slice(0, 260)} (${String(err).slice(0, 80)})`,
          method,
          status: 0,
          ts: new Date().toISOString(),
        })
      }
      throw err
    }
  }
})

onBeforeUnmount(() => {
  if (!isBrowser()) return
  if (origConsoleError) console.error = origConsoleError
  if (origFetch) window.fetch = origFetch
  if (onWinError) window.removeEventListener('error', onWinError)
  if (onRejection) window.removeEventListener('unhandledrejection', onRejection)
})

const totalCaptured = computed(() => consoleErrors.value.length + networkErrors.value.length)

function onFilesSelected(files: File[]) {
  submitError.value = null
  const file = files[0]
  if (!file) {
    attachmentBase64.value = ''
    attachmentFilename.value = ''
    return
  }
  attachmentFilename.value = file.name
  const reader = new FileReader()
  reader.onload = () => {
    attachmentBase64.value = typeof reader.result === 'string' ? reader.result : ''
  }
  reader.readAsDataURL(file)
}

async function submitReport() {
  submitError.value = null
  submitSuccess.value = null
  if (!title.value.trim()) {
    submitError.value = 'Please enter a short bug title.'
    return
  }
  submitting.value = true
  try {
    const csrf = readCookie('csrftoken') || readCookie('crapload_csrf')
    const headers: Record<string, string> = { 'Content-Type': 'application/json' }
    if (csrf) headers['X-CSRF-Token'] = csrf

    const resp = await (origFetch || fetch)(endpoint, {
      method: 'POST',
      credentials: 'same-origin',
      headers,
      body: JSON.stringify({
        title: title.value.trim(),
        description: description.value.trim(),
        severity: severity.value,
        page_url: isBrowser() ? window.location.href : '',
        app_version: appVersion,
        console_errors: consoleErrors.value,
        network_errors: networkErrors.value,
        attachment_base64: attachmentBase64.value,
        attachment_filename: attachmentFilename.value || 'screenshot.png',
      }),
    })
    if (!resp.ok) {
      const errJson = await resp.json().catch(() => ({}))
      throw new Error(errJson.error || `Request failed (${resp.status})`)
    }
    const created = await resp.json()
    submitSuccess.value = `Saved bug #${created.id}. Triage it at /bugs or run \`make pull-bugs\`.`
    title.value = ''
    description.value = ''
    attachmentBase64.value = ''
    attachmentFilename.value = ''
  } catch (err) {
    submitError.value = err instanceof Error ? err.message : 'Failed to submit bug report'
  } finally {
    submitting.value = false
  }
}

const severityOptions = [
  { label: 'Low', value: 'low' },
  { label: 'Medium', value: 'medium' },
  { label: 'High', value: 'high' },
  { label: 'Critical', value: 'critical' },
]
</script>

<template>
  <div>
    <button
      type="button"
      class="fixed bottom-5 z-40 inline-flex items-center gap-2 rounded-full border border-border bg-card px-4 py-2.5 text-sm font-medium text-foreground shadow-lg transition hover:border-primary hover:bg-muted"
      :class="position === 'bottom-left' ? 'left-5' : 'right-5'"
      @click="open = true"
    >
      <PhBug class="size-4 text-primary" weight="duotone" />
      <span>Report Bug</span>
      <Badge v-if="totalCaptured > 0" color="error" size="sm">{{ totalCaptured }}</Badge>
    </button>

    <Modal
      :open="open"
      title="Report an Issue"
      description="Console errors, failed requests, and recent server logs are attached automatically."
      size="lg"
      @update:open="open = $event"
    >
      <div class="space-y-4">
        <Alert v-if="submitSuccess" color="success" :title="submitSuccess" />
        <Alert v-if="submitError" color="error" :title="submitError" />

        <div class="grid gap-3 sm:grid-cols-3">
          <div class="sm:col-span-2">
            <label class="mb-1 block text-xs font-medium text-muted-foreground">Title</label>
            <Input v-model="title" placeholder="Short summary of what broke" />
          </div>
          <div>
            <label class="mb-1 block text-xs font-medium text-muted-foreground">Severity</label>
            <Select v-model="severity" :options="severityOptions" />
          </div>
        </div>

        <div>
          <label class="mb-1 block text-xs font-medium text-muted-foreground">Description</label>
          <Textarea
            v-model="description"
            :rows="3"
            placeholder="Steps to reproduce, expected vs actual behavior..."
          />
        </div>

        <div>
          <label class="mb-1 block text-xs font-medium text-muted-foreground">
            Screenshot (optional)
          </label>
          <DropZone
            accept="image/*"
            label="Drop or paste screenshot here"
            hint="PNG, JPEG, WebP, or GIF up to 5 MB"
            @files="onFilesSelected"
            @error="submitError = $event"
          />
        </div>

        <div class="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
          <Badge color="secondary" size="sm">Console errors: {{ consoleErrors.length }}</Badge>
          <Badge color="secondary" size="sm">Network failures: {{ networkErrors.length }}</Badge>
          <Badge v-if="appVersion" color="primary" size="sm">v{{ appVersion }}</Badge>
        </div>

        <div class="flex justify-end gap-2 pt-2">
          <Button variant="ghost" @click="open = false">Close</Button>
          <Button :loading="submitting" @click="submitReport">
            <PhPaperPlaneRight class="size-4" />
            <span>Submit Bug Report</span>
          </Button>
        </div>
      </div>
    </Modal>
  </div>
</template>
