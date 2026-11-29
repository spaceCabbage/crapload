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
import {
  AuthKey,
  escapeHtml,
  HeadKey,
  I18nKey,
  isBrowser,
  PageContextKey,
  safeInject,
  type HeadCollector,
  type HeadMeta,
  type PageContextValue,
} from './context'

// ---------------------------------------------------------------------------
// 1. Auth
// ---------------------------------------------------------------------------

export interface AuthUser {
  id: string | number
  email?: string
  name?: string
  username?: string
  avatar?: string
  isSuperuser?: boolean
  is_superuser?: boolean
  permissions?: string[]
  groups?: string[]
  [key: string]: unknown
}

export interface AuthState<TUser extends AuthUser = AuthUser> {
  user: TUser | null
  permissions: string[]
  groups: string[]
}

const globalAuthUser = shallowRef<AuthUser | null>(null)
const globalAuthPerms = shallowRef<string[]>([])
const globalAuthGroups = shallowRef<string[]>([])

function readAuthFromPageProps(pageCtx: PageContextValue | undefined): AuthState | null {
  const props = pageCtx?.page.value.props
  if (!props) return null

  const authProp = props.auth as Partial<AuthState> | undefined
  if (authProp && typeof authProp === 'object') {
    const user = (authProp.user as AuthUser | null | undefined) ?? null
    const perms = Array.isArray(authProp.permissions)
      ? authProp.permissions
      : Array.isArray(user?.permissions)
        ? user.permissions
        : []
    const groups = Array.isArray(authProp.groups)
      ? authProp.groups
      : Array.isArray(user?.groups)
        ? user.groups
        : []
    return { user, permissions: perms, groups }
  }

  if ('user' in props) {
    const user = (props.user as AuthUser | null | undefined) ?? null
    return {
      user,
      permissions: Array.isArray(user?.permissions) ? user.permissions : [],
      groups: Array.isArray(user?.groups) ? user.groups : [],
    }
  }

  return null
}

export function createAuthStore<TUser extends AuthUser = AuthUser>(
  initial?: Partial<AuthState<TUser>>,
) {
  const user = shallowRef<TUser | null>(initial?.user ?? null)
  const permissions = shallowRef<string[]>(initial?.permissions ?? initial?.user?.permissions ?? [])
  const groups = shallowRef<string[]>(initial?.groups ?? initial?.user?.groups ?? [])

  const setAuth = (next: Partial<AuthState<TUser>> | null) => {
    if (!next) {
      user.value = null
      permissions.value = []
      groups.value = []
      return
    }
    if ('user' in next) {
      user.value = next.user ?? null
    }
    permissions.value = next.permissions ?? next.user?.permissions ?? []
    groups.value = next.groups ?? next.user?.groups ?? []
  }

  return { user, permissions, groups, setAuth }
}

export function useAuth<TUser extends AuthUser = AuthUser>() {
  const injectedStore = safeInject(AuthKey) as ReturnType<typeof createAuthStore<TUser>> | undefined
  const pageCtx = safeInject(PageContextKey)

  const userRef = injectedStore ? injectedStore.user : (globalAuthUser as ShallowRef<TUser | null>)
  const permsRef = injectedStore ? injectedStore.permissions : globalAuthPerms
  const groupsRef = injectedStore ? injectedStore.groups : globalAuthGroups

  const pageAuth = computed(() => readAuthFromPageProps(pageCtx))

  const user = computed<TUser | null>(() => {
    if (userRef.value !== null) return userRef.value
    return (pageAuth.value?.user as TUser | null | undefined) ?? null
  })

  const permissions = computed<string[]>(() => {
    if (permsRef.value.length > 0) return permsRef.value
    return pageAuth.value?.permissions ?? user.value?.permissions ?? []
  })

  const groups = computed<string[]>(() => {
    if (groupsRef.value.length > 0) return groupsRef.value
    return pageAuth.value?.groups ?? user.value?.groups ?? []
  })

  const isAuthenticated = computed(() => user.value !== null)

  const hasPerm = (perm: string): boolean => {
    const current = user.value
    if (current && (current.isSuperuser || current.is_superuser)) return true
    return permissions.value.includes(perm)
  }

  const hasGroup = (group: string): boolean => {
    return groups.value.includes(group)
  }

  const setAuth = (next: Partial<AuthState<TUser>> | null) => {
    if (injectedStore) {
      injectedStore.setAuth(next)
      return
    }
    if (!next) {
      globalAuthUser.value = null
      globalAuthPerms.value = []
      globalAuthGroups.value = []
      return
    }
    if ('user' in next) globalAuthUser.value = next.user ?? null
    globalAuthPerms.value = next.permissions ?? next.user?.permissions ?? []
    globalAuthGroups.value = next.groups ?? next.user?.groups ?? []
  }

  return {
    user,
    isAuthenticated,
    permissions,
    groups,
    hasPerm,
    hasGroup,
    setAuth,
  }
}

