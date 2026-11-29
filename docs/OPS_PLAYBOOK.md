---
title: Ops Playbook
slug: ops-playbook
description: Production provisioning, Linux Docker firewall hardening (DOCKER-USER), multi-env deployment, encrypted S3/R2 backups, and /admin protection.
order: 4
---

# Operations & Security Playbook

Crapload treats production hardening, zero-downtime deploys, and verifiable encrypted backups as first-class framework deliverables in `ops/` and `Makefile`.

## 1. Server Provisioning (`ops/provision.sh`)

Run `make provision` (or execute `ops/provision.sh` as root) on a fresh **Debian 13 (`trixie`)** or **Ubuntu 24.04** host:

1. **Non-root deploy user**: Creates a locked-down `deploy` user with `docker` group membership and SSH key-only authentication (`PasswordAuthentication no`, `PermitRootLogin no`).
2. **Tailscale + UFW baseline**: Configures UFW default-deny incoming (`ufw default deny incoming`), allows `tailscale0` and `41641/udp` (Tailscale WireGuard), and restricts SSH to the Tailscale interface unless explicitly overridden. Public HTTP/HTTPS (`80/tcp`, `443/tcp`) is opened only for Caddy on edge-facing hosts.
3. **Kernel & swap tuning (`sysctl`)**: Configures `vm.swappiness=10`, SYN cookies, reverse-path filtering, and creates a `/swapfile` when none exists.
4. **Intrusion & patch automation**: Enables `fail2ban` and `unattended-upgrades` for automated security patches.
5. **Docker daemon hardening**: Writes `/etc/docker/daemon.json` with `"live-restore": true`, `"no-new-privileges": true`, and bounded `json-file` log rotation (`max-size: 20m`, `max-file: 5`) so container logs never fill disk.

---

## 2. Why Docker Bypasses UFW — and How `DOCKER-USER` Stops It

On Linux, Docker inserts NAT and forwarding rules in the `PREROUTING` and `DOCKER` chains **before** host `INPUT` rules evaluated by UFW. Consequently, publishing `-p 5432:5432` (`0.0.0.0:5432`) exposes PostgreSQL directly to the public internet **even when UFW says `5432` is blocked**.

Crapload enforces two layers of defense:

1. **Strict loopback / Tailnet binding in Compose**: Internal services (Postgres `5432`, Valkey `6379`, Uvicorn `8000`, Bun SSR `3001`) stay on an internal bridge network or bind strictly to `127.0.0.1` or the Tailscale IP—never `0.0.0.0`. Only Caddy binds `80`/`443`.
2. **`DOCKER-USER` anti-bypass chain (`ops/provision.sh`)**: Installs persistent `iptables` / `nftables` rules in the `DOCKER-USER` chain (which Docker always evaluates before container forwarding) dropping any unsolicited traffic from the public WAN interface (`eth0`) to container ports other than Caddy `80`/`443` while permitting `ESTABLISHED,RELATED` and `tailscale0` traffic.

Verify posture at any time:

```bash
uv run crapload doctor --json
```

---

## 3. Multi-Environment `.env` & Deployment Topologies

Crapload loads `.env` followed by `.env.<ENVIRONMENT>` (`development`, `staging`, `production`). `Settings.validate()` refuses to start `staging` or `production` if `SECRET_KEY` is weak/default, `DEBUG=true`, or `ALLOWED_HOSTS` contains wildcards.

The same `.env` schema supports three deployment modes via `DEPLOY_TARGET`:

| `DEPLOY_TARGET` | Runtime | Typical Use Case |
|---|---|---|
| `compose` (default) | Docker Compose v2 | Single-VPS production and staging (`docker compose -f docker-compose.prod.yml`) |
| `swarm` | Native Docker Swarm | Multi-node rolling updates with overlay networks |
| `systemd` | Bare-metal `systemd` units | Direct host Python + Bun + Caddy without container overhead |

### Zero-Downtime `make deploy`

```bash
make deploy ENV=staging
make deploy ENV=production
```

Every deploy executes a deterministic pipeline:

1. **Pre-deploy snapshot**: Takes a compressed `pg_dump` checkpoint on the target host before touching running containers.
2. **Build / pull**: Builds or pulls pinned application images.
3. **Transactional migrations**: Runs `crapload migrate` before switching application traffic.
4. **Readiness gate**: Polls `/api/health` (verifying ASGI, PostgreSQL pool, Valkey ping, and Bun SSR responsiveness).
5. **Automatic rollback**: If migrations fail or `/api/health` fails to stabilize within the timeout, restores the previous image tag and rolls back the schema/snapshot automatically.

---

## 4. Encrypted S3 / R2 Backups

Crapload backs up PostgreSQL (`pg_dump --format=custom`) and `/data/mediafiles` without requiring AWS CLI or `boto3`, using a pure-Python S3 Signature V4 client compatible with **Cloudflare R2**, **Backblaze B2**, and **AWS S3**.

Archives are compressed and **encrypted client-side before upload** using `BACKUP_ENCRYPTION_KEY` (derived via `scrypt` + authenticated encryption).

### Backup Commands

```bash
make backup          # Create encrypted snapshot, upload to S3/R2, prune expired retention
make backup-verify   # Download latest manifest/archive, verify checksum + decryption into a scratch check
make restore         # Interactive or --snapshot=<id> restore of DB + /data/mediafiles
```

### Automated Schedule

`ops/provision.sh` installs a `systemd` timer (`crapload-backup.timer`) running nightly with configurable retention (`BACKUP_KEEP_DAILY=7`, `BACKUP_KEEP_WEEKLY=4`, `BACKUP_KEEP_MONTHLY=6`).

---

## 5. Protecting `/admin` in Production

The per-app `/admin` LiveView control plane is powerful (model CRUD, user impersonation, runtime flags, jobs, audit logs) and is locked down by four layers in production:

1. **Authentication & `is_superuser`**: Requires an active authenticated session with `user.is_superuser = True` plus explicit RBAC permission checks.
2. **IP / Tailnet Allowlist (`ADMIN_ALLOWED_IPS`)**: Middleware rejects `/admin/*` requests outside configured CIDRs (defaulting in production to Tailscale CGNAT `100.64.0.0/10` and `127.0.0.1/32`).
3. **CSRF + `Sec-Fetch-Site`**: All `/admin` mutations enforce signed CSRF tokens and strict same-origin `Sec-Fetch-Site` headers.
4. **Audit Trail**: Every `/admin` login, model edit, bulk action, flag toggle, and user impersonation writes an immutable `AuditEvent` record.
