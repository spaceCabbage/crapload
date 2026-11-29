import { readonly, shallowRef, type ShallowRef } from 'vue'
import { generateId, isBrowser, readCsrfToken, safeInject, TransportKey } from './context'

export type ConnectionState = 'idle' | 'connecting' | 'connected' | 'reconnecting' | 'closed'

export interface TransportOptions {
  wsUrl?: string
  rpcUrl?: string
  csrfCookieName?: string
  csrfHeaderName?: string
  rpcTimeoutMs?: number
  reconnectBaseMs?: number
  reconnectMaxMs?: number
  autoConnect?: boolean
  fetchImpl?: typeof fetch
  webSocketImpl?: typeof WebSocket
}

export interface RpcOptions {
  idempotencyKey?: string
  timeoutMs?: number
  signal?: AbortSignal
  preferHttp?: boolean
  headers?: Record<string, string>
}

export interface WireFrame {
  type: string
  id?: string
  channel?: string
  method?: string
  params?: unknown
  data?: unknown
  result?: unknown
  error?: { message: string; code?: string; status?: number; details?: unknown } | string
  tags?: string[]
  viewId?: string
  name?: string
  mode?: 'html' | 'vue'
  event?: string
  payload?: unknown
  html?: string
  ops?: unknown[]
  state?: Record<string, unknown>
  props?: Record<string, unknown>
  streamId?: string
  chunk?: string
  done?: boolean
  target?: string
  meta?: Record<string, unknown>
  members?: unknown[]
  member?: unknown
  clientId?: string
}

export class CraploadTransportError extends Error {
  readonly status: number
  readonly code: string
  readonly details: unknown

  constructor(message: string, options?: { status?: number; code?: string; details?: unknown }) {
    super(message)
    this.name = 'CraploadTransportError'
    this.status = options?.status ?? 500
    this.code = options?.code ?? 'transport_error'
    this.details = options?.details ?? null
  }
}

interface PendingRpc {
  resolve: (value: unknown) => void
  reject: (reason: unknown) => void
  timer: ReturnType<typeof setTimeout> | null
}

type ChannelListener = (data: unknown, frame: WireFrame) => void
type InvalidateListener = (tags: string[]) => void
type LiveListener = (frame: WireFrame) => void
type PresenceListener = (frame: WireFrame) => void
type ReconnectListener = () => void

function resolveDefaultWsUrl(path = '/ws'): string {
  if (!isBrowser()) {
    return `ws://127.0.0.1${path}`
  }
  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  return `${protocol}//${window.location.host}${path}`
}

export class CraploadTransport {
  readonly wsUrl: string
  readonly rpcUrl: string
  readonly csrfCookieName: string
  readonly csrfHeaderName: string
  readonly rpcTimeoutMs: number
  readonly reconnectBaseMs: number
  readonly reconnectMaxMs: number

  private readonly _fetch: typeof fetch | null
  private readonly _WebSocket: typeof WebSocket | null

  private readonly _connectionState: ShallowRef<ConnectionState> = shallowRef('idle')
  private readonly _isConnected: ShallowRef<boolean> = shallowRef(false)

  private ws: WebSocket | null = null
  private reconnectAttempts = 0
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null
  private manuallyClosed = false
  private hasConnectedOnce = false

  private readonly pendingRpcs = new Map<string, PendingRpc>()
  private readonly channelListeners = new Map<string, Set<ChannelListener>>()
  private readonly invalidateListeners = new Set<InvalidateListener>()
  private readonly liveListeners = new Map<string, Set<LiveListener>>()
  private readonly presenceListeners = new Map<string, Set<PresenceListener>>()
  private readonly reconnectListeners = new Set<ReconnectListener>()

  private onlineHandler: (() => void) | null = null
  private offlineHandler: (() => void) | null = null

