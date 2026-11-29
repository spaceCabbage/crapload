import {
  computed,
  createApp,
  createSSRApp,
  defineComponent,
  h,
  nextTick,
  readonly,
  shallowRef,
  type App,
  type Component,
  type PropType,
} from 'vue'
import { applyHeadToDocument } from './composables'
import {
  isBrowser,
  PageContextKey,
  QueryClientKey,
  readCsrfToken,
  safeInject,
  TransportKey,
  type PageContextValue,
  type PagePayload,
} from './context'
import { createQueryClient, type QueryClient } from './query'
import { createTransport, type CraploadTransport } from './transport'

export type HttpVisitMethod = 'get' | 'post' | 'put' | 'patch' | 'delete'

export interface VisitOptions {
  method?: HttpVisitMethod | Uppercase<HttpVisitMethod>
  data?: unknown
  headers?: Record<string, string>
  replace?: boolean
  preserveScroll?: boolean
  preserveState?: boolean
  only?: string[]
  viewTransition?: boolean
  onBefore?: () => boolean | void
  onStart?: () => void
  onFinish?: () => void
  onSuccess?: (page: PagePayload) => void
  onError?: (error: unknown) => void
}

interface HistoryPageState {
  __crapload: true
  page: PagePayload
  scrollX: number
  scrollY: number
}

type RouterEvent = 'start' | 'finish' | 'navigate' | 'error'
type RouterListener = (payload?: unknown) => void

export function readInitialPage(elementId = '__crapload_page__'): PagePayload | null {
  if (!isBrowser()) return null
  const el = document.getElementById(elementId)
  if (!el || !el.textContent) return null
  try {
    return JSON.parse(el.textContent) as PagePayload
  } catch {
    return null
  }
}

function isExternalHref(href: string): boolean {
  if (!isBrowser()) return false
  if (href.startsWith('mailto:') || href.startsWith('tel:') || href.startsWith('javascript:')) {
    return true
  }
  try {
    const target = new URL(href, window.location.origin)
    return target.origin !== window.location.origin
  } catch {
    return false
  }
}

export class CraploadRouter {
  readonly currentPage = shallowRef<PagePayload>({
    component: '',
    props: {},
    url: isBrowser() ? window.location.pathname + window.location.search : '/',
  })
  readonly isNavigating = shallowRef<boolean>(false)

  private readonly listeners = new Map<RouterEvent, Set<RouterListener>>()
  private popstateBound = false
  private activeController: AbortController | null = null

  constructor(initialPage?: PagePayload | null) {
    if (initialPage) {
      this.currentPage.value = initialPage
    } else if (isBrowser()) {
      const fromDom = readInitialPage()
      if (fromDom) {
        this.currentPage.value = fromDom
      }
    }
    this.bindPopstate()
  }

  get page() {
    return readonly(this.currentPage)
  }

  setInitialPage(page: PagePayload): void {
    this.currentPage.value = page
    if (isBrowser() && window.history && typeof window.history.replaceState === 'function') {
      const state: HistoryPageState = {
        __crapload: true,
        page,
        scrollX: window.scrollX,
        scrollY: window.scrollY,
      }
      window.history.replaceState(state, '', page.url || window.location.href)
    }
    if (page.head && isBrowser()) {
      applyHeadToDocument(page.head)
    }
  }

  on(event: RouterEvent, listener: RouterListener): () => void {
    let set = this.listeners.get(event)
    if (!set) {
      set = new Set()
      this.listeners.set(event, set)
    }
    set.add(listener)
    return () => {
      set?.delete(listener)
    }
  }

  private emit(event: RouterEvent, payload?: unknown): void {
    const set = this.listeners.get(event)
    if (!set) return
    for (const listener of set) {
      try {
        listener(payload)
      } catch {
        // Isolate listener errors
      }
    }
  }

  private saveCurrentScroll(): void {
    if (!isBrowser() || !window.history || typeof window.history.replaceState !== 'function') return
    const existing = window.history.state as Partial<HistoryPageState> | null
    const nextState: HistoryPageState = {
      __crapload: true,
      page: existing?.page ?? this.currentPage.value,
      scrollX: window.scrollX,
      scrollY: window.scrollY,
    }
    window.history.replaceState(nextState, '', window.location.href)
  }

