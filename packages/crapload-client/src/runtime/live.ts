import {
  defineComponent,
  h,
  onScopeDispose,
  readonly,
  shallowRef,
  watch,
  type Component,
  type PropType,
} from 'vue'
import { generateId, isBrowser } from './context'
import { getDefaultTransport, type CraploadTransport, type WireFrame } from './transport'

export type JsonPatchOpType = 'add' | 'remove' | 'replace' | 'move' | 'copy' | 'test'

export interface JsonPatchOp {
  op: JsonPatchOpType
  path: string
  value?: unknown
  from?: string
}

const FORBIDDEN_KEYS = new Set(['__proto__', 'constructor', 'prototype'])

function decodePointerSegment(segment: string): string {
  return segment.replace(/~1/g, '/').replace(/~0/g, '~')
}

function parseJsonPointer(pointer: string): string[] {
  if (pointer === '') return []
  if (!pointer.startsWith('/')) {
    throw new Error(`Invalid JSON Pointer: "${pointer}"`)
  }
  return pointer.slice(1).split('/').map(decodePointerSegment)
}

function deepClone<T>(value: T): T {
  if (typeof structuredClone === 'function') {
    return structuredClone(value)
  }
  return JSON.parse(JSON.stringify(value)) as T
}

function deepEqual(a: unknown, b: unknown): boolean {
  if (Object.is(a, b)) return true
  if (typeof a !== typeof b || a === null || b === null) return false
  if (typeof a !== 'object') return false
  if (Array.isArray(a) !== Array.isArray(b)) return false
  if (Array.isArray(a) && Array.isArray(b)) {
    if (a.length !== b.length) return false
    for (let i = 0; i < a.length; i += 1) {
      if (!deepEqual(a[i], b[i])) return false
    }
    return true
  }
  const objA = a as Record<string, unknown>
  const objB = b as Record<string, unknown>
  const keysA = Object.keys(objA)
  const keysB = Object.keys(objB)
  if (keysA.length !== keysB.length) return false
  for (const k of keysA) {
    if (!(k in objB) || !deepEqual(objA[k], objB[k])) return false
  }
  return true
}

function resolveParent(
  root: unknown,
  tokens: string[],
): { parent: Record<string, unknown> | unknown[]; key: string } {
  if (tokens.length === 0) {
    throw new Error('Cannot resolve parent of root pointer')
  }
  let current: unknown = root
  for (let i = 0; i < tokens.length - 1; i += 1) {
    const token = tokens[i]!
    if (FORBIDDEN_KEYS.has(token)) {
      throw new Error(`Forbidden JSON Pointer key: ${token}`)
    }
    if (Array.isArray(current)) {
      const idx = Number(token)
      if (!Number.isInteger(idx) || idx < 0 || idx >= current.length) {
        throw new Error(`Invalid array index "${token}"`)
      }
      current = current[idx]
    } else if (current && typeof current === 'object') {
      current = (current as Record<string, unknown>)[token]
    } else {
      throw new Error(`Cannot traverse non-object at "${token}"`)
    }
  }
  const lastKey = tokens[tokens.length - 1]!
  if (FORBIDDEN_KEYS.has(lastKey)) {
    throw new Error(`Forbidden JSON Pointer key: ${lastKey}`)
  }
  if (!current || typeof current !== 'object') {
    throw new Error(`Target parent is not an object or array`)
  }
  return { parent: current as Record<string, unknown> | unknown[], key: lastKey }
}

function getAtPointer(root: unknown, pointer: string): unknown {
  const tokens = parseJsonPointer(pointer)
  let current: unknown = root
  for (const token of tokens) {
    if (FORBIDDEN_KEYS.has(token)) {
      throw new Error(`Forbidden JSON Pointer key: ${token}`)
    }
    if (Array.isArray(current)) {
      const idx = Number(token)
      current = current[idx]
    } else if (current && typeof current === 'object') {
      current = (current as Record<string, unknown>)[token]
    } else {
      return undefined
    }
  }
  return current
}

