import {
  computed,
  onScopeDispose,
  readonly,
  shallowRef,
  toValue,
  watch,
  type ComputedRef,
  type MaybeRefOrGetter,
  type ShallowRef,
} from 'vue'
import { generateId, isBrowser, QueryClientKey, safeInject } from './context'
import { getDefaultOfflineQueue, type OfflineQueue } from './offline'
import { CraploadTransportError, getDefaultTransport, type CraploadTransport } from './transport'

export type QueryKey = string | readonly unknown[]
export type QueryStatus = 'pending' | 'success' | 'error'

export interface RpcCallable<TParams = unknown, TResult = unknown> {
  (params: TParams): Promise<TResult>
  method?: string
  tags?: string[]
}

export type QuerySource<TParams = unknown, TResult = unknown> =
  string | readonly unknown[] | RpcCallable<TParams, TResult>

export interface QueryClientOptions {
  staleTime?: number
  gcTime?: number
  transport?: CraploadTransport
  offlineQueue?: OfflineQueue
}

export interface SetQueryDataOptions {
  tags?: string[]
  updatedAt?: number
}

interface CacheEntry<TData = unknown> {
  key: string
  data: TData | undefined
  error: unknown
  updatedAt: number
  staleTime: number
  gcTime: number
  tags: Set<string>
  invalidated: boolean
  gcTimer: ReturnType<typeof setTimeout> | null
  observers: Set<QueryObserver>
}

interface QueryObserver {
  tags: () => string[]
  refetch: () => Promise<unknown>
  onCacheUpdate: (entry: CacheEntry) => void
}

function stableSerialize(value: unknown): string {
  if (value === null || typeof value !== 'object') {
    return JSON.stringify(value) ?? 'undefined'
  }
  if (Array.isArray(value)) {
    return `[${value.map((item) => stableSerialize(item)).join(',')}]`
  }
  const record = value as Record<string, unknown>
  const keys = Object.keys(record).sort()
  const parts = keys
    .filter((k) => record[k] !== undefined)
    .map((k) => `${JSON.stringify(k)}:${stableSerialize(record[k])}`)
  return `{${parts.join(',')}}`
}

export function serializeQueryKey(key: QueryKey, params?: unknown): string {
  const base = typeof key === 'string' ? key : stableSerialize(key)
  if (params === undefined) {
    return base
  }
  return `${base}::${stableSerialize(params)}`
}

export class QueryClient {
  readonly defaultStaleTime: number
  readonly defaultGcTime: number
  readonly transport: CraploadTransport
  readonly offlineQueue: OfflineQueue

  private readonly cache = new Map<string, CacheEntry>()
  private readonly inFlight = new Map<string, Promise<unknown>>()
  private readonly unsubInvalidate: (() => void) | null = null
  private readonly unsubReconnect: (() => void) | null = null

  constructor(options: QueryClientOptions = {}) {
    this.defaultStaleTime = options.staleTime ?? 0
    this.defaultGcTime = options.gcTime ?? 5 * 60 * 1000
    this.transport = options.transport ?? getDefaultTransport()
    this.offlineQueue = options.offlineQueue ?? getDefaultOfflineQueue()

    this.offlineQueue.setHandlers({
      onReplayed: (item) => {
        if (item.invalidateTags && item.invalidateTags.length > 0) {
          void this.invalidateQueries(item.invalidateTags)
        }
      },
    })

    if (isBrowser()) {
      this.unsubInvalidate = this.transport.onInvalidate((tags) => {
        void this.invalidateQueries(tags)
      })
      this.unsubReconnect = this.transport.onReconnect(() => {
        for (const entry of this.cache.values()) {
          if (entry.observers.size > 0) {
            for (const observer of entry.observers) {
              void observer.refetch()
            }
          }
        }
      })
    }
  }

  getQueryData<TData = unknown>(key: QueryKey, params?: unknown): TData | undefined {
    const serialized = serializeQueryKey(key, params)
    return this.cache.get(serialized)?.data as TData | undefined
  }