// ---------------------------------------------------------------------------
// 2. Head & SEO (Client DOM + SSR Collector)
// ---------------------------------------------------------------------------

export function mergeHeadMeta(entries: HeadMeta[]): HeadMeta {
  const merged: HeadMeta = {}
  const og: Record<string, string | undefined> = {}
  const twitter: Record<string, string | undefined> = {}
  const metaList = new Map<string, NonNullable<HeadMeta['meta']>[number]>()
  const linkList = new Map<string, NonNullable<HeadMeta['link']>[number]>()
  const jsonLdList: Record<string, unknown>[] = []

  for (const entry of entries) {
    if (entry.title !== undefined) merged.title = entry.title
    if (entry.titleTemplate !== undefined) merged.titleTemplate = entry.titleTemplate
    if (entry.description !== undefined) merged.description = entry.description
    if (entry.canonical !== undefined) merged.canonical = entry.canonical
    if (entry.robots !== undefined) merged.robots = entry.robots
    if (entry.og) Object.assign(og, entry.og)
    if (entry.twitter) Object.assign(twitter, entry.twitter)

    if (entry.meta) {
      for (const m of entry.meta) {
        const key = m.name
          ? `name:${m.name}`
          : m.property
            ? `prop:${m.property}`
            : `http:${m.httpEquiv ?? ''}`
        metaList.set(key, m)
      }
    }

    if (entry.link) {
      for (const l of entry.link) {
        linkList.set(`${l.rel}:${l.hreflang ?? ''}:${l.href}`, l)
      }
    }

    if (entry.jsonLd) {
      if (Array.isArray(entry.jsonLd)) {
        jsonLdList.push(...entry.jsonLd)
      } else {
        jsonLdList.push(entry.jsonLd)
      }
    }
  }

  if (Object.keys(og).length > 0) merged.og = og
  if (Object.keys(twitter).length > 0) merged.twitter = twitter
  if (metaList.size > 0) merged.meta = Array.from(metaList.values())
  if (linkList.size > 0) merged.link = Array.from(linkList.values())
  if (jsonLdList.length > 0) merged.jsonLd = jsonLdList.length === 1 ? jsonLdList[0] : jsonLdList

  return merged
}

export function resolveTitle(meta: HeadMeta): string | undefined {
  if (!meta.title) return undefined
  if (!meta.titleTemplate) return meta.title
  if (typeof meta.titleTemplate === 'function') return meta.titleTemplate(meta.title)
  return meta.titleTemplate.replace('%s', meta.title)
}

export function createHeadCollector(initial?: HeadMeta): HeadCollector {
  const entries: HeadMeta[] = initial ? [initial] : []
  return {
    entries,
    push(meta: HeadMeta) {
      entries.push(meta)
    },
    resolve() {
      return mergeHeadMeta(entries)
    },
  }
}

