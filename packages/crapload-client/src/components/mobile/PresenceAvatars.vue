<script setup lang="ts">
import { computed } from 'vue'
import { usePresence, type PresenceMember } from '../../runtime/presence'
import Avatar, { type AvatarSize } from '../ui/Avatar.vue'

const {
  channel,
  members: membersProp,
  max = 4,
  size = 'sm',
  showCount = true,
  class: extraClass,
} = defineProps<{
  channel?: string
  members?: readonly PresenceMember[]
  max?: number
  size?: AvatarSize
  showCount?: boolean
  class?: string
}>()

const livePresence = usePresence(() => channel ?? '')

const activeMembers = computed<readonly PresenceMember[]>(() => {
  if (membersProp) return membersProp
  return livePresence.members.value
})

const visibleMembers = computed(() => activeMembers.value.slice(0, max))
const overflowCount = computed(() => Math.max(0, activeMembers.value.length - max))

const OVERFLOW_SIZES: Record<AvatarSize, string> = {
  xs: 'size-6 text-[10px]',
  sm: 'size-8 text-xs',
  md: 'size-10 text-xs',
  lg: 'size-12 text-sm',
  xl: 'size-16 text-base',
}
</script>

<template>
  <div
    v-if="activeMembers.length > 0"
    class="inline-flex items-center gap-2"
    :class="extraClass"
    :aria-label="`${activeMembers.length} online`"
  >
    <div class="flex items-center">
      <Avatar
        v-for="member in visibleMembers"
        :key="member.id"
        :src="member.avatar"
        :name="member.name ?? String(member.userId ?? member.id)"
        :size="size"
        status="online"
        class="-ms-2 first:ms-0"
        :title="member.name ?? String(member.userId ?? member.id)"
      />
      <span
        v-if="overflowCount > 0"
        :class="[
          '-ms-2 inline-flex shrink-0 items-center justify-center rounded-full bg-muted font-semibold text-muted-foreground ring-2 ring-background',
          OVERFLOW_SIZES[size],
        ]"
      >
        +{{ overflowCount }}
      </span>
    </div>

    <span v-if="showCount" class="text-xs font-medium text-muted-foreground tabular-nums">
      {{ activeMembers.length }} online
    </span>
  </div>
</template>
