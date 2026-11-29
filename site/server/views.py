"""Views for the official Crapload showcase, docs hub, /llms.txt, installer, and demos."""

from __future__ import annotations

import asyncio
import datetime
import html
import time
from pathlib import Path
from typing import Any

from crapload.cbv import AllowAny, APIView
from crapload.http.exceptions import BadRequestError, NotFoundError
from crapload.http.request import Request
from crapload.http.response import HTMLResponse, JSONResponse, Response
from crapload.utils.crypto import sha256_hex
from crapload.version import VERSION

from .docs_loader import DocPage, get_doc_by_slug, load_docs
from .markdown_renderer import render_markdown
from .templates import render_docs_page_html, render_homepage_html

_FALLBACK_INSTALL_SH = """#!/usr/bin/env sh
set -eu

if ! command -v uv >/dev/null 2>&1; then
  echo "Installing uv..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
fi

echo "Installing crapload CLI directly from GitHub..."
uv tool install --upgrade git+https://github.com/spaceCabbage/crapload.git
echo "Done! Run: crapload new my-app"
"""


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _wants_markdown(request: Request) -> bool:
    accept = request.headers.get("accept", "").lower()
    if "text/markdown" not in accept:
        return False
    if "text/html" not in accept:
        return True
    return accept.index("text/markdown") < accept.index("text/html")


def _base_url(request: Request) -> str:
    host = request.headers.get("host") or "crapload.dev"
    scheme = "https" if request.scope.get("scheme") == "https" else "http"
    return f"{scheme}://{host}"


def _build_home_markdown(docs: list[DocPage]) -> str:
    doc_lines = "\n".join(
        f"- [{doc.title}](/docs/{doc.slug}.md): {doc.description}" for doc in docs
    )
    return f"""# Crapload v{VERSION} — The fullstack framework that ages well.

> Clean-room MIT async Python 3.13+ & Vue 3 fullstack framework built on just 6 Python runtime dependencies (`psycopg[binary]`, `psycopg-pool`, `uvicorn[standard]`, `wsproto`, `cryptography`, `httpx`) and zero JS framework bloat.

## Quickstart (Directly From GitHub)

```bash
# Instant (no global install)
uvx --from git+https://github.com/spaceCabbage/crapload.git crapload new my-app

# Or install CLI globally from GitHub
curl -fsSL https://raw.githubusercontent.com/spaceCabbage/crapload/main/ops/install.sh | sh
```

## Five Superpowers

1. **Typed ORM & CBVs**: `BaseModel`, `SoftDeleteModel`, `VersionedModel`, `SearchVectorField`, `VectorField` (`pgvector`), `ResourceView`, `ActionView`, OpenAPI 3.1, and `@backend` TS codegen.
2. **Stay-Sane Stripe Billing**: Eager `get_or_create_stripe_customer` -> single authoritative `sync_stripe_data_to_db` -> race-free `BillingSuccessSyncView` + `ALLOWED_STRIPE_EVENTS` webhook funnel.
3. **LiveView & Offline Sync**: RFC 6455 `wsproto` transport, `LiveView` asyncio actors, `PresenceTracker`, and IndexedDB `OfflineQueue` with `Idempotency-Key` replay.
4. **AI Streaming**: Pure-stdlib streaming for OpenAI, Anthropic, Gemini & Ollama + `stream_to_live_socket` + `WithinAIBudget`.
5. **Hardened Ops & `/admin`**: `DOCKER-USER` anti-bypass firewall, Tailnet-first previews, encrypted SigV4 S3/R2 backups, and LiveView `/admin` Control Plane.

## Documentation

{doc_lines}

## Machine-Readable Endpoints

- `/llms.txt` — LLM documentation index
- `/llms-full.txt` — Complete documentation corpus
- `/api/openapi.json` — OpenAPI 3.1 specification
- `/api/health` — Live service health check
"""