export function renderHeadToString(meta: HeadMeta): string {
  const tags: string[] = []
  const resolvedTitle = resolveTitle(meta)
  if (resolvedTitle) {
    tags.push(`<title>${escapeHtml(resolvedTitle)}</title>`)
  }
  if (meta.description) {
    tags.push(
      `<meta name="description" content="${escapeHtml(meta.description)}" data-crapload-head="true">`,
    )
  }
  if (meta.robots) {
    tags.push(`<meta name="robots" content="${escapeHtml(meta.robots)}" data-crapload-head="true">`)
  }
  if (meta.canonical) {
    tags.push(
      `<link rel="canonical" href="${escapeHtml(meta.canonical)}" data-crapload-head="true">`,
    )
  }
  if (meta.og) {
    for (const [k, v] of Object.entries(meta.og)) {
      if (v !== undefined) {
        const prop = k.startsWith('og:') ? k : `og:${k}`
        tags.push(
          `<meta property="${escapeHtml(prop)}" content="${escapeHtml(v)}" data-crapload-head="true">`,
        )
      }
    }
  }
  if (meta.twitter) {
    for (const [k, v] of Object.entries(meta.twitter)) {
      if (v !== undefined) {
        const name = k.startsWith('twitter:') ? k : `twitter:${k}`
        tags.push(
          `<meta name="${escapeHtml(name)}" content="${escapeHtml(v)}" data-crapload-head="true">`,
        )
      }
    }
  }
  if (meta.meta) {
    for (const m of meta.meta) {
      const attrs: string[] = []
      if (m.name) attrs.push(`name="${escapeHtml(m.name)}"`)
      if (m.property) attrs.push(`property="${escapeHtml(m.property)}"`)
      if (m.httpEquiv) attrs.push(`http-equiv="${escapeHtml(m.httpEquiv)}"`)
      attrs.push(`content="${escapeHtml(m.content)}"`)
      tags.push(`<meta ${attrs.join(' ')} data-crapload-head="true">`)
    }
  }
  if (meta.link) {
    for (const l of meta.link) {
      const attrs = [`rel="${escapeHtml(l.rel)}"`, `href="${escapeHtml(l.href)}"`]
      if (l.hreflang) attrs.push(`hreflang="${escapeHtml(l.hreflang)}"`)
      if (l.type) attrs.push(`type="${escapeHtml(l.type)}"`)
      if (l.sizes) attrs.push(`sizes="${escapeHtml(l.sizes)}"`)
      if (l.media) attrs.push(`media="${escapeHtml(l.media)}"`)
      tags.push(`<link ${attrs.join(' ')} data-crapload-head="true">`)
    }
  }
  if (meta.jsonLd) {
    const json = JSON.stringify(meta.jsonLd).replace(/</g, '\\u003c')
    tags.push(`<script type="application/ld+json" data-crapload-head="true">${json}</script>`)
  }
  return tags.join('\n')
}

export function applyHeadToDocument(meta: HeadMeta): void {
  if (!isBrowser()) return

  const resolvedTitle = resolveTitle(meta)
  if (resolvedTitle !== undefined) {
    document.title = resolvedTitle
  }

  const head = document.head
  if (!head) return

  head.querySelectorAll('[data-crapload-head="true"]').forEach((el) => el.remove())

  const appendMeta = (attrs: Record<string, string>) => {
    const el = document.createElement('meta')
    el.setAttribute('data-crapload-head', 'true')
    for (const [k, v] of Object.entries(attrs)) {
      el.setAttribute(k, v)
    }
    head.appendChild(el)
  }

  const appendLink = (attrs: Record<string, string>) => {
    const el = document.createElement('link')
    el.setAttribute('data-crapload-head', 'true')
    for (const [k, v] of Object.entries(attrs)) {
      el.setAttribute(k, v)
    }
    head.appendChild(el)
  }

  if (meta.description) appendMeta({ name: 'description', content: meta.description })
  if (meta.robots) appendMeta({ name: 'robots', content: meta.robots })
  if (meta.canonical) appendLink({ rel: 'canonical', href: meta.canonical })

  if (meta.og) {
    for (const [k, v] of Object.entries(meta.og)) {
      if (v !== undefined) {
        appendMeta({ property: k.startsWith('og:') ? k : `og:${k}`, content: v })
      }
    }
  }

  if (meta.twitter) {
    for (const [k, v] of Object.entries(meta.twitter)) {
      if (v !== undefined) {
        appendMeta({ name: k.startsWith('twitter:') ? k : `twitter:${k}`, content: v })
      }
    }
  }

  if (meta.meta) {
    for (const m of meta.meta) {
      const attrs: Record<string, string> = { content: m.content }
      if (m.name) attrs.name = m.name
      if (m.property) attrs.property = m.property
      if (m.httpEquiv) attrs['http-equiv'] = m.httpEquiv
      appendMeta(attrs)
    }
  }

  if (meta.link) {
    for (const l of meta.link) {
      const attrs: Record<string, string> = { rel: l.rel, href: l.href }
      if (l.hreflang) attrs.hreflang = l.hreflang
      if (l.type) attrs.type = l.type
      if (l.sizes) attrs.sizes = l.sizes
      if (l.media) attrs.media = l.media
      appendLink(attrs)
    }
  }

  if (meta.jsonLd) {
    const script = document.createElement('script')
    script.type = 'application/ld+json'
    script.setAttribute('data-crapload-head', 'true')
    script.textContent = JSON.stringify(meta.jsonLd)
    head.appendChild(script)
  }
}

