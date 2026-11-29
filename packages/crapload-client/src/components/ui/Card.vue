<script setup lang="ts">
import { computed } from 'vue'

export type CardVariant = 'elevated' | 'outline' | 'soft' | 'ghost'
export type CardPadding = 'none' | 'sm' | 'md' | 'lg'

const {
  variant = 'outline',
  padding = 'md',
  interactive = false,
  as = 'div',
  class: extraClass,
} = defineProps<{
  variant?: CardVariant
  padding?: CardPadding
  interactive?: boolean
  as?: string
  class?: string
}>()

const VARIANT_CLASSES: Record<CardVariant, string> = {
  elevated: 'bg-card text-card-foreground border border-border/60 shadow-md',
  outline: 'bg-card text-card-foreground border border-border shadow-xs',
  soft: 'bg-muted/70 text-foreground border border-transparent',
  ghost: 'bg-transparent text-foreground border border-transparent',
}

const PADDING_CLASSES: Record<CardPadding, string> = {
  none: 'p-0',
  sm: 'p-3.5',
  md: 'p-5',
  lg: 'p-6',
}

const SECTION_PADDING_CLASSES: Record<CardPadding, string> = {
  none: 'px-0 py-0',
  sm: 'px-3.5 py-2.5',
  md: 'px-5 py-3.5',
  lg: 'px-6 py-4',
}

const cardClass = computed(() => [
  'rounded-2xl transition-all duration-150 overflow-hidden',
  VARIANT_CLASSES[variant],
  interactive ? 'hover:border-primary/40 hover:shadow-md active:scale-[0.995] cursor-pointer' : '',
  extraClass,
])
</script>

<template>
  <component :is="as" :class="cardClass">
    <div
      v-if="$slots.header"
      :class="[
        'border-b border-border/80',
        SECTION_PADDING_CLASSES[padding === 'none' ? 'md' : padding],
      ]"
    >
      <slot name="header" />
    </div>

    <div :class="PADDING_CLASSES[padding]">
      <slot />
    </div>

    <div
      v-if="$slots.footer"
      :class="[
        'border-t border-border/80 bg-muted/30',
        SECTION_PADDING_CLASSES[padding === 'none' ? 'md' : padding],
      ]"
    >
      <slot name="footer" />
    </div>
  </component>
</template>
