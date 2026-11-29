import { onScopeDispose, readonly, shallowRef, type ShallowRef } from 'vue'
import { generateId, isBrowser } from './context'
import { CraploadTransportError, getDefaultTransport, type CraploadTransport } from './transport'

export interface QueuedMutation {
  id: string
  method: string
  params: unknown
  idempotencyKey: string
  createdAt: number
  attempts: number
  lastError?: string
  invalidateTags?: string[]
}

export interface OfflineQueueOptions {
  dbName?: string
  storeName?: string
  maxAttempts?: number
  transport?: CraploadTransport
  onReplayed?: (item: QueuedMutation, result: unknown) => void
  onFailed?: (item: QueuedMutation, error: unknown) => void
}

export interface FlushResult {
  replayed: number
  failed: number
  remaining: number
}

interface StorageDriver {
  getAll(): Promise<QueuedMutation[]>
  put(item: QueuedMutation): Promise<void>
  delete(id: string): Promise<void>
  clear(): Promise<void>
}

class MemoryStorageDriver implements StorageDriver {
  private readonly items = new Map<string, QueuedMutation>()

  async getAll(): Promise<QueuedMutation[]> {
    return Array.from(this.items.values()).sort((a, b) => a.createdAt - b.createdAt)
  }

  async put(item: QueuedMutation): Promise<void> {
    this.items.set(item.id, item)
  }

  async delete(id: string): Promise<void> {
    this.items.delete(id)
  }

  async clear(): Promise<void> {
    this.items.clear()
  }
}

class IndexedDBStorageDriver implements StorageDriver {
  private readonly dbName: string
  private readonly storeName: string
  private dbPromise: Promise<IDBDatabase> | null = null
  private readonly fallback = new MemoryStorageDriver()
  private useFallback = false

  constructor(dbName: string, storeName: string) {
    this.dbName = dbName
    this.storeName = storeName
  }

  private openDb(): Promise<IDBDatabase> {
    if (this.dbPromise) return this.dbPromise
    if (typeof indexedDB === 'undefined') {
      this.useFallback = true
      return Promise.reject(new Error('IndexedDB unavailable'))
    }

    this.dbPromise = new Promise<IDBDatabase>((resolve, reject) => {
      try {
        const request = indexedDB.open(this.dbName, 1)
        request.onupgradeneeded = () => {
          const db = request.result
          if (!db.objectStoreNames.contains(this.storeName)) {
            const store = db.createObjectStore(this.storeName, { keyPath: 'id' })
            store.createIndex('createdAt', 'createdAt', { unique: false })
          }
        }
        request.onsuccess = () => resolve(request.result)
        request.onerror = () => {
          this.useFallback = true
          reject(request.error ?? new Error('Failed to open IndexedDB'))
        }
      } catch (err) {
        this.useFallback = true
        reject(err)
      }
    })

    return this.dbPromise
  }

  async getAll(): Promise<QueuedMutation[]> {
    if (this.useFallback) return this.fallback.getAll()
    try {
      const db = await this.openDb()
      return await new Promise<QueuedMutation[]>((resolve, reject) => {
        const tx = db.transaction(this.storeName, 'readonly')
        const store = tx.objectStore(this.storeName)
        const req = store.getAll()
        req.onsuccess = () => {
          const rows = Array.isArray(req.result) ? (req.result as QueuedMutation[]) : []
          resolve(rows.sort((a, b) => a.createdAt - b.createdAt))
        }
        req.onerror = () => reject(req.error)
      })
    } catch {
      this.useFallback = true
      return this.fallback.getAll()
    }
  }

  async put(item: QueuedMutation): Promise<void> {
    if (this.useFallback) return this.fallback.put(item)
    try {
      const db = await this.openDb()
      await new Promise<void>((resolve, reject) => {
        const tx = db.transaction(this.storeName, 'readwrite')
        const store = tx.objectStore(this.storeName)
        const req = store.put(item)
        req.onsuccess = () => resolve()
        req.onerror = () => reject(req.error)
      })
    } catch {
      this.useFallback = true
      await this.fallback.put(item)
    }
  }