  constructor(options: TransportOptions = {}) {
    this.wsUrl = options.wsUrl ?? resolveDefaultWsUrl('/ws')
    this.rpcUrl = options.rpcUrl ?? '/_crapload/rpc'
    this.csrfCookieName = options.csrfCookieName ?? 'csrftoken'
    this.csrfHeaderName = options.csrfHeaderName ?? 'X-CSRF-Token'
    this.rpcTimeoutMs = options.rpcTimeoutMs ?? 30_000
    this.reconnectBaseMs = options.reconnectBaseMs ?? 500
    this.reconnectMaxMs = options.reconnectMaxMs ?? 30_000

    this._fetch = options.fetchImpl ?? (typeof fetch === 'function' ? fetch.bind(globalThis) : null)
    this._WebSocket = options.webSocketImpl ?? (typeof WebSocket !== 'undefined' ? WebSocket : null)

    if (isBrowser()) {
      this.onlineHandler = () => {
        if (!this.manuallyClosed && !this.isOpen()) {
          this.reconnectAttempts = 0
          this.connect()
        }
      }
      this.offlineHandler = () => {
        this.clearReconnectTimer()
      }
      window.addEventListener('online', this.onlineHandler)
      window.addEventListener('offline', this.offlineHandler)
    }

    if (options.autoConnect !== false && isBrowser()) {
      this.connect()
    }
  }

  get connectionState() {
    return readonly(this._connectionState)
  }

  get isConnected() {
    return readonly(this._isConnected)
  }

  isOpen(): boolean {
    return this.ws !== null && this.ws.readyState === 1
  }

  connect(): void {
    if (!this._WebSocket) {
      return
    }
    if (this.ws && (this.ws.readyState === 0 || this.ws.readyState === 1)) {
      return
    }
    if (isBrowser() && typeof navigator !== 'undefined' && navigator.onLine === false) {
      return
    }

    this.manuallyClosed = false
    this.clearReconnectTimer()
    this._connectionState.value = this.hasConnectedOnce ? 'reconnecting' : 'connecting'

    try {
      const socket = new this._WebSocket(this.wsUrl)
      this.ws = socket

      socket.onopen = () => {
        if (this.ws !== socket) return
        const isReconnect = this.hasConnectedOnce
        this.hasConnectedOnce = true
        this.reconnectAttempts = 0
        this._connectionState.value = 'connected'
        this._isConnected.value = true

        for (const channel of this.channelListeners.keys()) {
          this.sendFrame({ type: 'sub', channel })
        }

        if (isReconnect) {
          for (const listener of this.reconnectListeners) {
            try {
              listener()
            } catch {
              // Isolate listener errors
            }
          }
        }
      }

      socket.onmessage = (event: MessageEvent) => {
        this.handleRawMessage(event.data)
      }

      socket.onerror = () => {
        // Error is followed by close; handled in onclose
      }

      socket.onclose = () => {
        if (this.ws !== socket) return
        this.ws = null
        this._isConnected.value = false
        this.rejectAllPending(
          new CraploadTransportError('WebSocket connection closed', { code: 'ws_closed' }),
        )

        if (this.manuallyClosed) {
          this._connectionState.value = 'closed'
          return
        }

        this._connectionState.value = 'reconnecting'
        this.scheduleReconnect()
      }
    } catch {
      this._isConnected.value = false
      if (!this.manuallyClosed) {
        this._connectionState.value = 'reconnecting'
        this.scheduleReconnect()
      }
    }
  }

  disconnect(): void {
    this.manuallyClosed = true
    this.clearReconnectTimer()
    if (this.ws) {
      try {
        this.ws.close(1000, 'client_disconnect')
      } catch {
        // Ignore close errors
      }
      this.ws = null
    }
    this._isConnected.value = false
    this._connectionState.value = 'closed'
    this.rejectAllPending(
      new CraploadTransportError('Transport disconnected', { code: 'disconnected' }),
    )
  }

