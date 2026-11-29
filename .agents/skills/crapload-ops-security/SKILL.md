---
name: crapload-ops-security
description: Use this skill when configuring ports, .env overrides, Docker Compose, Caddy, Tailscale previews, firewall hardening, deploy rollbacks, S3/R2 backups, or /admin security.
---

# Crapload Ops, Tailnet Previews & Security Checklist

1. **100% `.env` Port & Bind Overrides**:
   - Never hardcode ports or `0.0.0.0` DB binds. Respect `BIND_IP`, `SERVER_PORT`, `CLIENT_PORT`, `SSR_PORT`, `POSTGRES_HOST_PORT`, `REDIS_HOST_PORT`, `CADDY_HTTP_PORT`, `CADDY_HTTPS_PORT`.
   - Bind Postgres (`5432`) and Valkey (`6379`) strictly to `${BIND_IP:-127.0.0.1}`.
   - Use `make up-ts` (`tailscale ip -4`) for private Tailnet previews instead of opening public ports.
2. **Fail-Closed Defaults**:
   - `Settings.validate()` rejects weak/default `SECRET_KEY` or `DOMAIN=localhost` in `staging`/`production`.
   - `/dev/*` views MUST return `404` outside `development`. `/admin` enforces `ADMIN_ALLOWED_IPS` CIDR allowlists, active staff/superuser RBAC, and `AuditLog` entries.
   - Outbound webhooks & alerts MUST pass `validate_outbound_url` SSRF checks.
3. **Hardened Ops Scripts (`ops/`)**:
   - `ops/provision.sh`: UFW default-deny + anti-UFW-bypass `DOCKER-USER` chain, fail2ban, sysctl, swap, non-root user.
   - `ops/deploy.sh`: `ENV=staging|production`, pre-deploy snapshot, `crapload migrate`, `/api/health` readiness gate, rollback on failure.
   - `ops/backup.sh`: encrypted `pg_dump` + media + AWS SigV4 upload (`backup`, `verify`, `restore`, `install-timer`).
4. **Verify**: Run `uv run crapload doctor --json` and `bash -n ops/*.sh` before shipping.
