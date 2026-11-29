# Third-Party Licenses & Clean-Room Policy

`crapload` is licensed under the **MIT License** ([LICENSE](LICENSE)). All framework code in `packages/crapload`, `packages/crapload-client`, `ops/`, `starter/`, and `site/` is written cleanly from scratch. Nothing is copied from `foolstack/` (AGPL-3.0).

## Python Runtime Dependencies (3 Exact-Pinned Packages)

| Package | Pinned Version | License | Usage Boundary |
|---|---|---|---|
| `psycopg[binary]` | `3.3.9` | LGPL-3.0 | Dynamically imported solely inside `crapload.db.pool` |
| `uvicorn` | `0.55.0` | BSD-3-Clause | Imported solely when launching the ASGI server |
| `wsproto` | `1.3.2` | MIT | Imported solely inside the WebSocket transport |

Transitive runtime dependencies installed by `uvicorn`:
- `h11==0.16.0` — MIT
- `click==8.5.1` — BSD-3-Clause

## Python Development-Only Dependencies (Not Shipped in App Runtime)

- `pytest==9.2.0` — MIT
- `pytest-asyncio==1.5.0` — Apache-2.0
- `ruff==0.17.6` — MIT

## Frontend Dependencies (Phase 2+)

- `vue` — MIT
- `@phosphor-icons/vue` — MIT
- `tailwindcss` / `@tailwindcss/vite` — MIT
- `vite` / `@vitejs/plugin-vue` — MIT
- `typescript` — Apache-2.0
- `vue-tsc` — MIT
- `prettier` — MIT (dev-only code formatting)

## Container & Infrastructure Stack

| Component | Default Image | License | Notes |
|---|---|---|---|
| Database | `postgres:17-alpine` | PostgreSQL License | Full ACID storage, JSONB, FTS `tsvector`, `LISTEN/NOTIFY`, `SKIP LOCKED` |
| Cache / PubSub | `valkey/valkey:8.0-alpine` | BSD-3-Clause | Drop-in Redis RESP2/RESP3 compatible server (avoids Redis 7.4+ RSALv2/SSPLv1); `crapload.redis` speaks standard RESP2/RESP3 and works with both Valkey and Redis |
| Reverse Proxy | `caddy:2-alpine` | Apache-2.0 | Automatic TLS, HTTP/2/3, security headers, single-domain routing |