  destroy(): void {
    this.disconnect()
    if (isBrowser()) {
      if (this.onlineHandler) {
        window.removeEventListener('online', this.onlineHandler)
        this.onlineHandler = null
      }
      if (this.offlineHandler) {
        window.removeEventListener('offline', this.offlineHandler)
        this.offlineHandler = null
      }
    }
    this.channelListeners.clear()
    this.invalidateListeners.clear()
    this.liveListeners.clear()
    this.presenceListeners.clear()
    this.reconnectListeners.clear()
  }

  sendFrame(frame: WireFrame): boolean {
    if (!this.isOpen() || !this.ws) {
      return false
    }
    try {
      this.ws.send(JSON.stringify(frame))
      return true
    } catch {
      return false
    }
  }

  async rpc<TResult = unknown>(
    method: string,
    params?: unknown,
    options: RpcOptions = {},
  ): Promise<TResult> {
    if (options.signal?.aborted) {
      throw new CraploadTransportError('Request aborted', { status: 499, code: 'aborted' })
    }

    const useWs = !options.preferHttp && !options.idempotencyKey && this.isOpen()
    if (useWs) {
      try {
        return await this.rpcViaWs<TResult>(method, params, options)
      } catch (err) {
        if (err instanceof CraploadTransportError && err.code === 'ws_closed') {
          return await this.rpcViaHttp<TResult>(method, params, options)
        }
        throw err
      }
    }

    return await this.rpcViaHttp<TResult>(method, params, options)
  }

  private rpcViaWs<TResult>(
    method: string,
    params: unknown,
    options: RpcOptions,
  ): Promise<TResult> {
    const id = generateId()
    const timeoutMs = options.timeoutMs ?? this.rpcTimeoutMs

    return new Promise<TResult>((resolve, reject) => {
      const cleanupAbort = () => {
        options.signal?.removeEventListener('abort', onAbort)
      }

      const onAbort = () => {
        const entry = this.pendingRpcs.get(id)
        if (!entry) return
        if (entry.timer) clearTimeout(entry.timer)
        this.pendingRpcs.delete(id)
        reject(new CraploadTransportError('Request aborted', { status: 499, code: 'aborted' }))
      }

      options.signal?.addEventListener('abort', onAbort, { once: true })

      const timer =
        timeoutMs > 0
          ? setTimeout(() => {
              const entry = this.pendingRpcs.get(id)
              if (!entry) return
              this.pendingRpcs.delete(id)
              cleanupAbort()
              reject(
                new CraploadTransportError(`RPC timeout calling ${method}`, {
                  status: 504,
                  code: 'rpc_timeout',
                }),
              )
            }, timeoutMs)
          : null

      this.pendingRpcs.set(id, {
        resolve: (value) => {
          cleanupAbort()
          resolve(value as TResult)
        },
        reject: (err) => {
          cleanupAbort()
          reject(err)
        },
        timer,
      })

      const sent = this.sendFrame({
        type: 'rpc',
        id,
        method,
        params: params ?? {},
      })

      if (!sent) {
        const entry = this.pendingRpcs.get(id)
        if (entry?.timer) clearTimeout(entry.timer)
        this.pendingRpcs.delete(id)
        cleanupAbort()
        reject(new CraploadTransportError('WebSocket unavailable', { code: 'ws_closed' }))
      }
    })
  }

