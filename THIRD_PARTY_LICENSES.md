# Third-Party Licenses & Clean-Room Policy

`crapload` is licensed under the **MIT License** ([LICENSE](LICENSE)). All framework code in `packages/crapload`, `packages/crapload-client`, `ops/`, `starter/`, and `site/` is authored cleanly from scratch.

## Python Runtime Dependencies (6 Exact-Pinned Packages)

| Package | Pinned Version | License | Usage Boundary |
|---|---|---|---|
| `psycopg[binary]` | `3.3.9` | LGPL-3.0-only | Dynamically imported solely inside `crapload.db.pool` |
| `psycopg-pool` | `3.3.3` | LGPL-3.0-only | Dynamically imported solely inside `crapload.db.pool` |
| `uvicorn[standard]` | `0.55.0` | BSD-3-Clause | Imported solely when launching the ASGI server |
| `wsproto` | `1.3.2` | MIT | Imported solely inside `crapload.ws` |
| `cryptography` | `50.0.2` | Apache-2.0 OR BSD-3-Clause | Imported solely inside `crapload.utils.crypto`, `crapload.auth.passkeys`, and `crapload.pwa.push` |
| `httpx` | `0.29.0` | BSD-3-Clause | HTTP/integration/battery layers only (forbidden in `utils`, `config`, `db`, `redis`, `orm`, `migrate`) |

Transitive runtime dependencies installed by the 6 packages above:
- `anyio==4.16.0` — MIT
- `certifi==2026.11.20` — MPL-2.0
- `cffi==2.1.1` — MIT-0
- `click==8.5.1` — BSD-3-Clause
- `h11==0.16.0` — MIT
- `httpcore==1.0.9` — BSD-3-Clause
- `httptools==0.9.0` — MIT
- `idna==3.20` — BSD-3-Clause
- `psycopg==3.3.9` — LGPL-3.0-only
- `pycparser==3.12` — BSD-3-Clause
- `python-dotenv==1.2.4` — BSD-3-Clause
- `PyYAML==6.0.4` — MIT
- `typing_extensions==4.16.0` — PSF-2.0
- `uvloop==0.23.0` — MIT
- `watchfiles==1.3.0` — MIT
- `websockets==17.4` — BSD-3-Clause

## Python Development-Only Dependencies (Not Shipped in App Runtime)

- `pytest==9.2.0` — MIT
- `pytest-asyncio==1.5.0` — Apache-2.0
- `ruff==0.17.6` — MIT

## Frontend Dependencies

- `vue==3.5.46` — MIT
- `@phosphor-icons/vue==2.2.1` — MIT
- `tailwindcss==4.3.5` / `@tailwindcss/vite==4.3.5` — MIT
- `vite==8.4.0` / `@vitejs/plugin-vue==6.0.11` — MIT
- `typescript==6.0.3` — Apache-2.0
- `vue-tsc==3.3.14` — MIT
- `prettier==3.10.1` — MIT (dev-only code formatting)

## Container & Infrastructure Stack

| Component | Default Image | License | Notes |
|---|---|---|---|
| Database | `postgres:17-alpine` / `pgvector/pgvector:pg17` | PostgreSQL License | Full ACID storage, JSONB, FTS `tsvector`, `pgvector` HNSW, `LISTEN/NOTIFY`, `SKIP LOCKED` |
| Cache / PubSub | `valkey/valkey:8.0-alpine` | BSD-3-Clause | Drop-in Redis RESP2/RESP3 compatible server (avoids Redis 7.4+ RSALv2/SSPLv1); `crapload.redis` speaks standard RESP2/RESP3 and works with both Valkey and Redis |
| Reverse Proxy | `caddy:2-alpine` | Apache-2.0 | Automatic TLS, HTTP/2/3, security headers, single-domain routing |
| SSR Runtime | `oven/bun` | MIT | High-speed Vue 3 SSR (`vue/server-renderer`) and frontend tooling |