class CounterState:
    """Async-safe live counter backing the homepage interactive demo."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self.count = 0
        self.last_action = "init"
        self.updated_at = datetime.datetime.now(datetime.UTC).isoformat()

    async def snapshot(self) -> dict[str, Any]:
        t0 = time.perf_counter()
        async with self._lock:
            latency_ms = round((time.perf_counter() - t0) * 1000, 3)
            return {
                "count": self.count,
                "last_action": self.last_action,
                "latency_ms": latency_ms,
                "timestamp": self.updated_at,
            }

    async def mutate(self, action: str) -> dict[str, Any]:
        t0 = time.perf_counter()
        normalized = action.strip().lower()
        if normalized not in {"increment", "decrement", "reset"}:
            raise BadRequestError(
                "Unsupported action; expected 'increment', 'decrement', or 'reset'"
            )
        async with self._lock:
            if normalized == "increment":
                self.count += 1
            elif normalized == "decrement":
                self.count = max(0, self.count - 1)
            else:
                self.count = 0
            self.last_action = normalized
            self.updated_at = datetime.datetime.now(datetime.UTC).isoformat()
            latency_ms = round((time.perf_counter() - t0) * 1000, 3)
            return {
                "count": self.count,
                "last_action": self.last_action,
                "latency_ms": latency_ms,
                "timestamp": self.updated_at,
            }


class HomeView(APIView):
    """Serve the flagship homepage with Accept: text/markdown content negotiation."""

    permission_classes = (AllowAny,)
    counter: CounterState | None = None

    async def get(self, request: Request, **kwargs: Any) -> Response:
        docs = load_docs()
        if _wants_markdown(request):
            return Response(
                _build_home_markdown(docs),
                media_type="text/markdown; charset=utf-8",
                headers={"Vary": "Accept"},
            )
        nonce = str(request.state.get("csp_nonce", ""))
        version = request.app.settings.version if request.app is not None else VERSION
        state = self.counter or CounterState()
        snapshot = await state.snapshot()
        html_doc = render_homepage_html(
            nonce=nonce,
            docs=docs,
            counter_snapshot=snapshot,
            version=version,
        )
        return HTMLResponse(html_doc, headers={"Vary": "Accept"})


class DocsView(APIView):
    """Serve rendered HTML documentation or raw Markdown on Accept: text/markdown."""

    permission_classes = (AllowAny,)

    async def get(self, request: Request, slug: str | None = None, **kwargs: Any) -> Response:
        docs = load_docs()
        if not docs:
            raise NotFoundError("Documentation corpus is empty")

        raw_slug = slug or request.path_params.get("slug") or docs[0].slug
        if raw_slug.endswith(".md"):
            return await DocsRawMarkdownView().get(request, slug=raw_slug[:-3])

        doc = get_doc_by_slug(raw_slug)
        if doc is None:
            raise NotFoundError(f"Documentation page {raw_slug!r} not found")

        if _wants_markdown(request):
            return Response(
                doc.raw_markdown,
                media_type="text/markdown; charset=utf-8",
                headers={"Vary": "Accept"},
            )

        nonce = str(request.state.get("csp_nonce", ""))
        version = request.app.settings.version if request.app is not None else VERSION
        article_html = render_markdown(doc.body_markdown)
        page_html = render_docs_page_html(
            doc=doc,
            rendered_article_html=article_html,
            docs=docs,
            nonce=nonce,
            version=version,
        )
        return HTMLResponse(page_html, headers={"Vary": "Accept"})


class DocsRawMarkdownView(APIView):
    """Serve clean raw Markdown for any documentation slug at /docs/<slug>.md."""

    permission_classes = (AllowAny,)

    async def get(self, request: Request, slug: str | None = None, **kwargs: Any) -> Response:
        raw_slug = slug or request.path_params.get("slug") or ""
        doc = get_doc_by_slug(raw_slug)
        if doc is None:
            raise NotFoundError(f"Markdown document {raw_slug!r} not found")
        return Response(
            doc.raw_markdown,
            media_type="text/markdown; charset=utf-8",
            headers={"Vary": "Accept"},
        )


class LlmsTxtView(APIView):
    """Serve llmstxt.org index summarizing Crapload and linking to .md docs."""

    permission_classes = (AllowAny,)

    async def get(self, request: Request, **kwargs: Any) -> Response:
        docs = load_docs()
        doc_lines = "\n".join(
            f"- [{doc.title}](/docs/{doc.slug}.md): {doc.description}" for doc in docs
        )
        content = f"""# Crapload