  async delete(id: string): Promise<void> {
    if (this.useFallback) return this.fallback.delete(id)
    try {
      const db = await this.openDb()
      await new Promise<void>((resolve, reject) => {
        const tx = db.transaction(this.storeName, 'readwrite')
        const store = tx.objectStore(this.storeName)
        const req = store.delete(id)
        req.onsuccess = () => resolve()
        req.onerror = () => reject(req.error)
      })
    } catch {
      this.useFallback = true
      await this.fallback.delete(id)
    }
  }

  async clear(): Promise<void> {
    if (this.useFallback) return this.fallback.clear()
    try {
      const db = await this.openDb()
      await new Promise<void>((resolve, reject) => {
        const tx = db.transaction(this.storeName, 'readwrite')
        const store = tx.objectStore(this.storeName)
        const req = store.clear()
        req.onsuccess = () => resolve()
        req.onerror = () => reject(req.error)
      })
    } catch {
      this.useFallback = true
      await this.fallback.clear()
    }
  }
}

export class OfflineQueue {
  private readonly driver: StorageDriver
  private readonly maxAttempts: number
  private readonly listeners = new Set<(count: number) => void>()
  private readonly _pendingCount: ShallowRef<number> = shallowRef(0)
  private readonly _isFlushing: ShallowRef<boolean> = shallowRef(false)

  private transport: CraploadTransport | null
  private onReplayed?: (item: QueuedMutation, result: unknown) => void
  private onFailed?: (item: QueuedMutation, error: unknown) => void
  private flushPromise: Promise<FlushResult> | null = null
  private unsubReconnect: (() => void) | null = null
  private onlineHandler: (() => void) | null = null

  constructor(options: OfflineQueueOptions = {}) {
    const dbName = options.dbName ?? 'crapload_offline'
    const storeName = options.storeName ?? 'mutations'
    this.maxAttempts = options.maxAttempts ?? 5
    this.transport = options.transport ?? null
    this.onReplayed = options.onReplayed
    this.onFailed = options.onFailed

    this.driver =
      isBrowser() && typeof indexedDB !== 'undefined'
        ? new IndexedDBStorageDriver(dbName, storeName)
        : new MemoryStorageDriver()

    this.bindAutoReplay()
    void this.refreshCount()
  }

  get pendingCount() {
    return readonly(this._pendingCount)
  }

  get isFlushing() {
    return readonly(this._isFlushing)
  }

  setTransport(transport: CraploadTransport): void {
    if (this.unsubReconnect) {
      this.unsubReconnect()
      this.unsubReconnect = null
    }
    this.transport = transport
    this.unsubReconnect = transport.onReconnect(() => {
      void this.flush()
    })
  }

  setHandlers(handlers: {
    onReplayed?: (item: QueuedMutation, result: unknown) => void
    onFailed?: (item: QueuedMutation, error: unknown) => void
  }): void {
    if (handlers.onReplayed) this.onReplayed = handlers.onReplayed
    if (handlers.onFailed) this.onFailed = handlers.onFailed
  }

  onChange(listener: (count: number) => void): () => void {
    this.listeners.add(listener)
    return () => {
      this.listeners.delete(listener)
    }
  }

  async enqueue(input: {
    method: string
    params?: unknown
    idempotencyKey?: string
    invalidateTags?: string[]
  }): Promise<QueuedMutation> {
    const item: QueuedMutation = {
      id: generateId(),
      method: input.method,
      params: input.params ?? {},
      idempotencyKey: input.idempotencyKey ?? generateId(),
      createdAt: Date.now(),
      attempts: 0,
      invalidateTags: input.invalidateTags,
    }
    await this.driver.put(item)
    await this.refreshCount()
    return item
  }

  async list(): Promise<QueuedMutation[]> {
    return this.driver.getAll()
  }

  async size(): Promise<number> {
    const items = await this.driver.getAll()
    return items.length
  }

  async remove(id: string): Promise<void> {
    await this.driver.delete(id)
    await this.refreshCount()
  }

  async clear(): Promise<void> {
    await this.driver.clear()
    await this.refreshCount()
  }