export function useHead(metaInput: MaybeRefOrGetter<HeadMeta>): void {
  const ssrCollector = safeInject(HeadKey)

  if (ssrCollector && !isBrowser()) {
    ssrCollector.push(toValue(metaInput))
    return
  }

  watch(
    () => toValue(metaInput),
    (meta) => {
      if (isBrowser()) {
        applyHeadToDocument(meta)
      }
    },
    { immediate: true, deep: true },
  )
}

// ---------------------------------------------------------------------------
// 3. Feature Flags & Entitlements
// ---------------------------------------------------------------------------

export function useFlag(key: string, defaultValue = false): ComputedRef<boolean> {
  const pageCtx = safeInject(PageContextKey)
  return computed(() => {
    const flags = pageCtx?.page.value.props.flags as Record<string, unknown> | undefined
    if (flags && key in flags) {
      return Boolean(flags[key])
    }
    return defaultValue
  })
}

export interface EntitlementsData {
  plan?: string
  status?: string
  features?: Record<string, boolean> | string[]
  limits?: Record<string, number>
  [key: string]: unknown
}

export function useEntitlements() {
  const pageCtx = safeInject(PageContextKey)

  const entitlements = computed<EntitlementsData>(() => {
    const raw = pageCtx?.page.value.props.entitlements
    if (raw && typeof raw === 'object') {
      return raw as EntitlementsData
    }
    return {}
  })

  const features = computed<Record<string, boolean>>(() => {
    const raw = entitlements.value.features
    if (Array.isArray(raw)) {
      const out: Record<string, boolean> = {}
      for (const name of raw) out[name] = true
      return out
    }
    if (raw && typeof raw === 'object') {
      return raw
    }
    return {}
  })

  const limits = computed<Record<string, number>>(() => {
    const raw = entitlements.value.limits
    return raw && typeof raw === 'object' ? raw : {}
  })

  const hasFeature = (name: string): boolean => Boolean(features.value[name])

  const getLimit = (name: string, fallback = 0): number => {
    const val = limits.value[name]
    return typeof val === 'number' ? val : fallback
  }

  const withinQuota = (name: string, currentUsage: number): boolean => {
    if (!(name in limits.value)) return true
    const limit = limits.value[name]
    if (limit === undefined || limit < 0) return true
    return currentUsage < limit
  }

  return {
    entitlements,
    features,
    limits,
    hasFeature,
    getLimit,
    withinQuota,
  }
}

// ---------------------------------------------------------------------------
// 4. Theme (Zero-flash light / dark / system)
// ---------------------------------------------------------------------------

export type ThemeMode = 'light' | 'dark' | 'system'

export const THEME_INIT_SCRIPT = `(function(){try{var t=localStorage.getItem('crapload-theme')||'system';var d=t==='dark'||(t==='system'&&window.matchMedia('(prefers-color-scheme:dark)').matches);var r=document.documentElement;r.classList.toggle('dark',d);r.setAttribute('data-theme',d?'dark':'light');}catch(e){}})();`

export interface UseThemeOptions {
  storageKey?: string
  defaultTheme?: ThemeMode
}

const sharedTheme = shallowRef<ThemeMode>('system')
const sharedSystemDark = shallowRef<boolean>(false)
let themeInitialized = false

function applyThemeToDom(mode: ThemeMode, systemDark: boolean): void {
  if (!isBrowser()) return
  const resolved = mode === 'system' ? (systemDark ? 'dark' : 'light') : mode
  const root = document.documentElement
  root.classList.toggle('dark', resolved === 'dark')
  root.setAttribute('data-theme', resolved)
}

