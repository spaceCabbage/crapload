<script setup lang="ts">
import { computed, reactive, shallowRef } from 'vue'
import {
  PhArchive,
  PhBell,
  PhCommand,
  PhDesktop,
  PhDeviceMobile,
  PhMoon,
  PhSliders,
  PhSparkle,
  PhSun,
  PhTrash,
  PhTranslate,
} from '@phosphor-icons/vue'
import { useI18n, useTheme, type ThemeMode } from '../../runtime/composables'
import type { PresenceMember } from '../../runtime/presence'
import {
  AppShell,
  BottomSheet,
  BottomTabBar,
  CommandPalette,
  InstallPrompt,
  OfflineBanner,
  PresenceAvatars,
  PullToRefresh,
  Skeleton,
  SwipeActions,
  ToastContainer,
  TopAppBar,
  useToast,
  type BottomTabItem,
  type CommandPaletteItem,
  type SwipeActionItem,
} from '../mobile'
import {
  Alert,
  Avatar,
  Badge,
  Button,
  Card,
  Checkbox,
  Dropdown,
  DropdownItem,
  FormField,
  Input,
  Modal,
  Progress,
  Radio,
  RadioGroup,
  Select,
  Spinner,
  Switch,
  Textarea,
  type UIColor,
  type UISize,
  type UIVariant,
} from '../ui'

const { theme, resolvedTheme, setTheme } = useTheme()
const { locale, dir, setLocale } = useI18n({
  en: { title: 'Crapload UI Showcase' },
  he: { title: 'תצוגת רכיבי Crapload' },
})
const toast = useToast()

const mobilePreview = shallowRef(false)
const activeTab = shallowRef('components')
const modalOpen = shallowRef(false)
const sheetOpen = shallowRef(false)
const paletteOpen = shallowRef(false)
const simulateOffline = shallowRef(false)
const showIosInstall = shallowRef(true)
const showAlert = shallowRef(true)
const lastRefreshedAt = shallowRef<string>('Never')

const COLORS: UIColor[] = ['primary', 'secondary', 'accent', 'success', 'warning', 'error', 'info']
const VARIANTS: UIVariant[] = ['solid', 'outline', 'ghost', 'soft']
const SIZES: UISize[] = ['sm', 'md', 'lg']
const selectedSize = shallowRef<UISize>('md')

const formState = reactive({
  name: 'Ada Lovelace',
  role: 'admin',
  bio: 'Async Python 3.13 + Vue 3 edge-to-edge fullstack engineering.',
  agreed: true,
  notifications: true,
  plan: 'pro',
  progress: 68,
})

const SELECT_OPTIONS = [
  { label: 'Administrator', value: 'admin' },
  { label: 'Maintainer', value: 'maintainer' },
  { label: 'Viewer', value: 'viewer' },
]

const SAMPLE_MEMBERS: PresenceMember[] = [
  { id: '1', name: 'Ada Lovelace', meta: {} },
  { id: '2', name: 'Grace Hopper', meta: {} },
  { id: '3', name: 'Alan Turing', meta: {} },
  { id: '4', name: 'Margaret Hamilton', meta: {} },
  { id: '5', name: 'Donald Knuth', meta: {} },
  { id: '6', name: 'Barbara Liskov', meta: {} },
]

const TAB_ITEMS: BottomTabItem[] = [
  { id: 'components', label: 'UI Kit', icon: PhSparkle },
  { id: 'forms', label: 'Forms', icon: PhSliders },
  { id: 'mobile', label: 'Mobile', icon: PhDeviceMobile, badge: 3 },
  { id: 'alerts', label: 'Alerts', icon: PhBell },
]

const COMMAND_ITEMS: CommandPaletteItem[] = [
  {
    id: 'theme-toggle',
    title: 'Toggle Light / Dark Theme',
    subtitle: 'Switch between light and dark color schemes',
    group: 'Appearance',
    icon: PhSun,
    shortcut: 'T',
    action: () => setTheme(resolvedTheme.value === 'dark' ? 'light' : 'dark'),
  },
  {
    id: 'rtl-toggle',
    title: 'Toggle RTL Direction',
    subtitle: 'Switch between English (LTR) and Hebrew (RTL)',
    group: 'Appearance',
    icon: PhTranslate,
    shortcut: 'R',
    action: () => setLocale(dir.value === 'rtl' ? 'en' : 'he'),
  },
  {
    id: 'open-sheet',
    title: 'Open Mobile Bottom Sheet',
    subtitle: 'Preview swipe-to-dismiss mobile sheet',
    group: 'Mobile',
    icon: PhDeviceMobile,
    action: () => {
      sheetOpen.value = true
    },
  },
  {
    id: 'toast-success',
    title: 'Trigger Success Toast',
    subtitle: 'Dispatch a haptic-enabled toast notification',
    group: 'Feedback',
    icon: PhBell,
    action: () => toast.success('Saved successfully', { description: 'All changes synced.' }),
  },
]