  private async applyPageUpdate(
    nextPage: PagePayload,
    options: {
      replace?: boolean
      preserveScroll?: boolean
      viewTransition?: boolean
      pushHistory?: boolean
      scrollTo?: { x: number; y: number }
    },
  ): Promise<void> {
    const commit = async () => {
      this.currentPage.value = nextPage
      if (nextPage.head && isBrowser()) {
        applyHeadToDocument(nextPage.head)
      }
      await nextTick()
    }

    const docWithVT = isBrowser()
      ? (document as Document & {
          startViewTransition?: (cb: () => Promise<void> | void) => { finished: Promise<void> }
        })
      : null

    if (
      options.viewTransition !== false &&
      docWithVT &&
      typeof docWithVT.startViewTransition === 'function'
    ) {
      const transition = docWithVT.startViewTransition(commit)
      await transition.finished.catch(() => undefined)
    } else {
      await commit()
    }

    if (isBrowser() && options.pushHistory !== false) {
      const state: HistoryPageState = {
        __crapload: true,
        page: nextPage,
        scrollX: 0,
        scrollY: 0,
      }
      if (options.replace) {
        window.history.replaceState(state, '', nextPage.url)
      } else {
        window.history.pushState(state, '', nextPage.url)
      }
    }

    if (isBrowser()) {
      if (options.scrollTo) {
        window.scrollTo(options.scrollTo.x, options.scrollTo.y)
      } else if (!options.preserveScroll) {
        window.scrollTo(0, 0)
      }
    }

    this.emit('navigate', nextPage)
  }

  async visit(url: string, options: VisitOptions = {}): Promise<PagePayload | null> {
    if (!isBrowser()) {
      return null
    }

    if (options.onBefore && options.onBefore() === false) {
      return null
    }

    if (isExternalHref(url)) {
      window.location.assign(url)
      return null
    }

    this.activeController?.abort()
    const controller = new AbortController()
    this.activeController = controller

    const method = (options.method ?? 'get').toUpperCase()
    const headers: Record<string, string> = {
      Accept: 'application/json',
      'X-Crapload-Page': 'true',
      ...(options.headers ?? {}),
    }

    if (this.currentPage.value.version) {
      headers['X-Crapload-Version'] = this.currentPage.value.version
    }

    if (options.only && options.only.length > 0) {
      headers['X-Crapload-Partial-Data'] = options.only.join(',')
      headers['X-Crapload-Partial-Component'] = this.currentPage.value.component
    }

    let requestUrl = url
    let body: BodyInit | undefined

    if (method === 'GET') {
      if (options.data && typeof options.data === 'object') {
        const parsed = new URL(url, window.location.origin)
        for (const [k, v] of Object.entries(options.data as Record<string, unknown>)) {
          if (v !== undefined && v !== null) {
            parsed.searchParams.set(k, String(v))
          }
        }
        requestUrl = parsed.pathname + parsed.search + parsed.hash
      }
    } else {
      const csrf = readCsrfToken('csrftoken')
      if (csrf) {
        headers['X-CSRF-Token'] = csrf
      }
      if (options.data instanceof FormData) {
        body = options.data
      } else if (options.data !== undefined) {
        headers['Content-Type'] = 'application/json'
        body = JSON.stringify(options.data)
      }
    }

    if (!options.replace) {
      this.saveCurrentScroll()
    }

    this.isNavigating.value = true
    options.onStart?.()
    this.emit('start', { url: requestUrl, method })

    try {
      const response = await fetch(requestUrl, {
        method,
        credentials: 'same-origin',
        headers,
        body,
        signal: controller.signal,
      })

      const redirectLocation = response.headers.get('X-Crapload-Location')
      if (redirectLocation) {
        window.location.assign(redirectLocation)
        return null
      }

      const contentType = response.headers.get('content-type') ?? ''
      if (!contentType.includes('application/json')) {
        if (response.redirected) {
          window.location.assign(response.url)
        } else {
          window.location.assign(requestUrl)
        }
        return null
      }

      const payload = (await response.json()) as PagePayload
      if (!response.ok) {
        options.onError?.(payload)
        this.emit('error', payload)
        return null
      }

      const mergedPage: PagePayload =
        options.only &&
        options.only.length > 0 &&
        payload.component === this.currentPage.value.component
          ? {
              ...payload,
              props: {
                ...this.currentPage.value.props,
                ...payload.props,
              },
            }
          : payload

      if (!mergedPage.url) {
        mergedPage.url = requestUrl
      }

      await this.applyPageUpdate(mergedPage, {
        replace: options.replace ?? method !== 'GET',
        preserveScroll: options.preserveScroll,
        viewTransition: options.viewTransition,
      })

      options.onSuccess?.(mergedPage)
      return mergedPage
    } catch (err) {
      if ((err as { name?: string })?.name === 'AbortError') {
        return null
      }
      options.onError?.(err)
      this.emit('error', err)
      return null
    } finally {
      if (this.activeController === controller) {
        this.activeController = null
      }
      this.isNavigating.value = false
      options.onFinish?.()
      this.emit('finish')
    }
  }

