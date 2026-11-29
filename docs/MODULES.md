---
title: Modules
slug: modules
description: Reference for crapload's modular ModuleRegistry architecture and all 17 built-in toggleable battery modules.
order: 3
---

# Built-in Modules & Batteries

Crapload ships its batteries as explicit, composable `Module` classes registered through `ModuleRegistry`. Nothing is bolted on invisibly: every module declares the models, migrations, routes, signals, CLI commands, and middleware it contributes, and can be toggled via `ENABLED_MODULES` or dedicated `.env` flags.

## How `ModuleRegistry` Works

Each module implements a minimal lifecycle contract in `crapload.modules`:

- **`name`**: Unique module identifier (e.g., `"auth"`, `"workspaces"`, `"jobs"`).
- **`depends_on`**: Declared dependency order resolved automatically during startup.
- **`is_enabled(settings)`**: Evaluates `ENABLED_MODULES` and module-specific `.env` flags.
- **`register_models()` / `register_routes(router)` / `register_signals()` / `register_admin(admin)`**: Wires module components only when enabled.

Configure active modules in `.env` (or `server/settings.py`):

```ini
# Comma-separated list or "all" / "default"
ENABLED_MODULES=auth,rbac,notifications,jobs,email,media,admin,fts,pwa

# Fine-grained feature toggles override behavior without removing the module
AUTH_ALLOW_REGISTRATION=false
AUTH_ALLOW_PASSWORD_RESET=true
AUTH_ALLOW_MAGIC_LINKS=true
```

---

## Module Catalog

### Identity & Access

#### 1. `auth`
Core session and token authentication backed by PostgreSQL tables and cached in Valkey.
- **`.env` flags**: `AUTH_SESSION_TTL_SECONDS`, `AUTH_COOKIE_NAME`, `AUTH_COOKIE_SAMESITE`, `AUTH_TOKEN_PREFIX`.
- **Models**: `Session`, `PersonalAPIToken`.
- **Routes**: `POST /api/auth/login`, `POST /api/auth/logout`, `GET /api/auth/me`, `GET /api/auth/sessions`, `DELETE /api/auth/sessions/:id`, `POST /api/auth/tokens`, `DELETE /api/auth/tokens/:id`.

#### 2. `registration`
Self-service user signup and email address verification. Disabled automatically in invite-only apps when `AUTH_ALLOW_REGISTRATION=false`.
- **`.env` flags**: `AUTH_ALLOW_REGISTRATION=true|false`, `AUTH_REQUIRE_EMAIL_VERIFICATION=true|false`.
- **Models**: `EmailVerificationToken`.
- **Routes**: `POST /api/auth/register`, `POST /api/auth/verify-email`, `POST /api/auth/resend-verification`.

#### 3. `password_reset`
Time-limited, single-use HMAC/CSPRNG password recovery flow dispatched via the `email` module.
- **`.env` flags**: `AUTH_ALLOW_PASSWORD_RESET=true|false`, `AUTH_RESET_TOKEN_TTL_SECONDS`.
- **Models**: `PasswordResetToken`.
- **Routes**: `POST /api/auth/forgot-password`, `POST /api/auth/reset-password`.

#### 4. `magic_links`
Passwordless email sign-in links using single-use hashed tokens and rate-limited requests.
- **`.env` flags**: `AUTH_ALLOW_MAGIC_LINKS=true|false`, `AUTH_MAGIC_LINK_TTL_SECONDS`.
- **Models**: `MagicLinkToken`.
- **Routes**: `POST /api/auth/magic-link/request`, `GET /api/auth/magic-link/verify`.

#### 5. `passkeys`
Pure-Python FIDO2 / WebAuthn registration and passwordless authentication using standard library `cryptography`/CBOR primitives.
- **`.env` flags**: `AUTH_ALLOW_PASSKEYS=true|false`, `WEBAUTHN_RP_ID`, `WEBAUTHN_RP_NAME`.
- **Models**: `PasskeyCredential`.
- **Routes**: `POST /api/auth/passkeys/register/options`, `POST /api/auth/passkeys/register/verify`, `POST /api/auth/passkeys/login/options`, `POST /api/auth/passkeys/login/verify`, `DELETE /api/auth/passkeys/:id`.

#### 6. `oauth`
Zero-SDK OAuth2 / OIDC login flows for social providers (Google, GitHub) using PKCE and CSRF `state` validation.
- **`.env` flags**: `OAUTH_GOOGLE_CLIENT_ID`, `OAUTH_GOOGLE_CLIENT_SECRET`, `OAUTH_GITHUB_CLIENT_ID`, `OAUTH_GITHUB_CLIENT_SECRET`.
- **Models**: `OAuthAccount`.
- **Routes**: `GET /api/auth/oauth/:provider/start`, `GET /api/auth/oauth/:provider/callback`.

#### 7. `rbac`
Role-based access control primitives enforced by `HasPermission(...)` and `HasGroup(...)` on CBVs.
- **`.env` flags**: `RBAC_AUTO_SYNC_PERMISSIONS=true`.
- **Models**: `User`, `Group`, `Permission`, `UserGroup`, `GroupPermission`, `UserPermission`.
- **Routes**: Managed via `/admin/rbac` (or custom CBVs).

