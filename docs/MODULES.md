---
title: Modules
slug: modules
category: Reference
description: Complete reference for crapload's ModuleRegistry architecture and every built-in toggleable battery module.
order: 3
---

# Built-in Modules & Batteries

Crapload ships its batteries as explicit, composable Python packages and `Module` descriptors registered through `ModuleRegistry` (`crapload.modules`). Nothing is bolted on invisibly: modules are enabled via `ENABLED_MODULES` and configured via typed fields in `crapload.config.Settings` (`.env` / `.env.<ENVIRONMENT>`).

## Configuration Model

Configure active modules and fine-grained toggles in `.env`:

```ini
ENABLED_MODULES=auth,rbac,sessions,admin,jobs,email,media,notifications,audit,feature_flags,fts,pwa,billing,webhooks,ai

# Auth toggles
AUTH_ALLOW_REGISTRATION=false
AUTH_ALLOW_PASSWORD_RESET=true
AUTH_ALLOW_MAGIC_LINKS=false

# Admin IP/CIDR allowlist
ADMIN_ENABLED=true
ADMIN_ALLOWED_IPS=127.0.0.1/32,100.64.0.0/10
```

---

## Identity, Access & Multi-Tenancy

### 1. `auth` (`crapload.auth`)
Valkey-cached PostgreSQL cookie sessions (`HttpOnly`, `Secure`, `SameSite`) paired with Personal API Tokens (`Authorization: Bearer crp_...`), email verification, password reset, and magic links.
- **Key symbols**: `AuthMiddleware`, `SessionManager`, `Session`, `PersonalAccessToken`, `EmailToken`, `LoginView`, `LogoutView`, `RegisterView`, `ProfileView`, `SessionsView`, `APITokenView`, `EmailVerifyView`, `PasswordResetRequestView`, `PasswordResetConfirmView`, `MagicLinkRequestView`, `MagicLinkVerifyView`.
- **`.env` flags**: `AUTH_ALLOW_REGISTRATION`, `AUTH_ALLOW_PASSWORD_RESET`, `AUTH_ALLOW_MAGIC_LINKS`, `SESSION_TTL_SECONDS`.

### 2. `passkeys` (`crapload.auth.passkeys`)
Pure-Python FIDO2 / WebAuthn registration and passwordless sign-in with stdlib CBOR/COSE parsing.
- **Key symbols**: `PasskeyService`, `WebAuthnCredential`, `WebAuthnBeginRegisterView`, `WebAuthnFinishRegisterView`, `WebAuthnBeginLoginView`, `WebAuthnFinishLoginView`.
- **`.env` flags**: `PASSKEY_RP_ID`, `PASSKEY_RP_NAME`.

### 3. `oauth` (`crapload.auth.oauth`)
Zero-SDK OAuth2 login flows for Google and GitHub with PKCE (`generate_pkce_pair`) and signed `state` CSRF validation.
- **Key symbols**: `GoogleOAuthProvider`, `GitHubOAuthProvider`, `OAuthAccount`, `OAuthBeginView`, `OAuthCallbackView`.
- **`.env` flags**: `OAUTH_GOOGLE_CLIENT_ID`, `OAUTH_GOOGLE_CLIENT_SECRET`, `OAUTH_GITHUB_CLIENT_ID`, `OAUTH_GITHUB_CLIENT_SECRET`.

### 4. `rbac` (`crapload.rbac`)
Role-based access control integrated with `crapload.cbv.permissions` (`HasPermission`, `HasGroup`, `IsStaff`, `IsSuperuser`).
- **Models**: `User`, `Group`, `Permission`, `UserGroup`, `GroupPermission`, `UserPermission`.

### 5. `workspaces` (`crapload.workspaces`)
Toggleable multi-tenant organization isolation with role memberships, signed email invitations, active workspace context middleware, and automatic tenant scoping (`TenantMixin`).
- **Key symbols**: `Workspace`, `WorkspaceMember`, `WorkspaceInvite`, `WorkspaceMiddleware`, `TenantMixin`, `WorkspaceListCreateView`, `WorkspaceSwitchView`, `WorkspaceInviteView`, `WorkspaceAcceptInviteView`.

---

## Application & Platform Batteries

