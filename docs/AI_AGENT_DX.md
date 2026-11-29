---
title: AI Agent DX
slug: ai-agent-dx
description: How crapload combines dual AGENTS.md guides, llms.txt markdown negotiation, JSON CLI introspection, and git hooks for high-accuracy AI coding workflows.
order: 5
---

# AI Agent Developer Experience (DX)

Modern software is built side-by-side by humans and AI coding agents. Crapload treats agent legibility as an engineering constraint: explicit conventions, compact context files, machine-readable CLI introspection, and live Markdown documentation endpoints eliminate guesswork and hallucinated imports.

---

## 1. Dual `AGENTS.md` Architecture (`< 24,000` Bytes)

Crapload separates framework maintenance rules from application development rules into two dedicated files:

| File | Audience | Purpose |
|---|---|---|
| `AGENTS.md` (repo root) | Framework contributors | Enforces the 3-dep budget, acyclic package boundaries, clean-room MIT rules, and `make check`. |
| `AGENTS.md.tmpl` -> `<app>/AGENTS.md` | App developers & agents | Gives immediate orientation on `routes.py`, `BaseModel`, `ResourceView`, `PageView`, `@crapload/client`, and `Makefile` workflows. |

Both files are strictly bounded under **24,000 bytes** (`test "$(wc -c < AGENTS.md)" -lt 24000` in `make check` and `.githooks/pre-commit`) so context windows never truncate project rules.

---

## 2. Docs SEO for AI Agents (`site/`)

The official in-repo `site/` application serves `docs/*.md` directly from their YAML frontmatter so human browsers and LLM tooling read the exact same source of truth:

- **`/docs/<slug>`**: Rendered HTML page with OpenGraph tags, canonical URLs, JSON-LD structured data, and syntax highlighting.
- **`/docs/<slug>.md`**: Raw Markdown representation of any documentation page.
- **`Accept: text/markdown` Content Negotiation**: Requesting `/docs/<slug>` with `Accept: text/markdown` returns the clean Markdown document directly with `Content-Type: text/markdown; charset=utf-8`.
- **`/llms.txt`**: Concise index of framework documentation, endpoints, and descriptions following the `llms.txt` convention.
- **`/llms-full.txt`**: Complete concatenated Markdown corpus of all documentation pages for single-fetch RAG or context ingestion.
- **`/sitemap.xml`**: Auto-generated from frontmatter slugs and ordering.

---

## 3. Machine-Readable CLI Introspection (`--json`)

Before guessing URL paths, column names, or environment failures, agents and scripts can query the live application graph directly as structured JSON:

```bash
# Every registered PageView, ResourceView, ActionView, LiveView, and permission policy
uv run crapload routes --json

# All ORM models, field types, foreign keys, search vectors, and database indexes
uv run crapload schema --json

# Config validation, Postgres/Valkey connectivity, disk, UFW/DOCKER-USER, and security checks
uv run crapload doctor --json

# Recent structured log records from data/logs/app.jsonl
uv run crapload logs --tail 100 --json
```

All `--json` commands emit deterministic JSON objects to `stdout` with non-zero exit codes on validation or health failures.

---

## 4. Development-Only Observability

When `ENVIRONMENT=development` (and strictly disabled in `staging`/`production`), Crapload exposes local inspection routes alongside `data/logs/app.jsonl`:

- **`/dev/logs`**: Live tail and search over structured JSONL application logs filtered by `request_id`.
- **`/dev/queries`**: Per-request SQL query inspector showing parameterized SQL, bind parameters, execution time, and N+1 detection hints.
- **`/dev/mailbox`**: Live HTML and raw text preview of every email dispatched during local development.
- **`/dev/showcase`**: Interactive gallery of all 30+ Tailwind v4 OKLCH UI kit components and mobile edge-to-edge primitives.
- **Floating DevTools Dock**: In-browser overlay displaying active user, workspace, route props, WebSocket status, and active feature flags.

---

## 5. Enforced Git & Code Hygiene

Every Crapload repository ships pre-configured `.githooks/` (`git config core.hooksPath .githooks`) and `make check`:

1. **`.githooks/commit-msg`**: Enforces Conventional Commits (`feat(...)`, `fix(...)`, `docs(...)`, `ops(...)`, `test(...)`, `chore(...)`, `refactor(...)`) so changelogs and history remain machine-parseable.
2. **`.githooks/pre-commit`**: Blocks accidental `.env` or private key commits, validates `AGENTS.md` size limits (`< 24,000` bytes), and runs `ruff` linting before a commit can land.
3. **`make check`**: Single verification gate running byte-limit checks, `ruff check`, `vue-tsc` (in apps), and `pytest`.