  setQueryData<TData = unknown>(
    key: QueryKey,
    updater: TData | ((prev: TData | undefined) => TData),
    options?: SetQueryDataOptions & { params?: unknown },
  ): TData {
    const serialized = serializeQueryKey(key, options?.params)
    const existing = this.cache.get(serialized)
    const nextData =
      typeof updater === 'function'
        ? (updater as (prev: TData | undefined) => TData)(existing?.data as TData | undefined)
        : updater

    const entry = this.ensureEntry(serialized, {
      staleTime: existing?.staleTime ?? this.defaultStaleTime,
      gcTime: existing?.gcTime ?? this.defaultGcTime,
      tags: options?.tags,
    })

    entry.data = nextData
    entry.error = null
    entry.updatedAt = options?.updatedAt ?? Date.now()
    entry.invalidated = false
    this.notifyObservers(entry)
    return nextData
  }

  async invalidateQueries(
    tagsOrPredicate?:
      string | readonly string[] | ((key: string, tags: ReadonlySet<string>) => boolean),
  ): Promise<void> {
    const targetTags =
      typeof tagsOrPredicate === 'string'
        ? new Set([tagsOrPredicate])
        : Array.isArray(tagsOrPredicate)
          ? new Set(tagsOrPredicate)
          : null
    const predicate = typeof tagsOrPredicate === 'function' ? tagsOrPredicate : null

    const refetchPromises: Promise<unknown>[] = []

    for (const entry of this.cache.values()) {
      let matches = false
      if (!tagsOrPredicate) {
        matches = true
      } else if (targetTags) {
        for (const t of targetTags) {
          if (entry.tags.has(t)) {
            matches = true
            break
          }
        }
      } else if (predicate) {
        matches = predicate(entry.key, entry.tags)
      }

      if (!matches) continue

      entry.invalidated = true
      this.notifyObservers(entry)

      if (entry.observers.size > 0) {
        for (const observer of entry.observers) {
          refetchPromises.push(observer.refetch().catch(() => undefined))
        }
      }
    }

    await Promise.all(refetchPromises)
  }

  isEntryStale(entry: CacheEntry, overrideStaleTime?: number): boolean {
    if (entry.invalidated) return true
    if (entry.updatedAt === 0) return true
    const staleTime = overrideStaleTime ?? entry.staleTime
    return Date.now() - entry.updatedAt >= staleTime
  }

  async fetchQuery<TData = unknown>(
    serializedKey: string,
    fetcher: () => Promise<TData>,
    options: { staleTime?: number; gcTime?: number; tags?: string[]; force?: boolean } = {},
  ): Promise<TData> {
    const existing = this.cache.get(serializedKey)
    if (
      !options.force &&
      existing &&
      existing.data !== undefined &&
      !this.isEntryStale(existing, options.staleTime)
    ) {
      return existing.data as TData
    }

    const activeInFlight = this.inFlight.get(serializedKey)
    if (activeInFlight) {
      return activeInFlight as Promise<TData>
    }

    const entry = this.ensureEntry(serializedKey, options)

    const promise = (async (): Promise<TData> => {
      try {
        const result = await fetcher()
        entry.data = result
        entry.error = null
        entry.updatedAt = Date.now()
        entry.invalidated = false
        this.notifyObservers(entry)
        return result
      } catch (err) {
        entry.error = err
        this.notifyObservers(entry)
        throw err
      } finally {
        this.inFlight.delete(serializedKey)
        this.scheduleGcIfUnused(entry)
      }
    })()

    this.inFlight.set(serializedKey, promise)
    return promise
  }