### 6. `billing` (`crapload.billing`)
Pure-stdlib Stripe billing implementing the **"Stay Sane Implementing Stripe"** pattern:
1. Eagerly bind customer before checkout via `get_or_create_stripe_customer()`.
2. Funnel both the race-free checkout return (`BillingSuccessSyncView`) and allowlisted webhooks (`StripeWebhookView` checking `ALLOWED_STRIPE_EVENTS`) through one authoritative `sync_stripe_data_to_db()` function updating PostgreSQL and Valkey (`crapload:stripe:customer:<id>`).
- **Models**: `StripeCustomer`, `Plan`, `Subscription`, `Order`, `CreditTransaction`, `UsageEvent`, `Entitlement`.
- **Views & Guards**: `BillingPlansView`, `BillingCheckoutView`, `BillingSuccessSyncView`, `BillingPortalView`, `BillingStatusView`, `StripeWebhookView`, `EntitlementService`, `HasEntitlement`, `WithinQuota`.
- **`.env` flags**: `STRIPE_API_KEY`, `STRIPE_WEBHOOK_SECRET`, `STRIPE_SUCCESS_PATH`, `STRIPE_CANCEL_PATH`.

### 7. `ai` (`crapload.ai`)
Provider-agnostic async LLM client and pluggable service layer defaulting to **Gemini** (`gemini-2.5-flash`) with 1-line swaps to **OpenAI**, **Anthropic**, local **Ollama**, or any custom `AIProviderProtocol` drop-in over pure stdlib HTTP/SSE.
- **Key symbols**: `AIService`, `AIProviderProtocol`, `AIProviderRegistry`, `default_ai_providers`, `AIClient`, `AIResponse`, `AIChunk`, `AIUsageRecord`, `WithinAIBudget`, `stream_to_live_socket`.
- **`.env` flags**: `AI_PROVIDER` (`gemini` default), `AI_MODEL`, `GEMINI_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `OLLAMA_BASE_URL`.

### 8. `webhooks` (`crapload.webhooks`)
Verified inbound webhook receiver (HMAC-SHA256 + timestamp tolerance + Postgres dedupe via `InboundWebhookEvent`) and SSRF-validated outbound webhook dispatcher with exponential retry backoff and delivery logging.
- **Key symbols**: `InboundWebhookView`, `InboundWebhookDispatcher`, `InboundWebhookEvent`, `OutboundWebhookService`, `WebhookEndpoint`, `WebhookDelivery`, `validate_webhook_url`.

### 9. `jobs` (`crapload.jobs`)
PostgreSQL `SELECT ... FOR UPDATE SKIP LOCKED` persistent task queue, `@task` decorator, retries, `DeadLetterJob` tracking, and `CronScheduler`.
- **Key symbols**: `JobQueue`, `JobRecord`, `DeadLetterJob`, `CronScheduler`, `CronJob`, `CronExpression`, `task`.

### 10. `email` (`crapload.email`)
Smart transactional email backend: writes previews to `ConsoleEmailBackend` or `MailboxEmailBackend` (`/dev/mailbox` `MailboxDevView`) in development, and sends via `ResendEmailBackend` or `SMTPEmailBackend` in staging/production.
- **Key symbols**: `SmartEmailBackend`, `AsyncEmailDispatcher`, `EmailMessage`, `StoredEmail`, `MailboxDevView`, `render_email_template`.
- **`.env` flags**: `EMAIL_BACKEND`, `DEFAULT_FROM_EMAIL`, `RESEND_API_KEY`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_USE_TLS`.

### 11. `media` (`crapload.media`)
Traversal-safe local filesystem storage (`LocalMediaStorage`), pure-Python S3/R2 SigV4 client (`S3Storage` with presigned URLs), magic-byte MIME validation (`validate_media_upload`), and `MediaUploadView`.
- **`.env` flags**: `MEDIA_BACKEND`, `S3_ENDPOINT`, `S3_BUCKET`, `S3_ACCESS_KEY`, `S3_SECRET_KEY`, `S3_REGION`.

### 12. `feature_flags` (`crapload.flags`)
Valkey-cached boolean/rollout/rule feature flags and dynamic runtime settings (`FeatureFlag`, `RuntimeSetting`, `FlagService`), paired with `useFlag()` in `@crapload/client`.

### 13. `notifications` (`crapload.notifications`)
In-app persistent notification center (`Notification`, `NotificationService`, `NotificationListView`, `NotificationMarkReadView`) pushed in real time via `ChannelHub`.

