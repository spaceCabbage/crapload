<script setup lang="ts">
import { computed } from 'vue'
import { PhCheckCircle, PhInfo, PhWarning, PhX, PhXCircle } from '@phosphor-icons/vue'
import {
  useI18n,
  useVariants,
  type VariantColor,
  type VariantSize,
  type VariantStyle,
} from '../../runtime/composables'

export type AlertColor =
  'primary' | 'secondary' | 'accent' | 'success' | 'warning' | 'error' | 'info'

const {
  color = 'info',
  variant = 'soft',
  size = 'md',
  title,
  description,
  dismissible = false,
  icon = true,
  class: extraClass,
} = defineProps<{
  color?: AlertColor
  variant?: VariantStyle
  size?: VariantSize
  title?: string
  description?: string
  dismissible?: boolean
  icon?: boolean
  class?: string
}>()

const emit = defineEmits<{
  dismiss: []
}>()

const { t } = useI18n()

const mappedColor = computed<VariantColor>(() => {
  if (color === 'error') return 'danger'
  if (color === 'accent') return 'accent' as VariantColor
  return color
})

const { classes } = useVariants(
  () => ({
    color: mappedColor.value,
    variant,
    size,
    class: extraClass,
  }),
  {
    base: 'relative flex w-full items-start rounded-xl transition-colors',
    sizes: {
      sm: 'p-3 text-xs gap-2.5',
      md: 'p-4 text-sm gap-3',
      lg: 'p-5 text-base gap-3.5',
    },
    colors: {
      ['accent' as VariantColor]: ' ',
    },
    compoundVariants: [
      {
        color: 'accent' as VariantColor,
        variant: 'solid',
        class: 'bg-accent text-accent-foreground shadow-xs',
      },
      {
        color: 'accent' as VariantColor,
        variant: 'outline',
        class: 'border border-accent text-accent bg-transparent',
      },
      {
        color: 'accent' as VariantColor,
        variant: 'ghost',
        class: 'text-accent bg-transparent',
      },
      {
        color: 'accent' as VariantColor,
        variant: 'soft',
        class: 'bg-accent/12 text-accent border border-accent/20',
      },
    ],
  },
)

const statusIcon = computed(() => {
  switch (color) {
    case 'success':
      return PhCheckCircle
    case 'warning':
      return PhWarning
    case 'error':
      return PhXCircle
    default:
      return PhInfo
  }
})

const ariaRole = computed(() => (color === 'error' || color === 'warning' ? 'alert' : 'status'))
</script>

<template>
  <div :role="ariaRole" aria-live="polite" :class="classes">
    <div v-if="$slots.leading || icon" class="shrink-0 mt-0.5">
      <slot name="leading">
        <component :is="statusIcon" class="size-5" weight="fill" aria-hidden="true" />
      </slot>
    </div>

    <div class="flex-1 min-w-0">
      <div v-if="$slots.title || title" class="font-semibold leading-snug">
        <slot name="title">{{ title }}</slot>
      </div>
      <div v-if="$slots.default || description" class="mt-0.5 opacity-90 leading-relaxed">
        <slot>{{ description }}</slot>
      </div>
      <div v-if="$slots.actions" class="mt-2.5 flex flex-wrap items-center gap-2">
        <slot name="actions" />
      </div>
    </div>

    <div
      v-if="$slots.trailing || dismissible"
      class="flex items-center shrink-0 ms-auto -me-1.5 -mt-1.5"
    >
      <slot name="trailing" />
      <button
        v-if="dismissible"
        type="button"
        class="inline-flex min-h-11 min-w-11 items-center justify-center rounded-lg opacity-75 hover:opacity-100 hover:bg-black/5 dark:hover:bg-white/10 transition-colors cursor-pointer"
        :aria-label="t('dismiss') === 'dismiss' ? 'Dismiss alert' : t('dismiss')"
        @click="emit('dismiss')"
      >
        <PhX class="size-4" weight="bold" aria-hidden="true" />
      </button>
    </div>
  </div>
</template>
