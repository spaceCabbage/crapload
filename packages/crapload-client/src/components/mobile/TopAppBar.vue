<script setup lang="ts">
import { PhArrowLeft } from '@phosphor-icons/vue'
import { useHaptics } from '../../runtime/composables'
import { Link, router } from '../../runtime/navigation'

const {
  title,
  subtitle,
  showBack = false,
  backLabel = 'Back',
  backHref,
  sticky = true,
  translucent = true,
  bordered = true,
  haptic = true,
  class: extraClass,
} = defineProps<{
  title?: string
  subtitle?: string
  showBack?: boolean
  backLabel?: string
  backHref?: string
  sticky?: boolean
  translucent?: boolean
  bordered?: boolean
  haptic?: boolean
  class?: string
}>()

const emit = defineEmits<{
  back: []
}>()

const { impact } = useHaptics()

function handleBack() {
  if (haptic) impact('light')
  emit('back')
  if (!backHref) {
    router.back()
  }
}
</script>

<template>
  <header
    :class="[
      'w-full pt-safe ps-safe pe-safe z-30 transition-colors',
      sticky ? 'sticky top-0' : 'relative',
      translucent
        ? 'bg-background/80 backdrop-blur-lg supports-[backdrop-filter]:bg-background/70'
        : 'bg-background',
      bordered ? 'border-b border-border/80' : '',
      extraClass,
    ]"
  >
    <div class="flex min-h-14 items-center gap-2 px-3 sm:px-4">
      <div class="flex items-center gap-1 shrink-0">
        <slot name="leading">
          <Link
            v-if="showBack && backHref"
            :href="backHref"
            class="inline-flex min-h-11 min-w-11 items-center justify-center rounded-xl text-foreground hover:bg-muted transition-colors"
            :aria-label="backLabel"
            @click="haptic && impact('light')"
          >
            <PhArrowLeft class="size-5 rtl:rotate-180" weight="bold" aria-hidden="true" />
          </Link>
          <button
            v-else-if="showBack"
            type="button"
            class="inline-flex min-h-11 min-w-11 items-center justify-center rounded-xl text-foreground hover:bg-muted transition-colors cursor-pointer"
            :aria-label="backLabel"
            @click="handleBack"
          >
            <PhArrowLeft class="size-5 rtl:rotate-180" weight="bold" aria-hidden="true" />
          </button>
        </slot>
      </div>

      <div class="min-w-0 flex-1">
        <slot name="title">
          <div v-if="title" class="truncate text-base font-semibold tracking-tight text-foreground">
            {{ title }}
          </div>
          <div v-if="subtitle" class="truncate text-xs text-muted-foreground">
            {{ subtitle }}
          </div>
        </slot>
        <slot />
      </div>

      <div v-if="$slots.trailing" class="flex items-center gap-1 shrink-0 ms-auto">
        <slot name="trailing" />
      </div>
    </div>
  </header>
</template>