  private async rpcViaHttp<TResult>(
    method: string,
    params: unknown,
    options: RpcOptions,
  ): Promise<TResult> {
    if (!this._fetch) {
      throw new CraploadTransportError('Fetch API is not available', {
        status: 500,
        code: 'no_fetch',
      })
    }

    const headers: Record<string, string> = {
      'Content-Type': 'application/json',
      Accept: 'application/json',
      ...(options.headers ?? {}),
    }

    const csrfToken = readCsrfToken(this.csrfCookieName)
    if (csrfToken) {
      headers[this.csrfHeaderName] = csrfToken
    }

    if (options.idempotencyKey) {
      headers['Idempotency-Key'] = options.idempotencyKey
    }

    const response = await this._fetch(this.rpcUrl, {
      method: 'POST',
      credentials: 'same-origin',
      headers,
      signal: options.signal,
      body: JSON.stringify({
        id: generateId(),
        method,
        params: params ?? {},
      }),
    })

    const contentType = response.headers.get('content-type') ?? ''
    const isJson = contentType.includes('application/json')
    const body = isJson ? await response.json() : await response.text()

    if (!response.ok) {
      const errObj =
        typeof body === 'object' && body !== null ? (body as Record<string, unknown>) : null
      const message =
        (errObj?.error as string | undefined) ??
        (errObj?.message as string | undefined) ??
        `RPC HTTP error (${response.status})`
      throw new CraploadTransportError(message, {
        status: response.status,
        code: (errObj?.code as string | undefined) ?? 'http_error',
        details: errObj?.details ?? body,
      })
    }

    if (typeof body === 'object' && body !== null && 'result' in body) {
      const envelope = body as { result?: TResult; error?: WireFrame['error'] }
      if (envelope.error) {
        throw this.normalizeWireError(envelope.error)
      }
      return envelope.result as TResult
    }

    return body as TResult
  }

  async httpRequest<TResult = unknown>(
    method: string,
    url: string,
    data?: unknown,
    options: RpcOptions = {},
  ): Promise<TResult> {
    if (!this._fetch) {
      throw new CraploadTransportError('Fetch API is not available', {
        status: 500,
        code: 'no_fetch',
      })
    }

    const upperMethod = method.toUpperCase()
    const headers: Record<string, string> = {
      Accept: 'application/json',
      ...(options.headers ?? {}),
    }

    if (upperMethod !== 'GET' && upperMethod !== 'HEAD' && upperMethod !== 'OPTIONS') {
      const csrfToken = readCsrfToken(this.csrfCookieName)
      if (csrfToken) {
        headers[this.csrfHeaderName] = csrfToken
      }
    }

    if (options.idempotencyKey) {
      headers['Idempotency-Key'] = options.idempotencyKey
    }

    let body: BodyInit | undefined
    if (data !== undefined && upperMethod !== 'GET' && upperMethod !== 'HEAD') {
      if (typeof FormData !== 'undefined' && data instanceof FormData) {
        body = data
      } else if (typeof data === 'string') {
        headers['Content-Type'] = headers['Content-Type'] ?? 'application/json'
        body = data
      } else {
        headers['Content-Type'] = headers['Content-Type'] ?? 'application/json'
        body = JSON.stringify(data)
      }
    }

    const response = await this._fetch(url, {
      method: upperMethod,
      credentials: 'same-origin',
      headers,
      signal: options.signal,
      body,
    })

    const contentType = response.headers.get('content-type') ?? ''
    const isJson = contentType.includes('application/json')
    const parsed = isJson ? await response.json() : await response.text()

    if (!response.ok) {
      const errObj =
        typeof parsed === 'object' && parsed !== null ? (parsed as Record<string, unknown>) : null
      const message =
        (errObj?.error as string | undefined) ??
        (errObj?.message as string | undefined) ??
        `HTTP error (${response.status})`
      throw new CraploadTransportError(message, {
        status: response.status,
        code: (errObj?.code as string | undefined) ?? 'http_error',
        details: errObj?.details ?? parsed,
      })
    }

    return parsed as TResult
  }

  get<TResult = unknown>(url: string, options: RpcOptions = {}): Promise<TResult> {
    return this.httpRequest<TResult>('GET', url, undefined, options)
  }

  post<TResult = unknown>(url: string, data?: unknown, options: RpcOptions = {}): Promise<TResult> {
    return this.httpRequest<TResult>('POST', url, data, options)
  }

