<script setup lang="ts">
import { computed, shallowRef, watch } from 'vue'
import { useVariants, type VariantColor } from '../../runtime/composables'

export type AvatarColor =
  'primary' | 'secondary' | 'accent' | 'success' | 'warning' | 'error' | 'info'

export type AvatarSize = 'xs' | 'sm' | 'md' | 'lg' | 'xl'
export type AvatarStatus = 'online' | 'offline' | 'busy' | 'away'

const {
  src,
  alt,
  name = '',
  size = 'md',
  color = 'primary',
  status,
  shape = 'circle',
  class: extraClass,
} = defineProps<{
  src?: string
  alt?: string
  name?: string
  size?: AvatarSize
  color?: AvatarColor
  status?: AvatarStatus
  shape?: 'circle' | 'rounded'
  class?: string
}>()

const imageError = shallowRef(false)
watch(
  () => src,
  () => {
    imageError.value = false
  },
)

const SIZE_CLASSES: Record<AvatarSize, string> = {
  xs: 'size-6 text-[10px]',
  sm: 'size-8 text-xs',
  md: 'size-10 text-sm',
  lg: 'size-12 text-base',
  xl: 'size-16 text-xl',
}

const STATUS_COLORS: Record<AvatarStatus, string> = {
  online: 'bg-success',
  offline: 'bg-muted-foreground',
  busy: 'bg-error',
  away: 'bg-warning',
}

const STATUS_SIZES: Record<AvatarSize, string> = {
  xs: 'size-1.5',
  sm: 'size-2',
  md: 'size-2.5',
  lg: 'size-3',
  xl: 'size-3.5',
}

const mappedColor = computed<VariantColor>(() => {
  if (color === 'error') return 'danger'
  if (color === 'accent') return 'accent' as VariantColor
  return color
})

const { classes } = useVariants(
  () => ({
    color: mappedColor.value,
    variant: 'soft',
    size: size === 'xs' ? 'sm' : size === 'xl' ? 'lg' : size,
    class: extraClass,
  }),
  {
    base: 'relative inline-flex shrink-0 items-center justify-center font-semibold uppercase select-none overflow-hidden ring-2 ring-background',
    sizes: {
      sm: SIZE_CLASSES[size],
      md: SIZE_CLASSES.md,
      lg: SIZE_CLASSES[size],
    },
    colors: {
      ['accent' as VariantColor]: ' ',
    },
    compoundVariants: [
      {
        color: 'accent' as VariantColor,
        variant: 'soft',
        class: 'bg-accent/15 text-accent',
      },
    ],
  },
)

const initials = computed(() => {
  const cleaned = name.trim()
  if (!cleaned) return '?'
  const parts = cleaned.split(/\s+/).filter(Boolean)
  const first = parts[0]?.[0] ?? ''
  const second = parts.length > 1 ? (parts[parts.length - 1]?.[0] ?? '') : (parts[0]?.[1] ?? '')
  return (first + second).toUpperCase() || '?'
})

const showImage = computed(() => Boolean(src) && !imageError.value)
</script>

<template>
  <span class="relative inline-flex shrink-0">
    <span
      :class="[classes, SIZE_CLASSES[size], shape === 'circle' ? 'rounded-full' : 'rounded-xl']"
    >
      <img
        v-if="showImage"
        :src="src"
        :alt="alt ?? name"
        class="size-full object-cover"
        @error="imageError = true"
      />
      <slot v-else>{{ initials }}</slot>
    </span>

    <span
      v-if="status"
      :class="[
        'absolute bottom-0 end-0 rounded-full ring-2 ring-background',
        STATUS_COLORS[status],
        STATUS_SIZES[size],
      ]"
      :aria-label="status"
    />
    <slot name="badge" />
  </span>
</template>