  registerObserver(
    serializedKey: string,
    observer: QueryObserver,
    options: { staleTime?: number; gcTime?: number; tags?: string[]; initialData?: unknown },
  ): () => void {
    const entry = this.ensureEntry(serializedKey, options)
    if (options.initialData !== undefined && entry.data === undefined) {
      entry.data = options.initialData
      entry.updatedAt = Date.now()
    }
    if (entry.gcTimer) {
      clearTimeout(entry.gcTimer)
      entry.gcTimer = null
    }
    entry.observers.add(observer)
    for (const tag of observer.tags()) {
      entry.tags.add(tag)
    }

    return () => {
      entry.observers.delete(observer)
      this.scheduleGcIfUnused(entry)
    }
  }

  getEntry(serializedKey: string): CacheEntry | undefined {
    return this.cache.get(serializedKey)
  }

  clear(): void {
    for (const entry of this.cache.values()) {
      if (entry.gcTimer) clearTimeout(entry.gcTimer)
    }
    this.cache.clear()
    this.inFlight.clear()
  }

  destroy(): void {
    this.unsubInvalidate?.()
    this.unsubReconnect?.()
    this.clear()
  }

  private ensureEntry(
    serializedKey: string,
    options: { staleTime?: number; gcTime?: number; tags?: string[] },
  ): CacheEntry {
    let entry = this.cache.get(serializedKey)
    if (!entry) {
      entry = {
        key: serializedKey,
        data: undefined,
        error: null,
        updatedAt: 0,
        staleTime: options.staleTime ?? this.defaultStaleTime,
        gcTime: options.gcTime ?? this.defaultGcTime,
        tags: new Set(options.tags ?? []),
        invalidated: false,
        gcTimer: null,
        observers: new Set(),
      }
      this.cache.set(serializedKey, entry)
    } else {
      if (options.staleTime !== undefined) entry.staleTime = options.staleTime
      if (options.gcTime !== undefined) entry.gcTime = options.gcTime
      if (options.tags) {
        for (const tag of options.tags) entry.tags.add(tag)
      }
    }
    return entry
  }

  private notifyObservers(entry: CacheEntry): void {
    for (const observer of entry.observers) {
      observer.onCacheUpdate(entry)
    }
  }

  private scheduleGcIfUnused(entry: CacheEntry): void {
    if (entry.observers.size > 0) return
    if (this.inFlight.has(entry.key)) return
    if (entry.gcTimer) clearTimeout(entry.gcTimer)
    if (!Number.isFinite(entry.gcTime) || entry.gcTime < 0) return

    entry.gcTimer = setTimeout(() => {
      if (entry.observers.size === 0 && !this.inFlight.has(entry.key)) {
        this.cache.delete(entry.key)
      }
    }, entry.gcTime)
  }
}

let defaultQueryClient: QueryClient | null = null

export function createQueryClient(options?: QueryClientOptions): QueryClient {
  return new QueryClient(options)
}

export function setDefaultQueryClient(client: QueryClient | null): void {
  defaultQueryClient = client
}

export function getDefaultQueryClient(): QueryClient {
  const injected = safeInject(QueryClientKey) as QueryClient | undefined
  if (injected) return injected
  if (!defaultQueryClient) {
    defaultQueryClient = new QueryClient()
  }
  return defaultQueryClient
}

export interface UseQueryOptions<TData = unknown, TParams = unknown> {
  params?: MaybeRefOrGetter<TParams>
  enabled?: MaybeRefOrGetter<boolean>
  staleTime?: number
  gcTime?: number
  tags?: MaybeRefOrGetter<string[]>
  initialData?: TData
  refetchInterval?: number | false
  refetchOnReconnect?: boolean
  queryFn?: (params: TParams) => Promise<TData>
  queryClient?: QueryClient
  transport?: CraploadTransport
}

export interface UseQueryResult<TData = unknown> {
  data: Readonly<ShallowRef<TData | undefined>>
  error: Readonly<ShallowRef<unknown>>
  isLoading: Readonly<ShallowRef<boolean>>
  isFetching: Readonly<ShallowRef<boolean>>
  isStale: Readonly<ShallowRef<boolean>>
  status: Readonly<ShallowRef<QueryStatus>>
  refetch: () => Promise<TData | undefined>
}