export function useTheme(options: UseThemeOptions = {}) {
  const storageKey = options.storageKey ?? 'crapload-theme'

  if (isBrowser() && !themeInitialized) {
    themeInitialized = true
    const stored = window.localStorage.getItem(storageKey) as ThemeMode | null
    sharedTheme.value =
      stored === 'light' || stored === 'dark' || stored === 'system'
        ? stored
        : (options.defaultTheme ?? 'system')

    const mql = window.matchMedia('(prefers-color-scheme: dark)')
    sharedSystemDark.value = mql.matches
    applyThemeToDom(sharedTheme.value, sharedSystemDark.value)

    mql.addEventListener('change', (ev) => {
      sharedSystemDark.value = ev.matches
      applyThemeToDom(sharedTheme.value, sharedSystemDark.value)
    })
  }

  const resolvedTheme = computed<'light' | 'dark'>(() => {
    if (sharedTheme.value === 'system') {
      return sharedSystemDark.value ? 'dark' : 'light'
    }
    return sharedTheme.value
  })

  const isDark = computed(() => resolvedTheme.value === 'dark')

  const setTheme = (next: ThemeMode) => {
    sharedTheme.value = next
    if (isBrowser()) {
      try {
        window.localStorage.setItem(storageKey, next)
      } catch {
        // Ignore storage errors
      }
      applyThemeToDom(next, sharedSystemDark.value)
    }
  }

  const toggleTheme = () => {
    setTheme(isDark.value ? 'light' : 'dark')
  }

  return {
    theme: readonly(sharedTheme),
    resolvedTheme,
    isDark,
    setTheme,
    toggleTheme,
  }
}

// ---------------------------------------------------------------------------
// 5. Variants (7-color x 4-variant x 3-size matrix)
// ---------------------------------------------------------------------------

export type VariantColor =
  'primary' | 'secondary' | 'neutral' | 'success' | 'warning' | 'danger' | 'info'

export type VariantStyle = 'solid' | 'outline' | 'ghost' | 'soft'
export type VariantSize = 'sm' | 'md' | 'lg'

export interface VariantPropsInput {
  color?: VariantColor
  variant?: VariantStyle
  size?: VariantSize
  class?: string
}

export interface CompoundVariantRule {
  color?: VariantColor
  variant?: VariantStyle
  size?: VariantSize
  class: string
}

export interface UseVariantsConfig {
  base?: string
  defaultColor?: VariantColor
  defaultVariant?: VariantStyle
  defaultSize?: VariantSize
  colors?: Partial<Record<VariantColor, string>>
  variants?: Partial<Record<VariantStyle, string>>
  sizes?: Partial<Record<VariantSize, string>>
  compoundVariants?: CompoundVariantRule[]
}

const DEFAULT_SIZE_CLASSES: Record<VariantSize, string> = {
  sm: 'h-8 px-3 text-xs gap-1.5 rounded-md',
  md: 'h-10 px-4 text-sm gap-2 rounded-lg',
  lg: 'h-12 px-5 text-base gap-2.5 rounded-xl',
}

