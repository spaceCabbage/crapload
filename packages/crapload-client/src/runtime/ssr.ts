import {
  createSSRApp,
  defineComponent,
  h,
  readonly,
  shallowRef,
  type App,
  type Component,
} from 'vue'
import { renderToString } from 'vue/server-renderer'
import {
  createAuthStore,
  createHeadCollector,
  createI18nStore,
  renderHeadToString,
  type AuthState,
  type LocaleCatalog,
} from './composables'
import {
  AuthKey,
  HeadKey,
  I18nKey,
  PageContextKey,
  QueryClientKey,
  TransportKey,
  type HeadMeta,
  type PageContextValue,
  type PagePayload,
} from './context'
import { resolvePageComponent, type PagesRegistry } from './navigation'
import { createQueryClient } from './query'
import { createTransport } from './transport'

export interface RenderPageInput {
  component: Component | string
  props?: Record<string, unknown>
  head?: HeadMeta
  url?: string
  version?: string
  pages?: PagesRegistry
  resolve?: (name: string) => Component | Promise<Component>
  setup?: (app: App, payload: PagePayload) => void
}

export interface RenderPageOutput {
  html: string
  headHtml: string
  stateJson: string
}

export async function renderPage(input: RenderPageInput): Promise<RenderPageOutput> {
  const url = input.url ?? '/'
  const props = input.props ?? {}

  let resolvedComponent: Component
  let componentName: string

  if (typeof input.component === 'string') {
    componentName = input.component
    if (input.resolve) {
      resolvedComponent = await input.resolve(componentName)
    } else if (input.pages) {
      resolvedComponent = await resolvePageComponent(componentName, input.pages)
    } else {
      throw new Error(`Cannot resolve string component "${componentName}" without pages or resolve`)
    }
  } else {
    resolvedComponent = input.component
    componentName =
      (input.component as { name?: string; __name?: string }).name ??
      (input.component as { __name?: string }).__name ??
      'Page'
  }

  const payload: PagePayload = {
    component: componentName,
    props,
    url,
    version: input.version,
    head: input.head,
  }

  const pageRef = shallowRef<PagePayload>(payload)
  const pageContext: PageContextValue = {
    page: readonly(pageRef),
    setPage: (next) => {
      pageRef.value = next
    },
  }

  const headCollector = createHeadCollector(input.head)
  const transport = createTransport({ autoConnect: false })
  const queryClient = createQueryClient({ transport })

  const rawAuth =
    (props.auth as Partial<AuthState> | undefined) ??
    ('user' in props ? { user: props.user as AuthState['user'] } : undefined)
  const authStore = createAuthStore(rawAuth)

  const rawI18n = props.i18n as { locale?: string; messages?: LocaleCatalog } | undefined
  const i18nStore = createI18nStore(rawI18n?.messages ?? {}, {
    locale: rawI18n?.locale ?? 'en',
  })

  const RootWrapper = defineComponent({
    name: 'CraploadSSRRoot',
    setup() {
      return () => h(resolvedComponent, props)
    },
  })

  const app = createSSRApp(RootWrapper)
  app.provide(PageContextKey, pageContext)
  app.provide(HeadKey, headCollector)
  app.provide(TransportKey, transport)
  app.provide(QueryClientKey, queryClient)
  app.provide(AuthKey, authStore)
  app.provide(I18nKey, i18nStore)

  input.setup?.(app, payload)

  try {
    const html = await renderToString(app)
    const resolvedHead = headCollector.resolve()
    const headHtml = renderHeadToString(resolvedHead)
    const stateJson = JSON.stringify({
      ...payload,
      head: resolvedHead,
    }).replace(/</g, '\\u003c')

    return {
      html,
      headHtml,
      stateJson,
    }
  } finally {
    queryClient.destroy()
    transport.destroy()
  }
}

export interface SSRServerOptions {
  pages?: PagesRegistry
  resolve?: (name: string) => Component | Promise<Component>
  setup?: (app: App, payload: PagePayload) => void
  port?: number
  hostname?: string
}

interface BunServerInstance {
  port: number
  hostname: string
  stop(closeActiveConnections?: boolean): void
}

interface BunRuntimeLike {
  env?: Record<string, string | undefined>
  serve(options: {
    port?: number
    hostname?: string
    fetch: (request: Request) => Response | Promise<Response>
  }): BunServerInstance
}

function jsonResponse(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json; charset=utf-8' },
  })
}

export function createSSRHandler(options: Omit<SSRServerOptions, 'port' | 'hostname'> = {}) {
  return async (request: Request): Promise<Response> => {
    const reqUrl = new URL(request.url)

    if (request.method === 'GET' && reqUrl.pathname === '/health') {
      return jsonResponse({ status: 'ok', runtime: 'bun' })
    }

    if (request.method === 'POST' && reqUrl.pathname === '/render') {
      let body: {
        component?: string
        props?: Record<string, unknown>
        head?: HeadMeta
        url?: string
        version?: string
      }
      try {
        body = (await request.json()) as typeof body
      } catch {
        return jsonResponse({ error: 'Invalid JSON payload', code: 'bad_request' }, 400)
      }

      if (!body || typeof body.component !== 'string' || !body.component) {
        return jsonResponse({ error: 'Missing "component" name', code: 'bad_request' }, 400)
      }

      try {
        const rendered = await renderPage({
          component: body.component,
          props: body.props ?? {},
          head: body.head,
          url: body.url ?? '/',
          version: body.version,
          pages: options.pages,
          resolve: options.resolve,
          setup: options.setup,
        })
        return jsonResponse(rendered, 200)
      } catch (err) {
        const message = err instanceof Error ? err.message : 'SSR render failure'
        const status = message.includes('not found') ? 404 : 500
        return jsonResponse({ error: message, code: 'ssr_error' }, status)
      }
    }

    return jsonResponse({ error: 'Not found', code: 'not_found' }, 404)
  }
}

export function startSSRServer(options: SSRServerOptions = {}): BunServerInstance {
  const bun = (globalThis as { Bun?: BunRuntimeLike }).Bun
  if (!bun || typeof bun.serve !== 'function') {
    throw new Error('startSSRServer requires the Bun runtime')
  }

  const port = options.port ?? Number(bun.env?.SSR_PORT ?? 4173)
  const hostname = options.hostname ?? bun.env?.SSR_HOST ?? '127.0.0.1'
  const handler = createSSRHandler(options)

  return bun.serve({
    port,
    hostname,
    fetch: handler,
  })
}

const isEntrypoint = Boolean((import.meta as { main?: boolean }).main)
if (isEntrypoint) {
  const server = startSSRServer()
  console.log(`Crapload Bun SSR listening on http://${server.hostname}:${server.port}`)
}