function setAtPointer(
  root: unknown,
  pointer: string,
  value: unknown,
  mode: 'add' | 'replace',
): unknown {
  const tokens = parseJsonPointer(pointer)
  if (tokens.length === 0) {
    return deepClone(value)
  }
  const { parent, key } = resolveParent(root, tokens)
  const clonedValue = deepClone(value)

  if (Array.isArray(parent)) {
    if (key === '-' && mode === 'add') {
      parent.push(clonedValue)
      return root
    }
    const idx = Number(key)
    if (!Number.isInteger(idx) || idx < 0 || idx > parent.length) {
      throw new Error(`Invalid array index "${key}"`)
    }
    if (mode === 'add') {
      parent.splice(idx, 0, clonedValue)
    } else {
      if (idx >= parent.length) {
        throw new Error(`Array index out of bounds for replace: "${key}"`)
      }
      parent[idx] = clonedValue
    }
    return root
  }

  if (mode === 'replace' && !(key in parent)) {
    throw new Error(`Key "${key}" does not exist for replace`)
  }
  parent[key] = clonedValue
  return root
}

function removeAtPointer(root: unknown, pointer: string): unknown {
  const tokens = parseJsonPointer(pointer)
  if (tokens.length === 0) {
    return {}
  }
  const { parent, key } = resolveParent(root, tokens)
  if (Array.isArray(parent)) {
    const idx = Number(key)
    if (!Number.isInteger(idx) || idx < 0 || idx >= parent.length) {
      throw new Error(`Invalid array index "${key}"`)
    }
    parent.splice(idx, 1)
    return root
  }
  delete parent[key]
  return root
}

export function applyJsonPatch<T extends Record<string, unknown>>(
  doc: T,
  operations: readonly JsonPatchOp[],
): T {
  let draft: unknown = deepClone(doc)
  for (const op of operations) {
    switch (op.op) {
      case 'add':
        draft = setAtPointer(draft, op.path, op.value, 'add')
        break
      case 'replace':
        draft = setAtPointer(draft, op.path, op.value, 'replace')
        break
      case 'remove':
        draft = removeAtPointer(draft, op.path)
        break
      case 'copy': {
        if (!op.from) throw new Error('JSON Patch "copy" requires "from"')
        const val = getAtPointer(draft, op.from)
        draft = setAtPointer(draft, op.path, val, 'add')
        break
      }
      case 'move': {
        if (!op.from) throw new Error('JSON Patch "move" requires "from"')
        if (op.from === op.path) break
        const val = getAtPointer(draft, op.from)
        draft = removeAtPointer(draft, op.from)
        draft = setAtPointer(draft, op.path, val, 'add')
        break
      }
      case 'test': {
        const current = getAtPointer(draft, op.path)
        if (!deepEqual(current, op.value)) {
          throw new Error(`JSON Patch "test" failed at "${op.path}"`)
        }
        break
      }
    }
  }
  return draft as T
}

function syncElementAttributes(fromEl: Element, toEl: Element): void {
  const toAttrs = toEl.attributes
  for (let i = toAttrs.length - 1; i >= 0; i -= 1) {
    const attr = toAttrs[i]!
    if (!fromEl.hasAttribute(attr.name)) {
      toEl.removeAttribute(attr.name)
    }
  }
  const fromAttrs = fromEl.attributes
  for (let i = 0; i < fromAttrs.length; i += 1) {
    const attr = fromAttrs[i]!
    if (toEl.getAttribute(attr.name) !== attr.value) {
      toEl.setAttribute(attr.name, attr.value)
    }
  }
}

function morphNode(fromNode: Node, toNode: Node): void {
  if (fromNode.nodeType !== toNode.nodeType || fromNode.nodeName !== toNode.nodeName) {
    toNode.parentNode?.replaceChild(fromNode.cloneNode(true), toNode)
    return
  }

  if (fromNode.nodeType === Node.TEXT_NODE || fromNode.nodeType === Node.COMMENT_NODE) {
    if (toNode.nodeValue !== fromNode.nodeValue) {
      toNode.nodeValue = fromNode.nodeValue
    }
    return
  }

  if (fromNode.nodeType === Node.ELEMENT_NODE && toNode.nodeType === Node.ELEMENT_NODE) {
    const fromEl = fromNode as Element
    const toEl = toNode as Element

    syncElementAttributes(fromEl, toEl)

    if (toEl instanceof HTMLInputElement && fromEl instanceof HTMLInputElement) {
      if (document.activeElement !== toEl) {
        if (toEl.type === 'checkbox' || toEl.type === 'radio') {
          toEl.checked = fromEl.checked
        } else {
          toEl.value = fromEl.value
        }
      }
    } else if (toEl instanceof HTMLTextAreaElement && fromEl instanceof HTMLTextAreaElement) {
      if (document.activeElement !== toEl) {
        toEl.value = fromEl.value
      }
    } else if (toEl instanceof HTMLSelectElement && fromEl instanceof HTMLSelectElement) {
      if (document.activeElement !== toEl) {
        toEl.value = fromEl.value
      }
    }

    morphChildren(fromEl, toEl)
  }
}