### 14. `audit` (`crapload.audit`)
Immutable security and model audit trail (`AuditLog`, `record_audit`, `install_audit_hooks`) wired to `crapload.signals` for auth, RBAC, impersonation, and model mutations.

### 15. `errors` & `alerts` (`crapload.errors`, `crapload.alerts`)
Self-hosted stack-fingerprinted error inbox (`ErrorGroup`, `ErrorEvent`, `ErrorInbox`, `BrowserErrorIntakeView`) paired with SSRF-safe outbound `AlertDispatcher` for Slack, Discord, Telegram, and signed webhooks.
- **`.env` flags**: `ALERT_WEBHOOK_URL`, `ALERT_SLACK_WEBHOOK_URL`, `ALERT_DISCORD_WEBHOOK_URL`, `ALERT_TELEGRAM_BOT_TOKEN`, `ALERT_TELEGRAM_CHAT_ID`.

### 16. `admin` (`crapload.admin`)
Per-app `LiveView`-powered `/admin` Control Plane (`@admin_site.register`, `ModelAdmin`, `AdminAction`, `admin_router`) featuring:
- Model CRUD, search, filters, bulk actions, CSV/JSON export, and `SoftDeleteModel` Trash Bin
- Users, sessions, RBAC, and audited user impersonation
- Live Ops metrics (`/admin/ops`), Swarm Cluster (`/admin/swarm`), Analytics (`/admin/analytics`), Jobs (`/admin/jobs`), Feature Flags (`/admin/flags`), Mail (`/admin/mail`), Audit (`/admin/audit`), Error Inbox (`/admin/errors`), Webhooks (`/admin/webhooks`), Billing (`/admin/billing`), and AI (`/admin/ai`)
- Locked behind `IsAdminControlPlaneAccess`, `AdminAccessGuard`, `AdminSecurityMiddleware`, and `ADMIN_ALLOWED_IPS`.

### 17. `i18n`, `fts`, `pgvector`, & `pwa`
- **`crapload.i18n`**: Server locale negotiation (`Accept-Language`), `I18nCatalog`, `I18nMiddleware`, and RTL detection (`is_rtl`, `RTL_LOCALES`).
- **`fts` & `pgvector` (`crapload.orm`)**: `SearchVectorField` (`TSVECTOR` + GIN + `.search()`), `VectorField` (`VECTOR(N)` + HNSW + `.nearest()`), plus `EncryptedField` (at-rest AEAD encryption).
- **`crapload.pwa`**: `ManifestView`, `ServiceWorkerView`, `PushSubscribeView`, `WebPushService`, and `generate_vapid_keypair()`.

### 18. Enterprise Utilities (`bugs`, `cache`, `seo`, `analytics`, `auth.totp`, `auth.lockout`, `db.profiler`, `tenancy`)
- **`crapload.bugs`**: Zero-dep in-app bug reporter (`BugReport`, `bugs_router` at `/api/bugs`, correlated redacted server logs, screenshot attachments, floating `<BugReportWidget />` + `/bugs` triage page, and `crapload pull-bugs` / `make pull-bugs` AI Markdown/JSON export).
- **`crapload.orm.tenancy`**: Fail-closed `TenantAwareModel` + `tenant_context()` + `.all_objects` escape hatch configurable via `MULTI_TENANCY_ENABLED=true|false`.
- **`crapload.cache`**: `Cache` + `@cached` decorator supporting Valkey/Redis + bounded LRU memory, singleflight stampede locks (`get_or_set`), and O(1) versioned tag invalidation (`invalidate_tag`).
- **`crapload.seo`**: `SitemapEntry`, `SitemapView` (`/sitemap.xml`), and `RobotsView` (`/robots.txt`).
- **`crapload.analytics`**: Cookie-free `AnalyticsEvent`, `AnalyticsCollectView` (`POST /api/analytics/event`), `summarize_analytics`, and `/admin/analytics`.
- **`crapload.auth.totp` & `lockout`**: Pure-stdlib RFC 6238 TOTP 2FA (`TOTPDevice`, recovery codes, setup/confirm/verify/disable views) and Valkey `AccountLockout` (`429` + `Retry-After`).
- **`crapload.db.profiler`**: `QueryProfilerMiddleware` (`X-Crapload-Queries`, `X-Crapload-N1-Warnings`, `STRICT_N1_CHECK`), `detect_n1`, and `assert_max_queries()`.