const DEFAULT_MATRIX: Record<VariantColor, Record<VariantStyle, string>> = {
  primary: {
    solid: 'bg-primary text-primary-foreground hover:bg-primary/90 shadow-xs',
    outline: 'border border-primary text-primary hover:bg-primary/10',
    ghost: 'text-primary hover:bg-primary/10',
    soft: 'bg-primary/15 text-primary hover:bg-primary/25',
  },
  secondary: {
    solid: 'bg-secondary text-secondary-foreground hover:bg-secondary/90 shadow-xs',
    outline: 'border border-secondary text-secondary-foreground hover:bg-secondary/10',
    ghost: 'text-secondary-foreground hover:bg-secondary/15',
    soft: 'bg-secondary/20 text-secondary-foreground hover:bg-secondary/30',
  },
  neutral: {
    solid: 'bg-neutral-900 text-white dark:bg-neutral-100 dark:text-neutral-950 hover:opacity-90',
    outline: 'border border-border text-foreground hover:bg-muted',
    ghost: 'text-foreground hover:bg-muted',
    soft: 'bg-muted text-foreground hover:bg-muted/80',
  },
  success: {
    solid: 'bg-emerald-600 text-white hover:bg-emerald-700 shadow-xs',
    outline:
      'border border-emerald-600 text-emerald-600 dark:text-emerald-400 hover:bg-emerald-500/10',
    ghost: 'text-emerald-600 dark:text-emerald-400 hover:bg-emerald-500/10',
    soft: 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 hover:bg-emerald-500/25',
  },
  warning: {
    solid: 'bg-amber-500 text-neutral-950 hover:bg-amber-600 shadow-xs',
    outline: 'border border-amber-500 text-amber-600 dark:text-amber-400 hover:bg-amber-500/10',
    ghost: 'text-amber-600 dark:text-amber-400 hover:bg-amber-500/10',
    soft: 'bg-amber-500/15 text-amber-700 dark:text-amber-300 hover:bg-amber-500/25',
  },
  danger: {
    solid: 'bg-rose-600 text-white hover:bg-rose-700 shadow-xs',
    outline: 'border border-rose-600 text-rose-600 dark:text-rose-400 hover:bg-rose-500/10',
    ghost: 'text-rose-600 dark:text-rose-400 hover:bg-rose-500/10',
    soft: 'bg-rose-500/15 text-rose-700 dark:text-rose-300 hover:bg-rose-500/25',
  },
  info: {
    solid: 'bg-sky-600 text-white hover:bg-sky-700 shadow-xs',
    outline: 'border border-sky-600 text-sky-600 dark:text-sky-400 hover:bg-sky-500/10',
    ghost: 'text-sky-600 dark:text-sky-400 hover:bg-sky-500/10',
    soft: 'bg-sky-500/15 text-sky-700 dark:text-sky-300 hover:bg-sky-500/25',
  },
}

export function useVariants(
  propsInput: MaybeRefOrGetter<VariantPropsInput>,
  config: UseVariantsConfig = {},
) {
  const color = computed<VariantColor>(
    () => toValue(propsInput).color ?? config.defaultColor ?? 'primary',
  )
  const variant = computed<VariantStyle>(
    () => toValue(propsInput).variant ?? config.defaultVariant ?? 'solid',
  )
  const size = computed<VariantSize>(() => toValue(propsInput).size ?? config.defaultSize ?? 'md')

  const classes = computed<string>(() => {
    const p = toValue(propsInput)
    const c = color.value
    const v = variant.value
    const s = size.value

    const parts: string[] = []
    if (config.base) parts.push(config.base)

    const customColor = config.colors?.[c]
    const customVariant = config.variants?.[v]
    if (customColor || customVariant) {
      if (customColor) parts.push(customColor)
      if (customVariant) parts.push(customVariant)
    } else {
      parts.push(DEFAULT_MATRIX[c][v])
    }

    parts.push(config.sizes?.[s] ?? DEFAULT_SIZE_CLASSES[s])

    if (config.compoundVariants) {
      for (const rule of config.compoundVariants) {
        if (
          (rule.color === undefined || rule.color === c) &&
          (rule.variant === undefined || rule.variant === v) &&
          (rule.size === undefined || rule.size === s)
        ) {
          parts.push(rule.class)
        }
      }
    }

    if (p.class) parts.push(p.class)
    return parts.filter(Boolean).join(' ')
  })

  return {
    classes,
    color,
    variant,
    size,
  }
}

// ---------------------------------------------------------------------------
// 6. Mobile-Native Web APIs
// ---------------------------------------------------------------------------

export function useHaptics() {
  const isSupported = isBrowser() && typeof navigator !== 'undefined' && 'vibrate' in navigator

  const vibrate = (pattern: number | number[] = 10): boolean => {
    if (!isSupported) return false
    try {
      return navigator.vibrate(pattern)
    } catch {
      return false
    }
  }

  const impact = (style: 'light' | 'medium' | 'heavy' = 'medium'): boolean => {
    const duration = style === 'light' ? 8 : style === 'heavy' ? 24 : 14
    return vibrate(duration)
  }

  const notify = (type: 'success' | 'warning' | 'error' = 'success'): boolean => {
    if (type === 'success') return vibrate([10, 40, 12])
    if (type === 'warning') return vibrate([18, 50, 18])
    return vibrate([30, 40, 30, 40, 30])
  }

  return {
    isSupported,
    vibrate,
    impact,
    notify,
  }
}

export interface SharePayload {
  title?: string
  text?: string
  url?: string
}

export interface ShareResult {
  shared: boolean
  method: 'web-share' | 'clipboard' | 'none'
}