#### 8. `workspaces`
Toggleable multi-tenant organization isolation with role-based membership, email invitations, active workspace switching, and tenant-scoped `QuerySet` helpers.
- **`.env` flags**: `WORKSPACES_ENABLED=true|false`, `WORKSPACES_AUTO_CREATE_PERSONAL=true|false`.
- **Models**: `Workspace`, `WorkspaceMember`, `WorkspaceInvite`.
- **Routes**: `GET/POST /api/workspaces`, `POST /api/workspaces/:id/switch`, `POST /api/workspaces/:id/invites`, `POST /api/workspaces/invites/accept`.

---

### Application Batteries

#### 9. `notifications`
In-app realtime notification center backed by PostgreSQL persistence and pushed immediately over active WebSocket subscriptions.
- **`.env` flags**: `NOTIFICATIONS_RETENTION_DAYS`.
- **Models**: `Notification`.
- **Routes**: `GET /api/notifications`, `POST /api/notifications/:id/read`, `POST /api/notifications/read-all`, `WS /ws` (`notifications` channel).

#### 10. `jobs`
PostgreSQL `SELECT ... FOR UPDATE SKIP LOCKED` persistent job queue, exponential backoff retries, dead-letter queue, and declarative cron scheduler.
- **`.env` flags**: `JOBS_WORKER_CONCURRENCY`, `JOBS_POLL_INTERVAL_MS`, `JOBS_MAX_RETRIES`.
- **Models**: `Job`, `DeadLetterJob`, `CronSchedule`.
- **Routes**: Exposed in `/admin/jobs` and inspected via `crapload jobs --json`.

#### 11. `email`
Unified transactional email abstraction. Writes structured previews to `/dev/mailbox` in development; sends via Resend HTTPS API or SMTP in staging/production.
- **`.env` flags**: `EMAIL_BACKEND=console|mailbox|resend|smtp`, `EMAIL_FROM`, `RESEND_API_KEY`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`.
- **Models**: `DevEmailLog` (dev/mailbox mode).
- **Routes**: `/dev/mailbox` (development only) and `/admin/mail`.

#### 12. `media`
Safe file upload validation (size limits, extension + magic-byte MIME verification) with local `/data/mediafiles` or pure-Python S3 SigV4 storage.
- **`.env` flags**: `MEDIA_BACKEND=local|s3`, `MEDIA_MAX_BYTES`, `S3_ENDPOINT`, `S3_BUCKET`, `S3_REGION`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`.
- **Models**: `MediaAsset`.
- **Routes**: `POST /api/media/upload`, `GET /media/:key` (or presigned S3 URLs).

#### 13. `admin`
Per-app `LiveView`-powered operations and data control plane (`@admin.register`), guarded by `is_superuser`, RBAC, and `ADMIN_ALLOWED_IPS`.
- **`.env` flags**: `ADMIN_ENABLED=true|false`, `ADMIN_PATH=/admin`, `ADMIN_ALLOWED_IPS=100.64.0.0/10,127.0.0.1/32`.
- **Models**: Uses registered app models + `audit` and `jobs` views.
- **Routes**: `/admin`, `/admin/models/:app/:model`, `/admin/users`, `/admin/jobs`, `/admin/flags`, `/admin/mail`, `/admin/audit`, `/admin/ops`.

#### 14. `feature_flags`
Valkey-cached runtime boolean/percentage/workspace flags and dynamic runtime settings without application redeploys.
- **`.env` flags**: `FEATURE_FLAGS_CACHE_TTL_SECONDS`.
- **Models**: `FeatureFlag`, `RuntimeSetting`.
- **Routes**: `GET /api/flags` (evaluated client flags exposed to `useFlag()`), managed in `/admin/flags`.

#### 15. `audit`
Immutable security and model change log wired automatically to `crapload.signals` (logins, failed auth, impersonation, RBAC changes, model saves/deletes).
- **`.env` flags**: `AUDIT_LOG_MODEL_MUTATIONS=true`, `AUDIT_RETENTION_DAYS`.
- **Models**: `AuditEvent`.
- **Routes**: Read-only viewer at `/admin/audit`.

#### 16. `fts`
PostgreSQL native full-text search integration using `SearchVectorField` (`tsvector` + GIN index) and weighted `ts_rank` `QuerySet.search(...)`.
- **`.env` flags**: `FTS_DEFAULT_CONFIG=english`.
- **Models**: Adds `SearchVectorField` and `GIN` index DDL generation in `crapload.migrate`.
- **Routes**: Integrated directly into `ResourceView` `?q=` filtering.

#### 17. `pwa`
Generates `/manifest.webmanifest`, a stale-while-revalidate Service Worker (`sw.js`), offline shell fallback, and pure-Python VAPID Web Push subscriptions.
- **`.env` flags**: `PWA_ENABLED=true|false`, `PWA_APP_NAME`, `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY`, `VAPID_SUBJECT`.
- **Models**: `PushSubscription`.
- **Routes**: `GET /manifest.webmanifest`, `GET /sw.js`, `POST /api/push/subscribe`, `DELETE /api/push/subscribe`.

---

## Overriding or Writing Custom Modules

Subclasses of `crapload.modules.Module` can extend or replace any built-in module by registering an override in `server/settings.py`:

```python
from crapload.modules import Module

class CustomAuthModule(Module):
    name = "auth"

    def register_routes(self, router):
        super().register_routes(router)
        router.post("/api/auth/sso-exchange", CustomSSOView)
```

Unlisted or disabled modules contribute zero routes, zero database tables, and zero middleware overhead.
