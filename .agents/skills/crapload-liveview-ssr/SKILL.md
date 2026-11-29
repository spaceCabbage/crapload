---
name: crapload-liveview-ssr
description: Use this skill when building SSR PageViews, Vue 3 pages, @crapload/client queries/mutations, LiveView real-time actors, Presence, Offline queues, or mobile RTL UI components.
---

# Crapload Frontend, Bun SSR & LiveView Guide

1. **Zero Heavy JS Bloat**:
   - Only use `vue`, `@phosphor-icons/vue`, Tailwind CSS v4 (`@theme` OKLCH tokens), and `@crapload/client`. Never add `axios`, `pinia`, `vue-router`, `@tanstack/vue-query`, or `@unhead/vue`.
2. **SSR & Navigation (`PageView`)**:
   - Python owns routing, auth redirects, initial props, and SEO `<head>` (`HeadMeta`).
   - Use `@crapload/client`'s `<Link>`, `useHead`, and `useQuery` / `useMutation` / `useInfiniteQuery`.
3. **Realtime Actors & AI Streaming**:
   - Use `crapload.live.LiveView` (`mode="html"` DOM diff or `mode="vue"` JSON patch) over `wsproto` WebSockets (`ChannelHub` + `PresenceTracker`).
   - Stream LLM tokens live from `crapload.ai.AIClient` via `stream_to_live_socket`.
4. **Offline-First & Mobile Edge-to-Edge UI**:
   - Use `@crapload/client`'s IndexedDB mutation queue (`Idempotency-Key` auto-replay) and composables (`useNetwork`, `useHaptics`, `useShare`, `useWakeLock`, `useKeyboardInset`, `useI18n`).
   - Always use CSS logical properties (`ms-*`, `me-*`, `ps-*`, `pe-*`, `start-*`, `end-*`) for first-class RTL support and check with `bun run typecheck` + `bun run format:check`.