const SWIPE_LEADING: SwipeActionItem[] = [
  { id: 'archive', label: 'Archive', color: 'info', icon: PhArchive },
]

const SWIPE_TRAILING: SwipeActionItem[] = [
  { id: 'delete', label: 'Delete', color: 'error', icon: PhTrash },
]

const THEME_MODES: ThemeMode[] = ['light', 'dark', 'system']

const frameClass = computed(() =>
  mobilePreview.value
    ? 'mx-auto w-[390px] max-w-full rounded-[2rem] border-4 border-border shadow-2xl overflow-hidden bg-background'
    : 'w-full',
)

async function handlePullRefresh() {
  await new Promise((resolve) => setTimeout(resolve, 700))
  lastRefreshedAt.value = new Date().toLocaleTimeString()
  toast.info('Refreshed', { description: `Updated at ${lastRefreshedAt.value}` })
}

function handleSwipeAction(actionId: string) {
  toast.info(`Swipe action: ${actionId}`)
}
</script>

<template>
  <div :dir="dir" class="min-h-[100dvh] bg-muted/30 text-foreground">
    <ToastContainer />
    <CommandPalette v-model:open="paletteOpen" :items="COMMAND_ITEMS" />

    <div :class="frameClass">
      <AppShell :has-bottom-bar="true" max-width="7xl">
        <template #banner>
          <OfflineBanner
            :force-offline="simulateOffline"
            :force-pending-count="simulateOffline ? 2 : 0"
          />
        </template>

        <template #top-bar>
          <TopAppBar
            title="Crapload UI Showcase"
            subtitle="Tailwind v4 OKLCH + Vue 3 + Mobile-First"
          >
            <template #trailing>
              <div class="flex flex-wrap items-center gap-1.5">
                <Button size="sm" variant="outline" color="secondary" @click="paletteOpen = true">
                  <template #leading>
                    <PhCommand class="size-3.5" aria-hidden="true" />
                  </template>
                  Cmd+K
                </Button>

                <Button
                  size="sm"
                  :variant="mobilePreview ? 'solid' : 'outline'"
                  :color="mobilePreview ? 'primary' : 'secondary'"
                  @click="mobilePreview = !mobilePreview"
                >
                  <template #leading>
                    <PhDeviceMobile v-if="!mobilePreview" class="size-3.5" aria-hidden="true" />
                    <PhDesktop v-else class="size-3.5" aria-hidden="true" />
                  </template>
                  {{ mobilePreview ? 'Full' : '390px' }}
                </Button>

                <Button
                  size="sm"
                  :variant="dir === 'rtl' ? 'solid' : 'outline'"
                  :color="dir === 'rtl' ? 'accent' : 'secondary'"
                  @click="setLocale(dir === 'rtl' ? 'en' : 'he')"
                >
                  <template #leading>
                    <PhTranslate class="size-3.5" aria-hidden="true" />
                  </template>
                  {{ dir.toUpperCase() }}
                </Button>

                <div class="inline-flex rounded-xl border border-border bg-muted/50 p-0.5">
                  <button
                    v-for="mode in THEME_MODES"
                    :key="mode"
                    type="button"
                    :class="[
                      'min-h-9 rounded-lg px-2.5 text-xs font-medium capitalize transition-colors cursor-pointer',
                      theme === mode
                        ? 'bg-background text-foreground shadow-xs'
                        : 'text-muted-foreground hover:text-foreground',
                    ]"
                    @click="setTheme(mode)"
                  >
                    <PhSun
                      v-if="mode === 'light'"
                      class="inline size-3.5 me-1"
                      aria-hidden="true"
                    />
                    <PhMoon
                      v-else-if="mode === 'dark'"
                      class="inline size-3.5 me-1"
                      aria-hidden="true"
                    />
                    {{ mode }}
                  </button>
                </div>
              </div>
            </template>
          </TopAppBar>
        </template>

        <PullToRefresh :on-refresh="handlePullRefresh" class="p-4 sm:p-6 space-y-8">
          <!-- Collaboration & Status Header -->
          <section
            class="flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-border bg-card p-4"
          >
            <div>
              <p class="text-sm font-semibold">Live Collaboration & Edge-to-Edge Controls</p>
              <p class="text-xs text-muted-foreground">
                Pull down anywhere above to test PullToRefresh (last: {{ lastRefreshedAt }}).
                Locale: {{ locale }}.
              </p>
            </div>
            <div class="flex flex-wrap items-center gap-3">
              <PresenceAvatars :members="SAMPLE_MEMBERS" :max="4" />
              <Switch
                v-model="simulateOffline"
                label="Simulate Offline"
                size="sm"
                color="warning"
              />
            </div>
          </section>

          <!-- 7 x 4 x 3 Variant Matrix -->
          <section class="space-y-4">
            <div class="flex flex-wrap items-center justify-between gap-3">
              <div>
                <h2 class="text-lg font-bold tracking-tight">
                  7 &times; 4 &times; 3 Variant Matrix
                </h2>
                <p class="text-xs text-muted-foreground">
                  7 OKLCH colors &times; 4 variants (solid, outline, ghost, soft) &times; 3 sizes
                  (sm, md, lg)
                </p>
              </div>
              <div class="inline-flex gap-1.5">
                <Button
                  v-for="s in SIZES"
                  :key="s"
                  size="sm"
                  :variant="selectedSize === s ? 'solid' : 'outline'"
                  @click="selectedSize = s"
                >
                  Size: {{ s }}
                </Button>
              </div>
            </div>

            <Card padding="md">
              <div class="space-y-3 overflow-x-auto">
                <div
                  v-for="color in COLORS"
                  :key="color"
                  class="flex flex-wrap items-center gap-2.5 py-1.5 border-b border-border/50 last:border-b-0"
                >
                  <span
                    class="w-24 shrink-0 text-xs font-semibold capitalize text-muted-foreground"
                  >
                    {{ color }}
                  </span>
                  <Button
                    v-for="variant in VARIANTS"
                    :key="`${color}-${variant}`"
                    :color="color"
                    :variant="variant"
                    :size="selectedSize"
                    haptic
                  >
                    {{ variant }}
                  </Button>
                  <Badge :color="color" variant="soft" :size="selectedSize" dot class="ms-auto">
                    {{ color }}
                  </Badge>
                </div>
              </div>
            </Card>
          </section>

          <!-- UI Components Grid -->
          <section class="grid grid-cols-1 lg:grid-cols-2 gap-6">
            <Card>
              <template #header>
                <div class="flex items-center justify-between">
                  <h3 class="text-base font-semibold">Form Controls</h3>
                  <Badge color="accent" variant="soft">RTL Ready</Badge>
                </div>
              </template>

              <div class="space-y-4">
                <FormField label="Full Name" hint="Logical padding and clearable action" required>
                  <Input v-model="formState.name" placeholder="Enter your name" clearable />
                </FormField>

                <FormField label="Role">
                  <Select
                    v-model="formState.role"
                    :options="SELECT_OPTIONS"
                    placeholder="Choose role"
                  />
                </FormField>

                <FormField label="Bio">
                  <Textarea v-model="formState.bio" auto-resize show-count :max-length="200" />
                </FormField>

                <div class="flex flex-wrap items-center gap-6">
                  <Checkbox v-model="formState.agreed" label="Accept terms" color="success" />
                  <Switch v-model="formState.notifications" label="Push alerts" color="primary" />
                </div>

                <RadioGroup v-model="formState.plan" orientation="horizontal" label="Plan">
                  <Radio value="free" label="Free" />
                  <Radio value="pro" label="Pro" color="accent" />
                  <Radio value="team" label="Team" color="success" />
                </RadioGroup>
              </div>
            </Card>

            <Card>
              <template #header>
                <div class="flex items-center justify-between">
                  <h3 class="text-base font-semibold">Feedback, Overlays & Avatars</h3>
                  <Spinner size="sm" color="primary" />
                </div>
              </template>

              <div class="space-y-4">
                <div class="flex flex-wrap items-center gap-3">
                  <Avatar name="Ada Lovelace" status="online" size="md" color="primary" />
                  <Avatar
                    name="Grace Hopper"
                    status="busy"
                    size="md"
                    color="accent"
                    shape="rounded"
                  />
                  <Avatar name="Alan Turing" status="away" size="lg" color="success" />
                </div>

                <Progress
                  :value="formState.progress"
                  label="Deployment Progress"
                  show-value
                  color="primary"
                />
                <Progress indeterminate label="Background Sync" color="info" size="sm" />

                <Alert
                  v-if="showAlert"
                  color="success"
                  variant="soft"
                  title="Edge-to-Edge Ready"
                  description="Safe-area insets, virtual keyboard offsets, and OKLCH dark tokens active."
                  dismissible
                  @dismiss="showAlert = false"
                />

                <div class="flex flex-wrap gap-2">
                  <Button color="primary" @click="modalOpen = true">Open Modal</Button>
                  <Button color="accent" variant="soft" @click="sheetOpen = true"
                    >Open BottomSheet</Button
                  >
                  <Button
                    color="success"
                    variant="outline"
                    @click="toast.success('Deployed!', { description: 'Container healthy.' })"
                  >
                    Toast
                  </Button>

                  <Dropdown>
                    <template #trigger="{ toggle }">
                      <Button color="secondary" variant="outline" @click.stop="toggle()">
                        Dropdown
                      </Button>
                    </template>
                    <DropdownItem @select="toast.info('Profile selected')">Profile</DropdownItem>
                    <DropdownItem @select="toast.info('Settings selected')">Settings</DropdownItem>
                    <DropdownItem destructive @select="toast.error('Deleted item')"
                      >Delete</DropdownItem
                    >
                  </Dropdown>
                </div>
              </div>
            </Card>
          </section>

          <!-- Mobile Primitives -->
          <section class="grid grid-cols-1 lg:grid-cols-2 gap-6">
            <Card>
              <template #header>
                <h3 class="text-base font-semibold">SwipeActions & Skeletons</h3>
              </template>
              <div class="space-y-4">
                <SwipeActions
                  :leading-actions="SWIPE_LEADING"
                  :trailing-actions="SWIPE_TRAILING"
                  class="border border-border"
                  @action="handleSwipeAction"
                >
                  <div class="flex items-center justify-between p-4">
                    <div>
                      <p class="text-sm font-semibold">Swipe left or right on touch</p>
                      <p class="text-xs text-muted-foreground">
                        Reveals Archive (start) or Delete (end)
                      </p>
                    </div>
                    <Badge color="info" variant="soft">Swipe</Badge>
                  </div>
                </SwipeActions>

                <Skeleton variant="card" />
              </div>
            </Card>

            <div class="space-y-4">
              <InstallPrompt
                v-if="showIosInstall"
                force-ios-hint
                @dismiss="showIosInstall = false"
              />
              <Card variant="soft">
                <p class="text-sm font-semibold">Keyboard & Safe-Area Tokens</p>
                <p class="mt-1 text-xs text-muted-foreground leading-relaxed">
                  Use <code class="font-mono">.pt-safe</code>,
                  <code class="font-mono">.pb-safe</code>, <code class="font-mono">.ps-safe</code>,
                  <code class="font-mono">.pe-safe</code>,
                  <code class="font-mono">.min-h-dvh-safe</code>, and
                  <code class="font-mono">.pb-keyboard</code>
                  for native-feeling mobile PWAs.
                </p>
              </Card>
            </div>
          </section>
        </PullToRefresh>

        <template #bottom-bar>
          <BottomTabBar
            :items="TAB_ITEMS"
            :active-id="activeTab"
            :fixed="!mobilePreview"
            :hide-on-desktop="false"
            @select="(item) => (activeTab = item.id)"
          />
        </template>
      </AppShell>
    </div>

    <Modal
      v-model:open="modalOpen"
      title="Crapload Modal"
      description="Accessible dialog with Escape & focus restore."
    >
      <p class="text-sm text-muted-foreground">
        Built with native Teleport, logical spacing, and zero external dependencies.
      </p>
      <template #footer="{ close }">
        <Button variant="ghost" color="secondary" @click="close">Cancel</Button>
        <Button color="primary" @click="close">Confirm</Button>
      </template>
    </Modal>

    <BottomSheet
      v-model:open="sheetOpen"
      title="Mobile Bottom Sheet"
      description="Drag the handle down to dismiss, or type while the virtual keyboard opens."
      show-close
    >
      <div class="space-y-4">
        <FormField label="Quick Note">
          <Input placeholder="Tap to test keyboard inset padding..." />
        </FormField>
        <Button block color="primary" @click="sheetOpen = false">Done</Button>
      </div>
    </BottomSheet>
  </div>
</template>
