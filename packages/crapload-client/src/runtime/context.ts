import {
  getCurrentInstance,
  inject,
  type DeepReadonly,
  type InjectionKey,
  type ShallowRef,
} from 'vue'

export interface HeadMetaTag {
  name?: string
  property?: string
  httpEquiv?: string
  content: string
}

export interface HeadLinkTag {
  rel: string
  href: string
  hreflang?: string
  type?: string
  sizes?: string
  media?: string
}

export interface HeadMeta {
  title?: string
  titleTemplate?: string | ((title: string) => string)
  description?: string
  canonical?: string
  robots?: string
  og?: Record<string, string | undefined>
  twitter?: Record<string, string | undefined>
  meta?: HeadMetaTag[]
  link?: HeadLinkTag[]
  jsonLd?: Record<string, unknown> | Record<string, unknown>[]
}

export interface HeadCollector {
  entries: HeadMeta[]
  push: (meta: HeadMeta) => void
  resolve: () => HeadMeta
}

export interface PagePayload<TProps extends Record<string, unknown> = Record<string, unknown>> {
  component: string
  props: TProps
  url: string
  version?: string
  head?: HeadMeta
}

export interface PageContextValue {
  page: DeepReadonly<ShallowRef<PagePayload>>
  setPage: (next: PagePayload) => void
}

export const PageContextKey: InjectionKey<PageContextValue> = Symbol('crapload:page')
export const HeadKey: InjectionKey<HeadCollector> = Symbol('crapload:head')
export const TransportKey: InjectionKey<unknown> = Symbol('crapload:transport')
export const QueryClientKey: InjectionKey<unknown> = Symbol('crapload:query-client')
export const AuthKey: InjectionKey<unknown> = Symbol('crapload:auth')
export const I18nKey: InjectionKey<unknown> = Symbol('crapload:i18n')

export function isBrowser(): boolean {
  return typeof window !== 'undefined' && typeof document !== 'undefined'
}

export function readCookie(name: string): string | null {
  if (!isBrowser() || !document.cookie) {
    return null
  }
  const encodedName = `${encodeURIComponent(name)}=`
  const parts = document.cookie.split(';')
  for (const part of parts) {
    const trimmed = part.trim()
    if (trimmed.startsWith(encodedName)) {
      const raw = trimmed.slice(encodedName.length)
      try {
        return decodeURIComponent(raw)
      } catch {
        return raw
      }
    }
  }
  return null
}

export function readCsrfToken(cookieName = 'csrftoken'): string | null {
  return readCookie(cookieName)
}

export function generateId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID()
  }
  const rand = Math.random().toString(36).slice(2, 10)
  return `${Date.now().toString(36)}-${rand}`
}

export function escapeHtml(value: string): string {
  return value
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
}

export function safeInject<T>(key: InjectionKey<T>): T | undefined {
  if (!getCurrentInstance()) {
    return undefined
  }
  try {
    return inject(key, undefined)
  } catch {
    return undefined
  }
}