function morphChildren(fromParent: Element, toParent: Element): void {
  const fromChildren = Array.from(fromParent.childNodes)
  const toChildren = Array.from(toParent.childNodes)

  const maxLen = Math.max(fromChildren.length, toChildren.length)
  for (let i = 0; i < maxLen; i += 1) {
    const fromChild = fromChildren[i]
    const toChild = toChildren[i]
    if (!fromChild && toChild) {
      toParent.removeChild(toChild)
    } else if (fromChild && !toChild) {
      toParent.appendChild(fromChild.cloneNode(true))
    } else if (fromChild && toChild) {
      morphNode(fromChild, toChild)
    }
  }
}

export function morphHtml(container: HTMLElement, nextHtml: string): void {
  if (!isBrowser()) return
  const template = document.createElement('template')
  template.innerHTML = nextHtml
  morphChildren(template.content as unknown as Element, container)
}

function extractDatasetPayload(el: HTMLElement): Record<string, unknown> {
  const payload: Record<string, unknown> = {}
  for (const [k, v] of Object.entries(el.dataset)) {
    if (k === 'liveEvent' || k === 'liveChange' || k === 'liveSubmit') continue
    if (k.startsWith('live')) {
      const normalizedKey = k.slice(4, 5).toLowerCase() + k.slice(5)
      if (normalizedKey) payload[normalizedKey] = v
    } else {
      payload[k] = v
    }
  }
  return payload
}