  patch<TResult = unknown>(
    url: string,
    data?: unknown,
    options: RpcOptions = {},
  ): Promise<TResult> {
    return this.httpRequest<TResult>('PATCH', url, data, options)
  }

  put<TResult = unknown>(url: string, data?: unknown, options: RpcOptions = {}): Promise<TResult> {
    return this.httpRequest<TResult>('PUT', url, data, options)
  }

  delete<TResult = unknown>(
    url: string,
    data?: unknown,
    options: RpcOptions = {},
  ): Promise<TResult> {
    return this.httpRequest<TResult>('DELETE', url, data, options)
  }

  subscribe(channel: string, listener: ChannelListener): () => void {
    let listeners = this.channelListeners.get(channel)
    const isFirst = !listeners || listeners.size === 0
    if (!listeners) {
      listeners = new Set()
      this.channelListeners.set(channel, listeners)
    }
    listeners.add(listener)

    if (isFirst && this.isOpen()) {
      this.sendFrame({ type: 'sub', channel })
    }

    return () => {
      const current = this.channelListeners.get(channel)
      if (!current) return
      current.delete(listener)
      if (current.size === 0) {
        this.channelListeners.delete(channel)
        if (this.isOpen()) {
          this.sendFrame({ type: 'unsub', channel })
        }
      }
    }
  }

  onInvalidate(listener: InvalidateListener): () => void {
    this.invalidateListeners.add(listener)
    return () => {
      this.invalidateListeners.delete(listener)
    }
  }

  onReconnect(listener: ReconnectListener): () => void {
    this.reconnectListeners.add(listener)
    return () => {
      this.reconnectListeners.delete(listener)
    }
  }

  onLiveView(viewId: string, listener: LiveListener): () => void {
    let listeners = this.liveListeners.get(viewId)
    if (!listeners) {
      listeners = new Set()
      this.liveListeners.set(viewId, listeners)
    }
    listeners.add(listener)
    return () => {
      const current = this.liveListeners.get(viewId)
      if (!current) return
      current.delete(listener)
      if (current.size === 0) {
        this.liveListeners.delete(viewId)
      }
    }
  }

  mountLiveView(
    viewId: string,
    name: string,
    params: Record<string, unknown>,
    mode: 'html' | 'vue',
  ): boolean {
    return this.sendFrame({
      type: 'live:mount',
      viewId,
      name,
      params,
      mode,
    })
  }

  sendLiveEvent(viewId: string, event: string, payload?: unknown): boolean {
    return this.sendFrame({
      type: 'live:event',
      viewId,
      event,
      payload: payload ?? {},
    })
  }

  unmountLiveView(viewId: string): boolean {
    return this.sendFrame({
      type: 'live:unmount',
      viewId,
    })
  }

  onPresence(channel: string, listener: PresenceListener): () => void {
    let listeners = this.presenceListeners.get(channel)
    if (!listeners) {
      listeners = new Set()
      this.presenceListeners.set(channel, listeners)
    }
    listeners.add(listener)
    return () => {
      const current = this.presenceListeners.get(channel)
      if (!current) return
      current.delete(listener)
      if (current.size === 0) {
        this.presenceListeners.delete(channel)
      }
    }
  }

  joinPresence(channel: string, meta?: Record<string, unknown>): boolean {
    return this.sendFrame({
      type: 'presence:join',
      channel,
      meta: meta ?? {},
    })
  }

  updatePresence(channel: string, meta: Record<string, unknown>): boolean {
    return this.sendFrame({
      type: 'presence:update',
      channel,
      meta,
    })
  }

  leavePresence(channel: string): boolean {
    return this.sendFrame({
      type: 'presence:leave',
      channel,
    })
  }