> Minimal-dependency, clean-room MIT async Python 3.13+ and Vue 3 fullstack framework built on 6 Python runtime dependencies (`psycopg[binary]`, `psycopg-pool`, `uvicorn[standard]`, `wsproto`, `cryptography`, `httpx`), Valkey 8, PostgreSQL 17, and Caddy 2.

## Documentation

{doc_lines}

## Machine-Readable Endpoints

- [Full Docs Corpus](/llms-full.txt): Single-file Markdown concatenation of all framework documentation
- [OpenAPI 3.1 Schema](/api/openapi.json): Live machine-readable API specification
- [Install Script](/install.sh): POSIX shell installer

## CLI JSON Introspection

- `uv run crapload routes --json`
- `uv run crapload schema --json`
- `uv run crapload doctor --json`
- `uv run crapload logs --tail 100 --json`

## Architectural Invariants

- Python dependencies stay strictly at 6 exact-pinned packages (`psycopg[binary]`, `psycopg-pool`, `uvicorn[standard]`, `wsproto`, `cryptography`, `httpx`); everything else uses Python 3.13+ stdlib.
- Frontend stays strictly minimal (`vue`, `@phosphor-icons/vue`, `tailwindcss`, `vite`, `@crapload/client`); no Axios, Pinia, Vue Router, or TanStack Query.
- All host ports are `.env`-overridable (`BIND_IP`, `SERVER_PORT`, `CLIENT_PORT`, `SSR_PORT`, `POSTGRES_HOST_PORT`, `REDIS_HOST_PORT`, `CADDY_HTTP_PORT`, `CADDY_HTTPS_PORT`); never bind Postgres or Valkey to `0.0.0.0`.
"""
        return Response(content, media_type="text/plain; charset=utf-8")


class LlmsFullTxtView(APIView):
    """Serve the complete concatenated Markdown documentation corpus."""

    permission_classes = (AllowAny,)

    async def get(self, request: Request, **kwargs: Any) -> Response:
        docs = load_docs()
        sections = [
            f"# {doc.title} (/docs/{doc.slug}.md)\n\n{doc.body_markdown.strip()}" for doc in docs
        ]
        body = "\n\n---\n\n".join(sections) + "\n"
        return Response(body, media_type="text/plain; charset=utf-8")


class InstallScriptView(APIView):
    """Serve ops/install.sh with SHA-256 digest header."""

    permission_classes = (AllowAny,)

    async def get(self, request: Request, **kwargs: Any) -> Response:
        install_path = _repo_root() / "ops" / "install.sh"
        if install_path.is_file():
            script_text = install_path.read_text(encoding="utf-8")
        else:
            script_text = _FALLBACK_INSTALL_SH
        digest = sha256_hex(script_text.encode("utf-8"))
        return Response(
            script_text,
            media_type="text/x-shellscript; charset=utf-8",
            headers={
                "X-Content-SHA256": digest,
                "Cache-Control": "public, max-age=300",
            },
        )


class SitemapXmlView(APIView):
    """Serve dynamic XML sitemap listing /, /docs, every /docs/<slug>, and /llms.txt."""

    permission_classes = (AllowAny,)

    async def get(self, request: Request, **kwargs: Any) -> Response:
        base = _base_url(request)
        docs = load_docs()
        urls = [f"{base}/", f"{base}/docs", f"{base}/llms.txt", f"{base}/llms-full.txt"]
        for doc in docs:
            urls.append(f"{base}/docs/{doc.slug}")
            urls.append(f"{base}/docs/{doc.slug}.md")
        entries = "".join(f"  <url><loc>{html.escape(u)}</loc></url>\n" for u in urls)
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
            f"{entries}"
            "</urlset>\n"
        )
        return Response(xml, media_type="application/xml; charset=utf-8")


class RobotsTxtView(APIView):
    """Serve robots.txt pointing crawlers to /sitemap.xml and /llms.txt."""

    permission_classes = (AllowAny,)

    async def get(self, request: Request, **kwargs: Any) -> Response:
        base = _base_url(request)
        body = (
            "User-agent: *\n"
            "Allow: /\n"
            "Disallow: /admin/\n"
            f"Sitemap: {base}/sitemap.xml\n"
            f"LLMs-Txt: {base}/llms.txt\n"
        )
        return Response(body, media_type="text/plain; charset=utf-8")


_FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 28 28" fill="none">'
    '<rect x="2" y="2" width="24" height="24" rx="7" fill="#3b5bfd"/>'
    '<path d="M9 10.5L13.5 14L9 17.5M14.5 17.5H19" stroke="#ffffff" stroke-width="2" '
    'stroke-linecap="round" stroke-linejoin="round"/>'
    "</svg>"
)


class FaviconView(APIView):
    """Serve clean inline SVG favicon so browsers never trigger a 404 console error."""

    permission_classes = (AllowAny,)

    async def get(self, request: Request, **kwargs: Any) -> Response:
        return Response(
            _FAVICON_SVG,
            media_type="image/svg+xml",
            headers={"Cache-Control": "public, max-age=86400"},
        )


class DemoCounterView(APIView):
    """Interactive homepage counter endpoint returning count, action, latency, and timestamp."""

    permission_classes = (AllowAny,)
    counter: CounterState | None = None

    async def get(self, request: Request, **kwargs: Any) -> Response:
        state = self.counter or CounterState()
        return JSONResponse(await state.snapshot())

    async def post(self, request: Request, **kwargs: Any) -> Response:
        state = self.counter or CounterState()
        raw = await request.body()
        action = "increment"
        if raw.strip():
            payload = await request.json()
            if isinstance(payload, dict) and payload.get("action"):
                action = str(payload["action"])
        return JSONResponse(await state.mutate(action))


class ShowcaseView(APIView):
    """Debug-only /dev/showcase gallery displaying Crapload OKLCH tokens and UI primitives."""

    permission_classes = (AllowAny,)

    async def get(self, request: Request, **kwargs: Any) -> Response:
        is_debug = bool(request.app.settings.debug) if request.app is not None else False
        if not is_debug:
            raise NotFoundError("Not found")
        doc = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover" />
  <title>Crapload UI Showcase</title>
  <style>
    body{font-family:system-ui,sans-serif;max-width:64rem;margin:2rem auto;padding:0 1.25rem;background:oklch(99% .002 250);color:oklch(17% .014 255)}
    .grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(14rem,1fr));gap:1rem;margin-top:1.5rem}
    .swatch{border:1px solid oklch(89% .01 252);border-radius:.75rem;padding:1rem;background:#fff}
    .chip{height:2.5rem;border-radius:.5rem;margin-bottom:.65rem}
  </style>
</head>
<body>
  <h1>@crapload/client UI Kit Showcase (Dev Only)</h1>
  <p>32+ Tailwind v4 OKLCH components &amp; mobile edge-to-edge primitives (<code>AppShell</code>, <code>TopAppBar</code>, <code>BottomTabBar</code>, <code>BottomSheet</code>, <code>CommandPalette</code>, <code>Toast</code>).</p>
  <div class="grid">
    <div class="swatch"><div class="chip" style="background:oklch(51.5% 0.222 262)"></div><strong>Primary</strong><br><code>oklch(51.5% 0.222 262)</code></div>
    <div class="swatch"><div class="chip" style="background:oklch(51.5% 0.238 296)"></div><strong>Accent</strong><br><code>oklch(51.5% 0.238 296)</code></div>
    <div class="swatch"><div class="chip" style="background:oklch(53.5% 0.162 158)"></div><strong>Success</strong><br><code>oklch(53.5% 0.162 158)</code></div>
    <div class="swatch"><div class="chip" style="background:oklch(52.5% 0.218 18)"></div><strong>Error</strong><br><code>oklch(52.5% 0.218 18)</code></div>
  </div>
</body>
</html>"""
        return HTMLResponse(doc)