const QUERY_OPTION_KEYS = new Set([
  'params',
  'enabled',
  'staleTime',
  'gcTime',
  'tags',
  'initialData',
  'refetchInterval',
  'refetchOnReconnect',
  'queryFn',
  'queryClient',
  'transport',
])

function isQueryOptionsObject(val: unknown): val is UseQueryOptions {
  if (typeof val !== 'object' || val === null || Array.isArray(val)) return false
  const keys = Object.keys(val)
  if (keys.length === 0) return false
  return keys.some((k) => QUERY_OPTION_KEYS.has(k))
}

function resolveKeyPrefix(source: QuerySource<any, any>): string {
  if (typeof source === 'string') return source
  if (Array.isArray(source)) return serializeQueryKey(source)
  if (typeof source === 'function') {
    const callable = source as RpcCallable
    if (callable.method) return callable.method
    if (callable.name) return `fn:${callable.name}`
    return 'fn:anonymous'
  }
  return 'query'
}

export function useQuery<TData = unknown, TParams = Record<string, unknown>>(
  fnOrKey: QuerySource<TParams, TData>,
  paramsOrOptions?: MaybeRefOrGetter<TParams> | UseQueryOptions<TData, TParams>,
  extraOptions?: UseQueryOptions<TData, TParams>,
): UseQueryResult<TData> {
  let options: UseQueryOptions<TData, TParams>
  if (extraOptions) {
    options = { ...extraOptions, params: paramsOrOptions as MaybeRefOrGetter<TParams> }
  } else if (isQueryOptionsObject(paramsOrOptions)) {
    options = paramsOrOptions as UseQueryOptions<TData, TParams>
  } else {
    options = { params: paramsOrOptions as MaybeRefOrGetter<TParams> | undefined }
  }

  const client = options.queryClient ?? getDefaultQueryClient()
  const transport = options.transport ?? client.transport

  const data = shallowRef<TData | undefined>(options.initialData)
  const error = shallowRef<unknown>(null)
  const isLoading = shallowRef<boolean>(options.initialData === undefined)
  const isFetching = shallowRef<boolean>(false)
  const isStale = shallowRef<boolean>(true)
  const status = shallowRef<QueryStatus>(options.initialData !== undefined ? 'success' : 'pending')

  const resolveParams = (): TParams => toValue(options.params) as TParams
  const resolveEnabled = (): boolean => toValue(options.enabled) ?? true
  const resolveTags = (): string[] => {
    const explicit = toValue(options.tags) ?? []
    const fnTags = typeof fnOrKey === 'function' ? ((fnOrKey as RpcCallable).tags ?? []) : []
    return Array.from(new Set([...explicit, ...fnTags]))
  }

  const keyPrefix = resolveKeyPrefix(fnOrKey)
  const currentSerializedKey = () => serializeQueryKey(keyPrefix, resolveParams())

  const invokeFetcher = async (): Promise<TData> => {
    const params = resolveParams()
    if (options.queryFn) {
      return options.queryFn(params)
    }
    if (typeof fnOrKey === 'function') {
      return (fnOrKey as RpcCallable<TParams, TData>)(params)
    }
    if (typeof fnOrKey === 'string') {
      return transport.rpc<TData>(fnOrKey, params)
    }
    if (Array.isArray(fnOrKey) && typeof fnOrKey[0] === 'string') {
      return transport.rpc<TData>(fnOrKey[0], params)
    }
    throw new Error('useQuery requires a callable fetcher, RPC method string, or options.queryFn')
  }

  let unsubObserver: (() => void) | null = null
  let activeKey = ''
  let fetchSequence = 0

  const syncFromEntry = (entry: CacheEntry | undefined) => {
    if (!entry) return
    if (entry.data !== undefined) {
      data.value = entry.data as TData
      status.value = 'success'
      isLoading.value = false
    }
    if (entry.error) {
      error.value = entry.error
      if (entry.data === undefined) {
        status.value = 'error'
        isLoading.value = false
      }
    }
    isStale.value = client.isEntryStale(entry, options.staleTime)
  }

  const runFetch = async (force = false): Promise<TData | undefined> => {
    const key = currentSerializedKey()
    const entry = client.getEntry(key)
    syncFromEntry(entry)

    if (
      !force &&
      entry &&
      entry.data !== undefined &&
      !client.isEntryStale(entry, options.staleTime)
    ) {
      isLoading.value = false
      return entry.data as TData
    }

    const seq = ++fetchSequence
    isFetching.value = true
    if (data.value === undefined) {
      isLoading.value = true
    }

    try {
      const result = await client.fetchQuery<TData>(key, invokeFetcher, {
        staleTime: options.staleTime,
        gcTime: options.gcTime,
        tags: resolveTags(),
        force,
      })
      if (seq === fetchSequence) {
        data.value = result
        error.value = null
        status.value = 'success'
        isStale.value = false
      }
      return result
    } catch (err) {
      if (seq === fetchSequence) {
        error.value = err
        if (data.value === undefined) {
          status.value = 'error'
        }
      }
      return undefined
    } finally {
      if (seq === fetchSequence) {
        isFetching.value = false
        isLoading.value = false
      }
    }
  }

  const bindObserver = (key: string) => {
    if (unsubObserver && activeKey === key) return
    unsubObserver?.()
    activeKey = key
    unsubObserver = client.registerObserver(
      key,
      {
        tags: resolveTags,
        refetch: () => runFetch(true),
        onCacheUpdate: (entry) => syncFromEntry(entry),
      },
      {
        staleTime: options.staleTime,
        gcTime: options.gcTime,
        tags: resolveTags(),
        initialData: options.initialData,
      },
    )
    syncFromEntry(client.getEntry(key))
  }

  watch(
    [() => currentSerializedKey(), () => resolveEnabled()],
    ([key, enabled]) => {
      bindObserver(key)
      if (enabled) {
        void runFetch(false)
      } else {
        isLoading.value = false
      }
    },
    { immediate: true },
  )

  let intervalTimer: ReturnType<typeof setInterval> | null = null
  if (typeof options.refetchInterval === 'number' && options.refetchInterval > 0 && isBrowser()) {
    intervalTimer = setInterval(() => {
      if (resolveEnabled()) {
        void runFetch(true)
      }
    }, options.refetchInterval)
  }

  onScopeDispose(() => {
    unsubObserver?.()
    unsubObserver = null
    if (intervalTimer) {
      clearInterval(intervalTimer)
      intervalTimer = null
    }
  })

  return {
    data: readonly(data) as Readonly<ShallowRef<TData | undefined>>,
    error: readonly(error),
    isLoading: readonly(isLoading),
    isFetching: readonly(isFetching),
    isStale: readonly(isStale),
    status: readonly(status),
    refetch: () => runFetch(true),
  }
}