  async flush(transportOverride?: CraploadTransport): Promise<FlushResult> {
    if (this.flushPromise) {
      return this.flushPromise
    }

    if (isBrowser() && typeof navigator !== 'undefined' && navigator.onLine === false) {
      const remaining = await this.refreshCount()
      return { replayed: 0, failed: 0, remaining }
    }

    const activeTransport = transportOverride ?? this.transport ?? getDefaultTransport()
    this._isFlushing.value = true

    this.flushPromise = (async (): Promise<FlushResult> => {
      let replayed = 0
      let failed = 0

      try {
        const items = await this.driver.getAll()
        for (const item of items) {
          if (isBrowser() && typeof navigator !== 'undefined' && navigator.onLine === false) {
            break
          }

          try {
            const result = await activeTransport.rpc(item.method, item.params, {
              idempotencyKey: item.idempotencyKey,
              preferHttp: true,
            })
            await this.driver.delete(item.id)
            replayed += 1
            this.onReplayed?.(item, result)
          } catch (err) {
            const nextAttempts = item.attempts + 1
            const isPermanentClientError =
              err instanceof CraploadTransportError &&
              err.status >= 400 &&
              err.status < 500 &&
              err.status !== 408 &&
              err.status !== 429

            if (isPermanentClientError || nextAttempts >= this.maxAttempts) {
              await this.driver.delete(item.id)
              failed += 1
              this.onFailed?.(item, err)
            } else {
              await this.driver.put({
                ...item,
                attempts: nextAttempts,
                lastError: err instanceof Error ? err.message : String(err),
              })
              break
            }
          }
        }
      } finally {
        this._isFlushing.value = false
        this.flushPromise = null
      }

      const remaining = await this.refreshCount()
      return { replayed, failed, remaining }
    })()

    return this.flushPromise
  }

  destroy(): void {
    if (this.onlineHandler && isBrowser()) {
      window.removeEventListener('online', this.onlineHandler)
      this.onlineHandler = null
    }
    if (this.unsubReconnect) {
      this.unsubReconnect()
      this.unsubReconnect = null
    }
    this.listeners.clear()
  }

  private bindAutoReplay(): void {
    if (this.transport) {
      this.unsubReconnect = this.transport.onReconnect(() => {
        void this.flush()
      })
    }
    if (isBrowser()) {
      this.onlineHandler = () => {
        void this.flush()
      }
      window.addEventListener('online', this.onlineHandler)
    }
  }

  private async refreshCount(): Promise<number> {
    const count = await this.size()
    this._pendingCount.value = count
    for (const listener of this.listeners) {
      try {
        listener(count)
      } catch {
        // Ignore listener errors
      }
    }
    return count
  }
}

let defaultQueue: OfflineQueue | null = null

export function getDefaultOfflineQueue(): OfflineQueue {
  if (!defaultQueue) {
    defaultQueue = new OfflineQueue({
      transport: isBrowser() ? getDefaultTransport() : undefined,
    })
  }
  return defaultQueue
}

export function setDefaultOfflineQueue(queue: OfflineQueue | null): void {
  defaultQueue = queue
}

export interface UseNetworkOptions {
  queue?: OfflineQueue
  transport?: CraploadTransport
}

export function useNetwork(options: UseNetworkOptions = {}) {
  const queue = options.queue ?? getDefaultOfflineQueue()
  if (options.transport) {
    queue.setTransport(options.transport)
  }

  const isOnline = shallowRef(
    isBrowser() && typeof navigator !== 'undefined' ? navigator.onLine : true,
  )
  const pendingMutations = shallowRef(queue.pendingCount.value)
  const isFlushing = queue.isFlushing

  const unsubQueue = queue.onChange((count) => {
    pendingMutations.value = count
  })

  const handleOnline = () => {
    isOnline.value = true
    void queue.flush(options.transport)
  }
  const handleOffline = () => {
    isOnline.value = false
  }

  if (isBrowser()) {
    window.addEventListener('online', handleOnline)
    window.addEventListener('offline', handleOffline)
  }

  onScopeDispose(() => {
    unsubQueue()
    if (isBrowser()) {
      window.removeEventListener('online', handleOnline)
      window.removeEventListener('offline', handleOffline)
    }
  })

  return {
    isOnline: readonly(isOnline),
    pendingMutations: readonly(pendingMutations),
    isFlushing,
    flushQueue: () => queue.flush(options.transport),
  }
}