export const LiveView = defineComponent({
  name: 'LiveView',
  props: {
    name: {
      type: String,
      required: true,
    },
    params: {
      type: Object as PropType<Record<string, unknown>>,
      default: () => ({}),
    },
    mode: {
      type: String as PropType<'html' | 'vue'>,
      default: 'html',
    },
    component: {
      type: Object as PropType<Component>,
      default: undefined,
    },
    transport: {
      type: Object as PropType<CraploadTransport>,
      default: undefined,
    },
  },
  emits: ['mounted', 'patch', 'stream', 'error', 'event'],
  setup(props, { emit, slots, expose }) {
    const activeTransport = props.transport ?? getDefaultTransport()
    const viewId = generateId()

    const htmlContent = shallowRef<string>('')
    const liveState = shallowRef<Record<string, unknown>>({})
    const streamText = shallowRef<string>('')
    const streams = shallowRef<Record<string, string>>({})
    const isMounted = shallowRef<boolean>(false)
    const error = shallowRef<unknown>(null)
    const containerRef = shallowRef<HTMLElement | null>(null)

    let unsubLive: (() => void) | null = null
    let unsubReconnect: (() => void) | null = null

    const mountRemote = () => {
      activeTransport.mountLiveView(viewId, props.name, props.params ?? {}, props.mode)
    }

    const sendEvent = (event: string, payload?: unknown) => {
      emit('event', { event, payload })
      activeTransport.sendLiveEvent(viewId, event, payload ?? {})
    }

    const handleFrame = (frame: WireFrame) => {
      if (
        frame.type === 'live:html' ||
        (frame.type === 'live:mount' && typeof frame.html === 'string')
      ) {
        const nextHtml = frame.html ?? ''
        htmlContent.value = nextHtml
        isMounted.value = true
        error.value = null
        if (containerRef.value && props.mode === 'html') {
          morphHtml(containerRef.value, nextHtml)
        }
        if (frame.type === 'live:mount') emit('mounted', frame)
        else emit('patch', frame)
        return
      }

      if (frame.type === 'live:patch') {
        isMounted.value = true
        error.value = null
        if (typeof frame.html === 'string') {
          htmlContent.value = frame.html
          if (containerRef.value && props.mode === 'html') {
            morphHtml(containerRef.value, frame.html)
          }
        }
        if (Array.isArray(frame.ops)) {
          try {
            liveState.value = applyJsonPatch(liveState.value, frame.ops as JsonPatchOp[])
          } catch (patchErr) {
            error.value = patchErr
            emit('error', patchErr)
          }
        } else if (frame.state || frame.props || frame.data) {
          const nextObj = (frame.state ?? frame.props ?? frame.data) as Record<string, unknown>
          liveState.value = { ...liveState.value, ...nextObj }
        }
        emit('patch', frame)
        return
      }

      if (frame.type === 'live:mount') {
        const nextObj = (frame.state ?? frame.props ?? frame.data ?? {}) as Record<string, unknown>
        liveState.value = nextObj
        isMounted.value = true
        error.value = null
        emit('mounted', frame)
        return
      }

      if (frame.type === 'live:stream') {
        const streamId = frame.streamId ?? 'default'
        const chunk = frame.chunk ?? ''
        const nextStreams = { ...streams.value }
        nextStreams[streamId] = `${nextStreams[streamId] ?? ''}${chunk}`
        streams.value = nextStreams
        streamText.value = `${streamText.value}${chunk}`

        if (props.mode === 'html' && frame.target && containerRef.value) {
          const targetEl = containerRef.value.querySelector(frame.target)
          if (targetEl) {
            targetEl.textContent = `${targetEl.textContent ?? ''}${chunk}`
          }
        }
        emit('stream', frame)
        return
      }

      if (frame.type === 'live:error') {
        error.value = frame.error ?? new Error('LiveView error')
        emit('error', error.value)
      }
    }

    unsubLive = activeTransport.onLiveView(viewId, handleFrame)
    unsubReconnect = activeTransport.onReconnect(() => {
      mountRemote()
    })

    watch(
      () => activeTransport.isConnected.value,
      (connected) => {
        if (connected) {
          mountRemote()
        }
      },
      { immediate: true },
    )

    watch(
      () => [props.name, JSON.stringify(props.params), props.mode] as const,
      () => {
        if (activeTransport.isOpen()) {
          mountRemote()
        }
      },
    )

    watch(containerRef, (el) => {
      if (el && props.mode === 'html' && htmlContent.value) {
        morphHtml(el, htmlContent.value)
      }
    })

    onScopeDispose(() => {
      activeTransport.unmountLiveView(viewId)
      unsubLive?.()
      unsubReconnect?.()
    })

    const onContainerClick = (ev: MouseEvent) => {
      const target = ev.target as HTMLElement | null
      const actionEl = target?.closest('[data-live-event], [lv-click]') as HTMLElement | null
      if (!actionEl) return
      const eventName = actionEl.dataset.liveEvent ?? actionEl.getAttribute('lv-click')
      if (!eventName) return
      ev.preventDefault()
      sendEvent(eventName, extractDatasetPayload(actionEl))
    }

    const onContainerSubmit = (ev: SubmitEvent) => {
      const form = ev.target as HTMLFormElement | null
      if (!form) return
      const eventName = form.dataset.liveSubmit ?? form.dataset.liveEvent
      if (!eventName) return
      ev.preventDefault()
      const fd = new FormData(form)
      const payload: Record<string, unknown> = extractDatasetPayload(form)
      fd.forEach((value, key) => {
        payload[key] = value
      })
      sendEvent(eventName, payload)
    }

    const onContainerChange = (ev: Event) => {
      const input = ev.target as HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement | null
      if (!input) return
      const eventName = input.dataset.liveChange
      if (!eventName) return
      const value =
        input instanceof HTMLInputElement && input.type === 'checkbox' ? input.checked : input.value
      sendEvent(eventName, {
        ...extractDatasetPayload(input),
        name: input.name,
        value,
      })
    }

    expose({
      viewId,
      sendEvent,
      state: readonly(liveState),
      streamText: readonly(streamText),
      isMounted: readonly(isMounted),
      error: readonly(error),
    })

    return () => {
      if (props.mode === 'vue') {
        if (props.component) {
          return h(props.component, {
            ...liveState.value,
            liveStream: streamText.value,
            liveStreams: streams.value,
            isMounted: isMounted.value,
            sendEvent,
            onEvent: (event: string, payload?: unknown) => sendEvent(event, payload),
          })
        }
        if (slots.default) {
          return slots.default({
            state: liveState.value,
            stream: streamText.value,
            streams: streams.value,
            isMounted: isMounted.value,
            error: error.value,
            sendEvent,
          })
        }
        return h('div', { 'data-live-view': props.name, 'data-live-mode': 'vue' })
      }

      return h('div', {
        ref: containerRef,
        'data-live-view': props.name,
        'data-live-mode': 'html',
        onClick: onContainerClick,
        onSubmit: onContainerSubmit,
        onChange: onContainerChange,
      })
    }
  },
})
