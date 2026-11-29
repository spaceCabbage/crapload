---
name: crapload-framework-dev
description: Use this skill when modifying core crapload framework packages under packages/crapload/, packages/crapload-client/, ops/, site/, or starter/.
---

# Developing the Crapload Framework Itself

1. **Clean-Room MIT & Minimal Dependencies**:
   - Never copy code from `foolstack/` (AGPL-3.0) or modify `foolstack/`. Default cache/pubsub container is BSD-3-Clause **Valkey 8**.
   - Keep `pyproject.toml` strictly at 3 exact-pinned (`==`) runtime deps: `psycopg[binary]` (ONLY in `db/pool.py`), `uvicorn` (ONLY in `cli`/`http`), `wsproto` (ONLY in `ws/`). Everything else in `packages/crapload` uses Python 3.13+ stdlib only.
2. **Preserve Acyclic Core Layers**:
   - Order: `version` -> `utils` -> `config` -> `logging`/`signals`/`modules` -> `db`/`redis` -> `orm` -> `migrate`/`rbac` -> `http` -> `cbv` -> `testing`.
   - Enforced automatically by `check_framework_layer_boundaries()` inside `make check` and `crapload doctor --json`.
3. **Note on `site/` Stdlib Name**:
   - Python pre-loads stdlib `site`; run live site with `uv run uvicorn --app-dir site server.app:app` rather than importing top-level `site.server`.
4. **Mandatory Verification Gate**:
   - Keep `AGENTS.md`, `templates/AGENTS.md.tmpl`, and `starter/AGENTS.md` strictly under `24,000` bytes.
   - Run `make format && make check` before every commit (`git config core.hooksPath .githooks`, Conventional Commits).
