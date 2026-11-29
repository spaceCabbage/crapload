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

---

## 6. Docker Swarm: Single-Node to Multi-Node Scale-Out

Crapload runs **single-node Docker Swarm everywhere** out of the box (`docker-stack.yml`), so scaling from 1 laptop/VPS to a multi-node cluster never requires rewriting orchestration:

1. **Single-Node Boot (`make up` / `make dev`)**:
   - `make up` runs `crapload swarm init` (advertising on `127.0.0.1` locally or Tailscale IP with `make up-ts`), auto-labels the manager node (`crapload.data=true`, `crapload.edge=true`, `crapload.registry=true`), builds images into an in-Swarm private `registry:2` service, and runs `docker stack deploy -c docker-stack.yml`.
   - `make dev` layers `docker-stack.dev.yml` onto the same Swarm stack for Uvicorn `--reload` + Vite HMR with local bind mounts on the manager node.
2. **Tailscale-Only Swarm Ports & Private Registry (`ops/provision.sh`)**:
   - Run `ops/provision.sh --swarm-manager --registry <ts-ip>:5000` on node #1 and `--swarm-worker --registry <ts-ip>:5000` on worker nodes.
   - Opens Swarm ports (`2377/tcp`, `7946/tcp+udp`, `4789/udp`, and registry `5000/tcp` on manager) **strictly on `tailscale0`** — never public WAN — sets `live-restore: false` (required by Swarm mode), and configures Docker's `insecure-registries` over WireGuard encryption alongside `htpasswd` registry auth.
3. **Adding Node #2 & Scaling Out (`ops/swarm.sh` / `crapload swarm`)**:
   - On manager: run `crapload swarm join-command --role worker` to get the exact 3-step copy-paste command block (`ops/provision.sh --swarm-worker`, `docker swarm join`, `docker login`).
   - Run `crapload swarm scale server=3 worker=2 ssr=2` to roll stateless services out across nodes.
   - `postgres`, `valkey`, `cron`, `caddy` (with baked `/srv/static` assets from `Dockerfile.caddy`), and `registry` remain safely pinned via placement labels (`crapload.data`, `crapload.edge`, `crapload.registry`).
   - Multi-replica readiness: `CronScheduler.run_due(..., redis=...)` uses Valkey `SET NX EX` minute-bucket locks, `PresenceTracker` syncs across replicas via Valkey hashes, and `crapload doctor --json` checks connection pool budgets (`SERVER_REPLICAS * UVICORN_WORKERS * DATABASE_POOL_MAX`) and warns if `SERVER_REPLICAS > 1` without `MEDIA_BACKEND=s3` + `S3_BUCKET`.
4. **Optional `*_FILE` Docker Secrets (`crapload swarm sync-secrets`)**:
   - Keep `.env` / `.env.<ENVIRONMENT>` ergonomic on day 1, or run `crapload swarm sync-secrets` to push versioned Swarm secrets. `Settings.from_env()` automatically resolves `<KEY>_FILE` (`/run/secrets/...`) whenever `<KEY>` is unset/empty.
5. **Read-Only Swarm Control Plane (`/admin/swarm`)**:
   - The `swarm-agent` sidecar (`crapload swarm-agent`, pure stdlib, pinned to `node.role == manager`) proxies only read-only `GET /health`, `/cluster`, `/nodes`, `/services`, `/tasks`, `/info` paths behind constant-time Bearer auth and strips `JoinTokens`—so the `server` web container **never mounts `/var/run/docker.sock`**. All mutations remain explicit in `crapload swarm`.
