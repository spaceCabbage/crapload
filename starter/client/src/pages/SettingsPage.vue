<script setup lang="ts">
import {
  Badge,
  Breadcrumbs,
  Button,
  Card,
  StatCard,
  useHead,
  useTheme,
} from '@crapload/client'
import { PhGear, PhMoon, PhShieldCheck, PhSun } from '@phosphor-icons/vue'

const props = defineProps<{
  appName: string
  version: string
  environment: string
  aiProvider: string
  multiTenancyEnabled: boolean
  modules: string[]
}>()

useHead({ title: `Settings — ${props.appName}` })
const { resolvedTheme, setTheme } = useTheme()
</script>

<template>
  <main class="mx-auto max-w-4xl space-y-6 px-6 py-10 text-foreground">
    <Breadcrumbs :items="[{ label: 'Home', href: '/' }, { label: 'Settings' }]" />
    <div class="flex items-center justify-between gap-4">
      <div class="flex items-center gap-2">
        <PhGear class="size-6 text-primary" weight="duotone" />
        <h1 class="text-2xl font-bold tracking-tight">Application Settings</h1>
      </div>
      <Button
        variant="outline"
        size="sm"
        @click="setTheme(resolvedTheme === 'dark' ? 'light' : 'dark')"
      >
        <PhSun v-if="resolvedTheme === 'dark'" class="size-4" />
        <PhMoon v-else class="size-4" />
        <span>{{ resolvedTheme === 'dark' ? 'Light Mode' : 'Dark Mode' }}</span>
      </Button>
    </div>

    <div class="grid gap-4 sm:grid-cols-3">
      <StatCard label="App Version" :value="`v${version}`" hint="From root VERSION file" />
      <StatCard label="Environment" :value="environment" hint=".env runtime mode" />
      <StatCard
        label="Multi-Tenancy"
        :value="multiTenancyEnabled ? 'Enabled' : 'Opted Out'"
        hint="MULTI_TENANCY_ENABLED"
        :icon="PhShieldCheck"
      />
    </div>

    <Card padding="lg" class="space-y-4">
      <h2 class="text-base font-semibold">AI Provider &amp; Security Configuration</h2>
      <p class="text-sm text-muted-foreground">
        Active AI default: <Badge color="primary">{{ aiProvider }}</Badge> · Configure
        <code>GEMINI_API_KEY</code>, <code>AI_PROVIDER</code>, or <code>MULTI_TENANCY_ENABLED</code>
        inside <code>.env</code>.
      </p>
      <div class="flex flex-wrap gap-2">
        <Badge v-for="m in modules" :key="m" color="secondary" size="sm">{{ m }}</Badge>
      </div>
    </Card>
  </main>
</template>