export interface UseMutationOptions<TData = unknown, TVariables = unknown, TContext = unknown> {
  method?: string
  offline?: boolean
  idempotencyKey?: string | ((variables: TVariables) => string)
  invalidateTags?: string[] | ((data: TData, variables: TVariables) => string[])
  onMutate?: (variables: TVariables) => TContext | Promise<TContext>
  onSuccess?: (
    data: TData,
    variables: TVariables,
    context: TContext | undefined,
  ) => void | Promise<void>
  onError?: (
    error: unknown,
    variables: TVariables,
    context: TContext | undefined,
  ) => void | Promise<void>
  onSettled?: (
    data: TData | undefined,
    error: unknown,
    variables: TVariables,
    context: TContext | undefined,
  ) => void | Promise<void>
  queryClient?: QueryClient
  transport?: CraploadTransport
  offlineQueue?: OfflineQueue
}

export interface UseMutationResult<TData = unknown, TVariables = unknown> {
  mutate: (variables: TVariables) => void
  mutateAsync: (variables: TVariables) => Promise<TData>
  isPending: Readonly<ShallowRef<boolean>>
  error: Readonly<ShallowRef<unknown>>
  data: Readonly<ShallowRef<TData | undefined>>
  reset: () => void
}

export function useMutation<TData = unknown, TVariables = unknown, TContext = unknown>(
  fn: string | RpcCallable<TVariables, TData>,
  options: UseMutationOptions<TData, TVariables, TContext> = {},
): UseMutationResult<TData, TVariables> {
  const client = options.queryClient ?? getDefaultQueryClient()
  const transport = options.transport ?? client.transport
  const queue = options.offlineQueue ?? client.offlineQueue

  const isPending = shallowRef(false)
  const error = shallowRef<unknown>(null)
  const data = shallowRef<TData | undefined>(undefined)

  const resolveMethodName = (): string | null => {
    if (options.method) return options.method
    if (typeof fn === 'string') return fn
    if (typeof fn === 'function' && (fn as RpcCallable).method) {
      return (fn as RpcCallable).method ?? null
    }
    return null
  }

  const resolveTags = (result: TData, variables: TVariables): string[] => {
    if (typeof options.invalidateTags === 'function') {
      return options.invalidateTags(result, variables)
    }
    if (Array.isArray(options.invalidateTags)) {
      return options.invalidateTags
    }
    if (typeof fn === 'function' && Array.isArray((fn as RpcCallable).tags)) {
      return (fn as RpcCallable).tags ?? []
    }
    return []
  }

  const reset = () => {
    isPending.value = false
    error.value = null
    data.value = undefined
  }

  const mutateAsync = async (variables: TVariables): Promise<TData> => {
    isPending.value = true
    error.value = null
    let context: TContext | undefined

    try {
      if (options.onMutate) {
        context = await options.onMutate(variables)
      }

      const idempotencyKey =
        typeof options.idempotencyKey === 'function'
          ? options.idempotencyKey(variables)
          : (options.idempotencyKey ?? (options.offline ? generateId() : undefined))

      const isOfflineNow =
        isBrowser() && typeof navigator !== 'undefined' && navigator.onLine === false
      const methodName = resolveMethodName()

      if (options.offline && isOfflineNow) {
        if (!methodName) {
          throw new CraploadTransportError(
            'Offline mutations require an RPC method string or options.method',
            { code: 'offline_method_missing' },
          )
        }
        const staticTags = Array.isArray(options.invalidateTags)
          ? options.invalidateTags
          : undefined
        const queued = await queue.enqueue({
          method: methodName,
          params: variables,
          idempotencyKey,
          invalidateTags: staticTags,
        })
        const queuedResult = {
          queued: true,
          id: queued.id,
          idempotencyKey: queued.idempotencyKey,
        } as TData
        data.value = queuedResult
        await options.onSuccess?.(queuedResult, variables, context)
        await options.onSettled?.(queuedResult, null, variables, context)
        return queuedResult
      }

      let result: TData
      try {
        if (typeof fn === 'string') {
          result = await transport.rpc<TData>(fn, variables, { idempotencyKey })
        } else {
          result = await fn(variables)
        }
      } catch (err) {
        const looksLikeNetworkFailure =
          !(err instanceof CraploadTransportError) ||
          err.code === 'ws_closed' ||
          err.code === 'rpc_timeout'

        if (options.offline && methodName && looksLikeNetworkFailure) {
          const staticTags = Array.isArray(options.invalidateTags)
            ? options.invalidateTags
            : undefined
          const queued = await queue.enqueue({
            method: methodName,
            params: variables,
            idempotencyKey,
            invalidateTags: staticTags,
          })
          const queuedResult = {
            queued: true,
            id: queued.id,
            idempotencyKey: queued.idempotencyKey,
          } as TData
          data.value = queuedResult
          await options.onSuccess?.(queuedResult, variables, context)
          await options.onSettled?.(queuedResult, null, variables, context)
          return queuedResult
        }
        throw err
      }

      data.value = result
      const tags = resolveTags(result, variables)
      if (tags.length > 0) {
        await client.invalidateQueries(tags)
      }
      await options.onSuccess?.(result, variables, context)
      await options.onSettled?.(result, null, variables, context)
      return result
    } catch (err) {
      error.value = err
      await options.onError?.(err, variables, context)
      await options.onSettled?.(undefined, err, variables, context)
      throw err
    } finally {
      isPending.value = false
    }
  }

  const mutate = (variables: TVariables): void => {
    void mutateAsync(variables).catch(() => undefined)
  }

  return {
    mutate,
    mutateAsync,
    isPending: readonly(isPending),
    error: readonly(error),
    data: readonly(data) as Readonly<ShallowRef<TData | undefined>>,
    reset,
  }
}

