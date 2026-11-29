import {
  computed,
  onScopeDispose,
  readonly,
  shallowRef,
  toValue,
  watch,
  type ComputedRef,
  type DeepReadonly,
  type MaybeRefOrGetter,
  type ShallowRef,
} from 'vue'
import { getDefaultTransport, type CraploadTransport, type WireFrame } from './transport'

export interface PresenceMember {
  id: string
  userId?: string | number
  name?: string
  avatar?: string
  meta: Record<string, unknown>
  joinedAt?: number
  updatedAt?: number
}

export interface UsePresenceOptions {
  transport?: CraploadTransport
}

export interface UsePresenceResult {
  members: DeepReadonly<ShallowRef<PresenceMember[]>>
  onlineCount: ComputedRef<number>
  updateMeta: (metaPatch: Record<string, unknown>) => void
}

function normalizeMember(raw: unknown): PresenceMember | null {
  if (!raw || typeof raw !== 'object') return null
  const record = raw as Record<string, unknown>
  const id = String(record.id ?? record.clientId ?? record.userId ?? '')
  if (!id) return null
  const meta =
    record.meta && typeof record.meta === 'object' ? (record.meta as Record<string, unknown>) : {}
  return {
    id,
    userId:
      typeof record.userId === 'string' || typeof record.userId === 'number'
        ? record.userId
        : undefined,
    name: typeof record.name === 'string' ? record.name : undefined,
    avatar: typeof record.avatar === 'string' ? record.avatar : undefined,
    meta,
    joinedAt: typeof record.joinedAt === 'number' ? record.joinedAt : undefined,
    updatedAt: typeof record.updatedAt === 'number' ? record.updatedAt : undefined,
  }
}

export function usePresence(
  channel: MaybeRefOrGetter<string>,
  initialMeta?: MaybeRefOrGetter<Record<string, unknown>>,
  options: UsePresenceOptions = {},
): UsePresenceResult {
  const transport = options.transport ?? getDefaultTransport()
  const members = shallowRef<PresenceMember[]>([])
  const onlineCount = computed(() => members.value.length)

  let currentChannel = ''
  let currentMeta: Record<string, unknown> = { ...(toValue(initialMeta) ?? {}) }
  let unsubPresence: (() => void) | null = null
  let unsubReconnect: (() => void) | null = null

  const upsertMember = (member: PresenceMember) => {
    const next = members.value.filter((m) => m.id !== member.id)
    next.push(member)
    members.value = next
  }

  const removeMember = (id: string) => {
    members.value = members.value.filter((m) => m.id !== id)
  }

  const handleFrame = (frame: WireFrame) => {
    if (frame.type === 'presence:state') {
      const incoming = Array.isArray(frame.members)
        ? frame.members
        : Array.isArray(frame.data)
          ? frame.data
          : []
      const normalized = incoming
        .map((item) => normalizeMember(item))
        .filter((item): item is PresenceMember => item !== null)
      members.value = normalized
      return
    }

    if (frame.type === 'presence:join') {
      const m = normalizeMember(
        frame.member ?? frame.data ?? { id: frame.clientId, meta: frame.meta },
      )
      if (m) upsertMember(m)
      return
    }

    if (frame.type === 'presence:update') {
      const m = normalizeMember(
        frame.member ?? frame.data ?? { id: frame.clientId, meta: frame.meta },
      )
      if (!m) return
      const existing = members.value.find((item) => item.id === m.id)
      upsertMember({
        ...existing,
        ...m,
        meta: { ...(existing?.meta ?? {}), ...m.meta },
      })
      return
    }

    if (frame.type === 'presence:leave') {
      const m = normalizeMember(frame.member ?? frame.data)
      const targetId = m?.id ?? (frame.clientId ? String(frame.clientId) : '')
      if (targetId) removeMember(targetId)
      return
    }

    if (frame.type === 'presence:diff' && frame.data && typeof frame.data === 'object') {
      const diff = frame.data as { joins?: unknown[]; leaves?: unknown[] }
      if (Array.isArray(diff.leaves)) {
        for (const item of diff.leaves) {
          const m = normalizeMember(item)
          const id = m?.id ?? (typeof item === 'string' ? item : '')
          if (id) removeMember(id)
        }
      }
      if (Array.isArray(diff.joins)) {
        for (const item of diff.joins) {
          const m = normalizeMember(item)
          if (m) upsertMember(m)
        }
      }
    }
  }

  const cleanupChannel = () => {
    if (currentChannel) {
      transport.leavePresence(currentChannel)
    }
    unsubPresence?.()
    unsubPresence = null
    unsubReconnect?.()
    unsubReconnect = null
    currentChannel = ''
    members.value = []
  }

  watch(
    () => toValue(channel),
    (nextChannel) => {
      cleanupChannel()
      if (!nextChannel) return
      currentChannel = nextChannel
      unsubPresence = transport.onPresence(nextChannel, handleFrame)
      unsubReconnect = transport.onReconnect(() => {
        if (currentChannel) {
          transport.joinPresence(currentChannel, currentMeta)
        }
      })
      transport.joinPresence(nextChannel, currentMeta)
    },
    { immediate: true },
  )

  watch(
    () => transport.isConnected.value,
    (connected) => {
      if (connected && currentChannel) {
        transport.joinPresence(currentChannel, currentMeta)
      }
    },
  )

  const updateMeta = (metaPatch: Record<string, unknown>) => {
    currentMeta = { ...currentMeta, ...metaPatch }
    if (currentChannel) {
      transport.updatePresence(currentChannel, currentMeta)
    }
  }

  onScopeDispose(() => {
    cleanupChannel()
  })

  return {
    members: readonly(members),
    onlineCount,
    updateMeta,
  }
}