export function useShare() {
  const isSupported =
    isBrowser() && typeof navigator !== 'undefined' && typeof navigator.share === 'function'
  const isSharing = shallowRef(false)
  const error = shallowRef<unknown>(null)

  const share = async (payload: SharePayload): Promise<ShareResult> => {
    if (!isBrowser() || typeof navigator === 'undefined') {
      return { shared: false, method: 'none' }
    }
    isSharing.value = true
    error.value = null

    try {
      if (typeof navigator.share === 'function') {
        await navigator.share(payload)
        return { shared: true, method: 'web-share' }
      }

      const fallbackText = payload.url ?? payload.text ?? payload.title ?? ''
      if (
        fallbackText &&
        navigator.clipboard &&
        typeof navigator.clipboard.writeText === 'function'
      ) {
        await navigator.clipboard.writeText(fallbackText)
        return { shared: true, method: 'clipboard' }
      }

      return { shared: false, method: 'none' }
    } catch (err) {
      error.value = err
      return { shared: false, method: 'none' }
    } finally {
      isSharing.value = false
    }
  }

  return {
    isSupported,
    isSharing: readonly(isSharing),
    error: readonly(error),
    share,
  }
}

interface WakeLockSentinelLike {
  released: boolean
  release(): Promise<void>
  addEventListener(type: 'release', listener: () => void): void
}

export function useWakeLock() {
  const isSupported =
    isBrowser() &&
    typeof navigator !== 'undefined' &&
    'wakeLock' in navigator &&
    Boolean((navigator as { wakeLock?: unknown }).wakeLock)

  const isActive = shallowRef(false)
  let sentinel: WakeLockSentinelLike | null = null
  let shouldMaintain = false

  const request = async (): Promise<boolean> => {
    if (!isSupported) return false
    shouldMaintain = true
    try {
      const wl = (
        navigator as unknown as {
          wakeLock: { request(type: 'screen'): Promise<WakeLockSentinelLike> }
        }
      ).wakeLock
      sentinel = await wl.request('screen')
      isActive.value = !sentinel.released
      sentinel.addEventListener('release', () => {
        isActive.value = false
      })
      return true
    } catch {
      isActive.value = false
      return false
    }
  }

  const release = async (): Promise<void> => {
    shouldMaintain = false
    if (sentinel) {
      try {
        await sentinel.release()
      } catch {
        // Ignore release errors
      }
      sentinel = null
    }
    isActive.value = false
  }

  const toggle = async (): Promise<boolean> => {
    if (isActive.value) {
      await release()
      return false
    }
    return request()
  }

  const onVisibilityChange = () => {
    if (document.visibilityState === 'visible' && shouldMaintain && !isActive.value) {
      void request()
    }
  }

  if (isBrowser()) {
    document.addEventListener('visibilitychange', onVisibilityChange)
  }

  onScopeDispose(() => {
    if (isBrowser()) {
      document.removeEventListener('visibilitychange', onVisibilityChange)
    }
    void release()
  })

  return {
    isSupported,
    isActive: readonly(isActive),
    request,
    release,
    toggle,
  }
}

export function useKeyboardInset() {
  const keyboardHeight = shallowRef(0)
  const isKeyboardOpen = computed(() => keyboardHeight.value > 0)

  const updateInset = () => {
    if (!isBrowser()) return
    const vv = window.visualViewport
    if (!vv) {
      keyboardHeight.value = 0
      document.documentElement.style.setProperty('--keyboard-height', '0px')
      return
    }
    const rawInset = Math.max(0, Math.round(window.innerHeight - vv.height - vv.offsetTop))
    const normalized = rawInset > 40 ? rawInset : 0
    keyboardHeight.value = normalized
    document.documentElement.style.setProperty('--keyboard-height', `${normalized}px`)
  }

  if (isBrowser()) {
    updateInset()
    const vv = window.visualViewport
    vv?.addEventListener('resize', updateInset)
    vv?.addEventListener('scroll', updateInset)
    window.addEventListener('resize', updateInset)

    onScopeDispose(() => {
      vv?.removeEventListener('resize', updateInset)
      vv?.removeEventListener('scroll', updateInset)
      window.removeEventListener('resize', updateInset)
    })
  }

  return {
    keyboardHeight: readonly(keyboardHeight),
    isKeyboardOpen,
  }
}