export interface UseInfiniteQueryOptions<
  TPage = unknown,
  TPageParam = unknown,
  TParams extends Record<string, unknown> = Record<string, unknown>,
> {
  initialPageParam: TPageParam
  getNextPageParam: (lastPage: TPage, allPages: TPage[]) => TPageParam | null | undefined
  params?: MaybeRefOrGetter<TParams>
  pageParamKey?: string
  enabled?: MaybeRefOrGetter<boolean>
  tags?: MaybeRefOrGetter<string[]>
  selectItems?: (page: TPage) => unknown[]
  queryClient?: QueryClient
  transport?: CraploadTransport
}

export interface UseInfiniteQueryResult<TPage = unknown, TItem = unknown> {
  pages: Readonly<ShallowRef<TPage[]>>
  items: ComputedRef<TItem[]>
  fetchNextPage: () => Promise<TPage | undefined>
  hasNextPage: ComputedRef<boolean>
  isFetchingNextPage: Readonly<ShallowRef<boolean>>
  isLoading: Readonly<ShallowRef<boolean>>
  isFetching: Readonly<ShallowRef<boolean>>
  error: Readonly<ShallowRef<unknown>>
  refetch: () => Promise<void>
}

export function useInfiniteQuery<
  TPage = unknown,
  TItem = unknown,
  TPageParam = unknown,
  TParams extends Record<string, unknown> = Record<string, unknown>,
