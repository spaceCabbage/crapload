<script setup lang="ts">
import { ref } from 'vue'
import {
  Alert,
  Button,
  Card,
  FormField,
  Input,
  Link,
  router,
  useHead,
  useMutation,
  useTransport,
} from '@crapload/client'
import { PhUserPlus } from '@phosphor-icons/vue'

const props = defineProps<{
  appName: string
  allowRegistration?: boolean
}>()

useHead({ title: `Create Account — ${props.appName}` })

const transport = useTransport()
const email = ref('')
const password = ref('')
const error = ref('')

const { mutateAsync: register, isPending: loading } = useMutation<
  unknown,
  { email: string; password: string }
>((vars) => transport.post('/api/auth/register', vars))

async function submitRegister() {
  error.value = ''
  try {
    await register({ email: email.value, password: password.value })
    await router.visit('/dashboard')
  } catch (err) {
    error.value = err instanceof Error ? err.message : 'Registration failed'
  }
}
</script>

<template>
  <main class="flex min-h-dvh items-center justify-center bg-background px-4 py-12 text-foreground">
    <Card class="w-full max-w-md space-y-5" padding="lg">
      <div class="space-y-1.5">
        <div class="inline-flex items-center gap-2 text-sm font-semibold text-primary">
          <PhUserPlus class="size-5" weight="duotone" />
          <span>{{ appName }}</span>
        </div>
        <h1 class="text-2xl font-bold tracking-tight">Create your account</h1>
        <p class="text-sm text-muted-foreground">
          Minimum 10-character password hashed via pure-stdlib scrypt.
        </p>
      </div>

      <Alert v-if="error" color="error" :title="error" />

      <form v-if="allowRegistration !== false" class="space-y-4" @submit.prevent="submitRegister">
        <FormField label="Work Email">
          <Input v-model="email" type="email" required placeholder="you@company.com" />
        </FormField>

        <FormField label="Password (min 10 chars)">
          <Input v-model="password" type="password" required placeholder="••••••••••••" />
        </FormField>

        <Button type="submit" color="primary" class="w-full justify-center" :loading="loading">
          <span>Create Account</span>
        </Button>
      </form>

      <Alert v-else color="warning" title="Self-registration is disabled in this environment." />

      <div
        class="flex items-center justify-between border-t border-border pt-4 text-xs text-muted-foreground"
      >
        <Link href="/" class="hover:text-foreground">Back home</Link>
        <Link href="/login" class="font-medium text-primary hover:underline"
          >Already have an account?</Link
        >
      </div>
    </Card>
  </main>
</template>
