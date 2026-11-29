<script setup lang="ts">
import { AppShell, BugReportWidget } from '@crapload/client'

const appVersion = typeof __APP_VERSION__ !== 'undefined' ? __APP_VERSION__ : '0.1.0'
</script>

<template>
  <AppShell>
    <slot />
    <BugReportWidget :app-version="appVersion" />
  </AppShell>
</template>