>(
  fn: string | RpcCallable<TParams & Record<string, unknown>, TPage>,
  options: UseInfiniteQueryOptions<TPage, TPageParam, TParams>,
): UseInfiniteQueryResult<TPage, TItem> {
  const client = options.queryClient ?? getDefaultQueryClient()
  const transport = options.transport ?? client.transport
  const pageParamKey = options.pageParamKey ?? 'cursor'

  const pages = shallowRef<TPage[]>([])
  const error = shallowRef<unknown>(null)
  const isLoading = shallowRef(true)
  const isFetching = shallowRef(false)
  const isFetchingNextPage = shallowRef(false)

  const items = computed<TItem[]>(() => {
    const out: TItem[] = []
    for (const page of pages.value) {
      if (options.selectItems) {
        out.push(...(options.selectItems(page) as TItem[]))
      } else if (Array.isArray(page)) {
        out.push(...(page as TItem[]))
      } else if (page && typeof page === 'object') {
        const record = page as Record<string, unknown>
        if (Array.isArray(record.items)) {
          out.push(...(record.items as TItem[]))
        } else if (Array.isArray(record.results)) {
          out.push(...(record.results as TItem[]))
        }
      }
    }
    return out
  })

  const nextPageParam = computed<TPageParam | null | undefined>(() => {
    if (pages.value.length === 0) return options.initialPageParam
    const last = pages.value[pages.value.length - 1]
    if (last === undefined) return undefined
    return options.getNextPageParam(last, pages.value)
  })

  const hasNextPage = computed(() => {
    if (pages.value.length === 0) return true
    const next = nextPageParam.value
    return next !== null && next !== undefined
  })

  const fetchPage = async (pageParam: TPageParam): Promise<TPage> => {
    const baseParams = toValue(options.params) ?? ({} as TParams)
    const merged = {
      ...baseParams,
      [pageParamKey]: pageParam,
    } as TParams & Record<string, unknown>

    if (typeof fn === 'string') {
      return transport.rpc<TPage>(fn, merged)
    }
    return fn(merged)
  }

  const refetch = async (): Promise<void> => {
    const enabled = toValue(options.enabled) ?? true
    if (!enabled) {
      isLoading.value = false
      return
    }
    isFetching.value = true
    error.value = null
    if (pages.value.length === 0) {
      isLoading.value = true
    }

    try {
      const firstPage = await fetchPage(options.initialPageParam)
      pages.value = [firstPage]
    } catch (err) {
      error.value = err
    } finally {
      isFetching.value = false
      isLoading.value = false
    }
  }

  const fetchNextPage = async (): Promise<TPage | undefined> => {
    if (!hasNextPage.value || isFetchingNextPage.value) {
      return undefined
    }
    const param = nextPageParam.value
    if (param === null || param === undefined) {
      return undefined
    }
    isFetchingNextPage.value = true
    isFetching.value = true
    error.value = null
    try {
      const page = await fetchPage(param)
      pages.value = [...pages.value, page]
      return page
    } catch (err) {
      error.value = err
      return undefined
    } finally {
      isFetchingNextPage.value = false
      isFetching.value = false
    }
  }

  watch(
    [
      () => serializeQueryKey('inf', toValue(options.params)),
      () => toValue(options.enabled) ?? true,
    ],
    ([, enabled]) => {
      if (enabled) {
        void refetch()
      } else {
        isLoading.value = false
      }
    },
    { immediate: true },
  )

  const tags = toValue(options.tags) ?? []
  const unsubInvalidate =
    tags.length > 0
      ? transport.onInvalidate((incomingTags) => {
          if (incomingTags.some((t) => tags.includes(t))) {
            void refetch()
          }
        })
      : null

  onScopeDispose(() => {
    unsubInvalidate?.()
  })

  return {
    pages: readonly(pages) as Readonly<ShallowRef<TPage[]>>,
    items,
    fetchNextPage,
    hasNextPage,
    isFetchingNextPage: readonly(isFetchingNextPage),
    isLoading: readonly(isLoading),
    isFetching: readonly(isFetching),
    error: readonly(error),
    refetch,
  }
}