// ---------------------------------------------------------------------------
// 7. i18n & RTL
// ---------------------------------------------------------------------------

export type LocaleMessages = Record<string, unknown>
export type LocaleCatalog = Record<string, LocaleMessages>

export interface UseI18nOptions {
  locale?: string
  fallbackLocale?: string
  rtlLocales?: string[]
}

const DEFAULT_RTL_LOCALES = new Set(['ar', 'he', 'fa', 'ur', 'yi', 'dv', 'ps'])

function lookupNestedMessage(
  messages: LocaleMessages | undefined,
  key: string,
): string | undefined {
  if (!messages) return undefined
  if (key in messages && typeof messages[key] === 'string') {
    return messages[key]
  }
  const parts = key.split('.')
  let current: unknown = messages
  for (const part of parts) {
    if (!current || typeof current !== 'object') return undefined
    current = (current as Record<string, unknown>)[part]
  }
  return typeof current === 'string' ? current : undefined
}

function interpolateParams(template: string, params?: Record<string, string | number>): string {
  if (!params) return template
  return template.replace(/\{\{?\s*([a-zA-Z0-9_.-]+)\s*\}?\}/g, (match, name: string) => {
    return name in params ? String(params[name]) : match
  })
}

export function createI18nStore(initialCatalog: LocaleCatalog = {}, options: UseI18nOptions = {}) {
  const locale = shallowRef<string>(options.locale ?? 'en')
  const fallbackLocale = options.fallbackLocale ?? 'en'
  const rtlLocales = new Set(options.rtlLocales ?? Array.from(DEFAULT_RTL_LOCALES))
  const catalog = shallowRef<LocaleCatalog>({ ...initialCatalog })

  const dir = computed<'ltr' | 'rtl'>(() => {
    const base = locale.value.split(/[-_]/)[0]?.toLowerCase() ?? ''
    return rtlLocales.has(base) ? 'rtl' : 'ltr'
  })

  const isRtl = computed(() => dir.value === 'rtl')

  const setLocale = (next: string) => {
    locale.value = next
  }

  const addMessages = (targetLocale: string, messages: LocaleMessages) => {
    catalog.value = {
      ...catalog.value,
      [targetLocale]: {
        ...(catalog.value[targetLocale] ?? {}),
        ...messages,
      },
    }
  }

  const t = (key: string, params?: Record<string, string | number>): string => {
    const active = lookupNestedMessage(catalog.value[locale.value], key)
    const fallback = active ?? lookupNestedMessage(catalog.value[fallbackLocale], key) ?? key
    return interpolateParams(fallback, params)
  }

  return {
    locale,
    dir,
    isRtl,
    catalog,
    setLocale,
    addMessages,
    t,
  }
}

let defaultI18nStore: ReturnType<typeof createI18nStore> | null = null

export function useI18n(catalog?: LocaleCatalog, options: UseI18nOptions = {}) {
  const injected = safeInject(I18nKey) as ReturnType<typeof createI18nStore> | undefined
  const pageCtx = safeInject(PageContextKey)

  const store = injected ?? (defaultI18nStore ??= createI18nStore(catalog ?? {}, options))

  if (catalog) {
    for (const [loc, msgs] of Object.entries(catalog)) {
      store.addMessages(loc, msgs)
    }
  }
  if (options.locale) {
    store.setLocale(options.locale)
  }

  const pageI18n = pageCtx?.page.value.props.i18n as
    { locale?: string; messages?: LocaleCatalog } | undefined
  if (pageI18n?.messages) {
    for (const [loc, msgs] of Object.entries(pageI18n.messages)) {
      store.addMessages(loc, msgs)
    }
  }
  if (pageI18n?.locale && !options.locale) {
    store.setLocale(pageI18n.locale)
  }

  if (isBrowser()) {
    watch(
      [store.locale, store.dir],
      ([loc, direction]) => {
        const html = document.documentElement
        if (html) {
          html.setAttribute('lang', loc)
          html.setAttribute('dir', direction)
        }
      },
      { immediate: true },
    )
  }

  return {
    locale: readonly(store.locale),
    dir: store.dir,
    isRtl: store.isRtl,
    t: store.t,
    setLocale: store.setLocale,
    addMessages: store.addMessages,
  }
}