  async reload(
    options: Omit<VisitOptions, 'method' | 'replace'> = {},
  ): Promise<PagePayload | null> {
    const url = isBrowser()
      ? window.location.pathname + window.location.search + window.location.hash
      : this.currentPage.value.url
    return this.visit(url, {
      preserveScroll: true,
      preserveState: true,
      ...options,
      method: 'get',
      replace: true,
    })
  }

  back(): void {
    if (isBrowser()) window.history.back()
  }

  forward(): void {
    if (isBrowser()) window.history.forward()
  }

  bindPopstate(): void {
    if (!isBrowser() || this.popstateBound) return
    this.popstateBound = true
    window.addEventListener('popstate', (event: PopStateEvent) => {
      const state = event.state as Partial<HistoryPageState> | null
      if (state?.__crapload && state.page) {
        void this.applyPageUpdate(state.page, {
          pushHistory: false,
          viewTransition: true,
          scrollTo: {
            x: state.scrollX ?? 0,
            y: state.scrollY ?? 0,
          },
        })
      } else {
        const currentUrl = window.location.pathname + window.location.search + window.location.hash
        void this.visit(currentUrl, { replace: true, preserveScroll: false })
      }
    })
  }
}

export const router = new CraploadRouter()

export function usePage<TProps extends Record<string, unknown> = Record<string, unknown>>() {
  const ctx = safeInject(PageContextKey)
  const pageRef = ctx ? ctx.page : router.page
  const props = computed(() => pageRef.value.props as TProps)
  const url = computed(() => pageRef.value.url)
  const component = computed(() => pageRef.value.component)
  return {
    page: pageRef,
    props,
    url,
    component,
  }
}

export const Link = defineComponent({
  name: 'CraploadLink',
  props: {
    href: {
      type: String,
      required: true,
    },
    method: {
      type: String as PropType<HttpVisitMethod>,
      default: 'get',
    },
    data: {
      type: Object as PropType<Record<string, unknown>>,
      default: undefined,
    },
    replace: {
      type: Boolean,
      default: false,
    },
    preserveScroll: {
      type: Boolean,
      default: false,
    },
    preserveState: {
      type: Boolean,
      default: false,
    },
    only: {
      type: Array as PropType<string[]>,
      default: undefined,
    },
    headers: {
      type: Object as PropType<Record<string, string>>,
      default: undefined,
    },
    viewTransition: {
      type: Boolean,
      default: true,
    },
    as: {
      type: String,
      default: 'a',
    },
  },
  setup(props, { slots, attrs }) {
    const onClick = (ev: MouseEvent) => {
      if (
        ev.defaultPrevented ||
        ev.button !== 0 ||
        ev.metaKey ||
        ev.ctrlKey ||
        ev.shiftKey ||
        ev.altKey
      ) {
        return
      }
      if (attrs.target === '_blank' || isExternalHref(props.href)) {
        return
      }
      ev.preventDefault()
      void router.visit(props.href, {
        method: props.method,
        data: props.data,
        replace: props.replace,
        preserveScroll: props.preserveScroll,
        preserveState: props.preserveState,
        only: props.only,
        headers: props.headers,
        viewTransition: props.viewTransition,
      })
    }

    return () => {
      const tag = props.as
      const elementProps: Record<string, unknown> = {
        ...attrs,
        onClick,
      }
      if (tag === 'a') {
        elementProps.href = props.href
      }
      return h(tag, elementProps, slots.default?.())
    }
  },
})