export interface UseSubscriptionOptions {
  transport?: CraploadTransport
  enabled?: MaybeRefOrGetter<boolean>
}

export function useSubscription<TData = unknown>(
  channel: MaybeRefOrGetter<string>,
  onMessage?: (message: TData) => void,
  options: UseSubscriptionOptions = {},
) {
  const transport = options.transport ?? getDefaultTransport()
  const data = shallowRef<TData | undefined>(undefined)
  const isActive = shallowRef(false)

  let unsub: (() => void) | null = null

  const unsubscribe = () => {
    if (unsub) {
      unsub()
      unsub = null
    }
    isActive.value = false
  }

  const isConnected = computed(() => transport.isConnected.value && isActive.value)

  watch(
    [() => toValue(channel), () => toValue(options.enabled) ?? true],
    ([chan, enabled]) => {
      unsubscribe()
      if (!enabled || !chan) return
      isActive.value = true
      unsub = transport.subscribe(chan, (payload) => {
        data.value = payload as TData
        onMessage?.(payload as TData)
      })
    },
    { immediate: true },
  )

  onScopeDispose(() => {
    unsubscribe()
  })

  return {
    data: readonly(data) as Readonly<ShallowRef<TData | undefined>>,
    isConnected,
    unsubscribe,
  }
}
