---
title: Security & Hardening
slug: security
description: Defense-in-depth threat model, TOTP 2FA, brute-force lockouts, EncryptedField AEAD, strict CORS, body size limits, and Tailscale-only Swarm security.
order: 5
---

# Security & Hardening

Crapload is designed fail-closed from HTTP edge to database column so SaaS and enterprise applications stay hardened by default without bespoke security plumbing.

## 1. Transport, Headers & Payload Limits

| Protection | Mechanism | Behavior |
|---|---|---|
| **Security Headers + CSP Nonces** | `SecurityHeadersMiddleware` | Sets `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy`, per-request CSP nonce, and `Strict-Transport-Security` outside development. |
| **Strict CORS** | `CORSMiddleware` | Exact origin allowlist (`CORS_ALLOWED_ORIGINS`). Refuses wildcard `*` whenever `CORS_ALLOW_CREDENTIALS=true` (raises `403` `insecure_cors_config`) and always emits `Vary: Origin`. |
| **Allowed Hosts** | `AllowedHostsMiddleware` | Rejects mismatched `Host` headers against `ALLOWED_HOSTS`. |
| **CSRF Defense-in-Depth** | `CSRFMiddleware` | Validates both `Sec-Fetch-Site` (`same-origin` / `same-site` / `none`) and HMAC-signed CSRF tokens on cookie mutations while exempting safe methods and `Bearer` PAT traffic. |
| **Payload Cap (DoS Guard)** | `BodySizeLimitMiddleware` | Enforces `MAX_REQUEST_BODY_BYTES` (default `10 MiB`) on both `Content-Length` and actual body bytes (`413 Payload Too Large`). |
| **Maintenance Mode** | `MaintenanceMiddleware` | Returns `503` + `Retry-After: 60` via `MAINTENANCE_MODE=true` or Valkey `crapload:maintenance=1`, while keeping `/api/health`, `/api/ping`, and `/admin` reachable. |
| **Production Error Redaction** | `ExceptionMiddleware` | When `DEBUG=false`, suppresses stack traces, file paths, request headers, and SQL queries — strictly returning `{"error": "Internal server error"}`. |

---

## 2. Authentication, TOTP 2FA & Account Lockout

- **Passwords**: Hashed exclusively via pure-stdlib `hashlib.scrypt` with 16-byte CSPRNG salts (`hash_password` / `verify_password`).
- **RFC 6238 TOTP 2FA (`crapload.auth.totp`)**:
  - `TOTPSetupView`, `TOTPConfirmView`, `TOTPVerifyView`, `TOTPDisableView`.
  - Secrets are stored encrypted at rest via `EncryptedField` on `TOTPDevice`.
  - Generates 8 single-use `XXXX-XXXX` backup recovery codes stored only as SHA-256 digests (`consume_recovery_code`).
- **Brute-Force Account Lockout (`crapload.auth.lockout`)**:
  - `LoginView` checks `AccountLockout` (`AUTH_MAX_FAILED_LOGINS=5`, `AUTH_LOCKOUT_SECONDS=900`) backed by Valkey (with in-memory fallback) before password verification, returning `429` + `Retry-After` and logging security events.
- **Sessions & PATs**: Raw tokens are never stored — only SHA-256 digests in PostgreSQL and Valkey (`HttpOnly`, `SameSite=Lax`, `Secure` in staging/prod).

---

## 3. Data Encryption & Secret Management

- **At-Rest Field Encryption (`EncryptedField`)**:
  - Uses `encrypt_value` / `decrypt_value` (`enc$v2$<nonce>$<ct_and_tag>`): OpenSSL-backed AES-256-GCM AEAD via `cryptography` with HKDF-SHA256 key derivation (plus backward-compatible `enc$v1$` fallback decryption).
  - Configured via `FIELD_ENCRYPTION_KEY` (falling back to `SECRET_KEY` with fallback rotation support).
- **Docker Swarm `*_FILE` Secrets**:
  - `Settings.from_env()` automatically resolves `<KEY>_FILE` (`/run/secrets/...`) whenever `<KEY>` is unset or empty.
  - Sync credentials cleanly into Swarm via `crapload swarm sync-secrets`.

---

## 4. Infrastructure, Swarm & `/admin` Isolation

- **No Docker Socket on the Web Server**: `server` runs unprivileged (`10001:10001`), `cap_drop: [ALL]`, never mounts `/var/run/docker.sock`.
- **Read-Only Swarm Agent Sidecar**: `GET /admin/swarm` queries the manager-pinned `crapload swarm-agent` sidecar (`SWARM_AGENT_URL`), which enforces Bearer constant-time auth, rejects all non-`GET` methods (`405`) and non-allowlisted paths (`403` for `/containers`, `/secrets`, `/exec`), and strips `JoinTokens` / `UnlockKey`.
- **Fail-Closed Opt-Out Multi-Tenancy (`TenantAwareModel`)**: Tenant-scoped models inherit from `TenantAwareModel`, filter strictly via `ContextVar` `tenant_context()` (returning 0 rows when no tenant is active), provide `.all_objects` only as an explicit escape hatch, and opt out cleanly for single-tenant apps via `MULTI_TENANCY_ENABLED=false`.
- **Zero-Exposure Dev Networking + Tailscale Serve**: `docker-compose.yml` + `docker-compose.dev.yml` bind strictly to `127.0.0.1` (`make up ts` auto-detects `tailscale status --json` and runs `tailscale serve --bg --https=443 http://127.0.0.1:8080`), while `Caddyfile` redacts `Authorization`, `Cookie`, and `Set-Cookie` from access logs.
- **SSRF & Secret Hygiene**: Outbound webhooks/alerts run `validate_outbound_url`; `crapload doctor --json` scans `server/` for leaked live key literals (`sk_live_`, `ghp_`, `AKIA...`, private keys), checks `docker-stack.yml` non-root/`cap_drop` posture, and audits `.env` secrets.