export type PageLoader = Component | (() => Promise<Component | { default: Component }>)
export type PagesRegistry = Record<string, PageLoader>

export interface CreateCraploadAppOptions {
  pages: PagesRegistry
  rootComponent?: Component
  rootId?: string
  resolve?: (name: string, pages: PagesRegistry) => PageLoader | Promise<Component>
  setup?: (ctx: {
    app: App
    router: CraploadRouter
    transport: CraploadTransport
    queryClient: QueryClient
  }) => void
  transport?: CraploadTransport
  queryClient?: QueryClient
  initialPage?: PagePayload
  hydrate?: boolean
  autoMount?: boolean
}

export async function resolvePageComponent(name: string, pages: PagesRegistry): Promise<Component> {
  const candidates = [
    name,
    `${name}.vue`,
    `./pages/${name}.vue`,
    `./src/pages/${name}.vue`,
    `/src/pages/${name}.vue`,
    `./${name}.vue`,
  ]

  let loader: PageLoader | undefined
  for (const key of candidates) {
    if (key in pages) {
      loader = pages[key]
      break
    }
  }

  if (!loader) {
    const suffix = `/${name}.vue`
    const foundKey = Object.keys(pages).find((k) => k === name || k.endsWith(suffix))
    if (foundKey) loader = pages[foundKey]
  }

  if (!loader) {
    throw new Error(`Page component "${name}" not found in pages registry`)
  }

  if (typeof loader === 'function') {
    const loaded = await (loader as () => Promise<Component | { default: Component }>)()
    return 'default' in loaded ? loaded.default : loaded
  }
  return loader
}

export async function createCraploadApp(options: CreateCraploadAppOptions) {
  const rootId = options.rootId ?? 'app'
  const initialPage = options.initialPage ??
    readInitialPage() ?? {
      component: '',
      props: {},
      url: isBrowser() ? window.location.pathname + window.location.search : '/',
    }

  router.setInitialPage(initialPage)

  const transport = options.transport ?? createTransport({ autoConnect: isBrowser() })
  const queryClient = options.queryClient ?? createQueryClient({ transport })

  const activeComponent = shallowRef<Component | null>(null)

  const loadComponent = async (name: string) => {
    if (!name) return
    if (options.resolve) {
      const resolved = await options.resolve(name, options.pages)
      activeComponent.value =
        typeof resolved === 'function' ? await (resolved as () => Promise<Component>)() : resolved
    } else {
      activeComponent.value = await resolvePageComponent(name, options.pages)
    }
  }

  if (initialPage.component) {
    await loadComponent(initialPage.component)
  }

  router.on('navigate', (next) => {
    const page = next as PagePayload | undefined
    if (page?.component) {
      void loadComponent(page.component)
    }
  })

  const RootShell = defineComponent({
    name: 'CraploadRoot',
    setup() {
      return () => {
        const pageVNode = activeComponent.value
          ? h(activeComponent.value, {
              key: router.currentPage.value.url,
              ...router.currentPage.value.props,
            })
          : null
        if (options.rootComponent) {
          return h(options.rootComponent, null, { default: () => pageVNode })
        }
        return pageVNode
      }
    },
  })

  const rootEl = isBrowser() ? document.getElementById(rootId) : null
  const shouldHydrate = options.hydrate ?? Boolean(rootEl && rootEl.children.length > 0)

  const app = shouldHydrate ? createSSRApp(RootShell) : createApp(RootShell)

  const pageContext: PageContextValue = {
    page: router.page,
    setPage: (next) => {
      router.currentPage.value = next
    },
  }

  app.provide(PageContextKey, pageContext)
  app.provide(TransportKey, transport)
  app.provide(QueryClientKey, queryClient)

  options.setup?.({ app, router, transport, queryClient })

  const mount = (selector = `#${rootId}`) => {
    if (isBrowser()) {
      app.mount(selector)
    }
  }

  if (options.autoMount !== false && isBrowser() && rootEl) {
    mount(`#${rootId}`)
  }

  return {
    app,
    router,
    transport,
    queryClient,
    mount,
  }
}