  private handleRawMessage(raw: unknown): void {
    if (typeof raw !== 'string') return
    let frame: WireFrame
    try {
      frame = JSON.parse(raw) as WireFrame
    } catch {
      return
    }
    if (!frame || typeof frame.type !== 'string') return

    if (frame.type === 'rpc:res' || frame.type === 'rpc:err' || frame.type === 'rpc') {
      if (!frame.id) return
      const pending = this.pendingRpcs.get(frame.id)
      if (!pending) return
      if (pending.timer) clearTimeout(pending.timer)
      this.pendingRpcs.delete(frame.id)

      if (frame.type === 'rpc:err' || frame.error) {
        pending.reject(this.normalizeWireError(frame.error ?? 'RPC error'))
      } else {
        pending.resolve(frame.result ?? frame.data)
      }
      return
    }

    if (frame.type === 'invalidate') {
      const tags = Array.isArray(frame.tags) ? frame.tags.map(String) : []
      if (tags.length > 0) {
        for (const listener of this.invalidateListeners) {
          try {
            listener(tags)
          } catch {
            // Isolate listener errors
          }
        }
      }
      return
    }

    if (frame.type.startsWith('live:')) {
      if (!frame.viewId) return
      const listeners = this.liveListeners.get(frame.viewId)
      if (!listeners) return
      for (const listener of listeners) {
        try {
          listener(frame)
        } catch {
          // Isolate listener errors
        }
      }
      return
    }

    if (frame.type.startsWith('presence:')) {
      if (!frame.channel) return
      const listeners = this.presenceListeners.get(frame.channel)
      if (!listeners) return
      for (const listener of listeners) {
        try {
          listener(frame)
        } catch {
          // Isolate listener errors
        }
      }
      return
    }

    if (frame.channel) {
      const listeners = this.channelListeners.get(frame.channel)
      if (!listeners) return
      const payload = frame.data !== undefined ? frame.data : frame.payload
      for (const listener of listeners) {
        try {
          listener(payload, frame)
        } catch {
          // Isolate listener errors
        }
      }
    }
  }

  private normalizeWireError(err: NonNullable<WireFrame['error']>): CraploadTransportError {
    if (typeof err === 'string') {
      return new CraploadTransportError(err)
    }
    return new CraploadTransportError(err.message ?? 'RPC error', {
      status: err.status ?? 400,
      code: err.code ?? 'rpc_error',
      details: err.details ?? null,
    })
  }

  private scheduleReconnect(): void {
    this.clearReconnectTimer()
    if (isBrowser() && typeof navigator !== 'undefined' && navigator.onLine === false) {
      return
    }
    const exp = Math.min(
      this.reconnectMaxMs,
      this.reconnectBaseMs * Math.pow(2, this.reconnectAttempts),
    )
    const jitter = Math.floor(Math.random() * Math.min(500, exp * 0.25))
    this.reconnectAttempts += 1
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null
      this.connect()
    }, exp + jitter)
  }

  private clearReconnectTimer(): void {
    if (this.reconnectTimer !== null) {
      clearTimeout(this.reconnectTimer)
      this.reconnectTimer = null
    }
  }

  private rejectAllPending(error: CraploadTransportError): void {
    for (const [id, entry] of this.pendingRpcs) {
      if (entry.timer) clearTimeout(entry.timer)
      this.pendingRpcs.delete(id)
      entry.reject(error)
    }
  }
}

let defaultTransport: CraploadTransport | null = null

export function createTransport(options?: TransportOptions): CraploadTransport {
  return new CraploadTransport(options)
}

export function setDefaultTransport(transport: CraploadTransport | null): void {
  defaultTransport = transport
}

export function getDefaultTransport(): CraploadTransport {
  const injected = safeInject(TransportKey) as CraploadTransport | undefined
  if (injected) return injected
  if (!defaultTransport) {
    defaultTransport = new CraploadTransport({ autoConnect: isBrowser() })
  }
  return defaultTransport
}

export function useTransport(): CraploadTransport {
  return getDefaultTransport()
}
