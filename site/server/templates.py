"""Clean, CSP-safe HTML5/CSS/JS templates for the official Crapload site."""

from __future__ import annotations

import html
import json
from typing import Any

from .docs_loader import DocPage

_JSON_SCRIPT_TRANS = str.maketrans({"<": "\\u003c", ">": "\\u003e", "&": "\\u0026"})

_SITE_CSS = """
:root {
  --bg: oklch(99.2% 0.002 250);
  --bg-elev: oklch(100% 0 0);
  --bg-muted: oklch(95.8% 0.006 250);
  --bg-code: oklch(16.5% 0.014 256);
  --ink: oklch(16.5% 0.014 255);
  --ink-muted: oklch(46% 0.018 255);
  --ink-code: oklch(94% 0.008 252);
  --border: oklch(89.5% 0.009 252);
  --primary: oklch(51.5% 0.222 262);
  --primary-soft: oklch(95.5% 0.025 262);
  --primary-ink: oklch(99% 0.004 262);
  --accent: oklch(51.5% 0.238 296);
  --success: oklch(53.5% 0.162 158);
  --warning: oklch(62.5% 0.165 60);
  --danger: oklch(52.5% 0.218 18);
  --radius: 0.875rem;
  --font-sans: 'Inter', ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
  --font-mono: 'JetBrains Mono', 'Fira Code', ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
}

.dark {
  --bg: oklch(13.5% 0.012 256);
  --bg-elev: oklch(17.5% 0.013 256);
  --bg-muted: oklch(21.5% 0.014 256);
  --bg-code: oklch(11% 0.012 256);
  --ink: oklch(95.5% 0.006 252);
  --ink-muted: oklch(69% 0.015 254);
  --ink-code: oklch(94% 0.008 252);
  --border: oklch(27.5% 0.015 256);
  --primary: oklch(65% 0.195 262);
  --primary-soft: oklch(24% 0.06 262);
  --primary-ink: oklch(99% 0.004 262);
  --accent: oklch(68% 0.2 296);
}

*, *::before, *::after { box-sizing: border-box; }
html { scroll-behavior: smooth; }
body {
  margin: 0;
  background: var(--bg);
  color: var(--ink);
  font-family: var(--font-sans);
  line-height: 1.6;
  -webkit-font-smoothing: antialiased;
}

a { color: inherit; text-decoration: none; }
code, pre { font-family: var(--font-mono); }
button { font: inherit; color: inherit; cursor: pointer; }

.container { max-width: 78rem; margin: 0 auto; padding: 0 1.25rem; }

/* Navbar */
.nav {
  position: sticky; top: 0; z-index: 40;
  border-bottom: 1px solid var(--border);
  background: color-mix(in oklab, var(--bg) 82%, transparent);
  backdrop-filter: blur(14px);
}
.nav-inner {
  display: flex; align-items: center; justify-content: space-between;
  gap: 1rem; height: 4rem;
}
.brand { display: inline-flex; align-items: center; gap: 0.65rem; font-weight: 700; letter-spacing: -0.02em; }
.brand-badge {
  font-family: var(--font-mono); font-size: 0.72rem; font-weight: 600;
  padding: 0.15rem 0.5rem; border-radius: 999px;
  border: 1px solid var(--border); background: var(--bg-muted); color: var(--ink-muted);
}
.nav-links { display: flex; align-items: center; gap: 1.35rem; font-size: 0.9rem; color: var(--ink-muted); }
.nav-links a:hover { color: var(--ink); }
.nav-actions { display: flex; align-items: center; gap: 0.5rem; }

.btn {
  display: inline-flex; align-items: center; justify-content: center; gap: 0.45rem;
  border-radius: 0.625rem; padding: 0.45rem 0.8rem; font-size: 0.85rem; font-weight: 600;
  border: 1px solid var(--border); background: var(--bg-elev); color: var(--ink);
  transition: border-color 150ms, background 150ms, transform 120ms;
}
.btn:hover { border-color: color-mix(in oklab, var(--primary) 50%, var(--border)); background: var(--bg-muted); }
.btn-primary {
  background: var(--primary); color: var(--primary-ink); border-color: transparent;
}
.btn-primary:hover { opacity: 0.92; background: var(--primary); }
.btn-sm { padding: 0.35rem 0.65rem; font-size: 0.8rem; }
.kbd {
  font-family: var(--font-mono); font-size: 0.72rem; padding: 0.1rem 0.38rem;
  border-radius: 0.35rem; border: 1px solid var(--border); background: var(--bg-muted); color: var(--ink-muted);
}
.mobile-only { display: none; }

/* Hero */
.hero {
  position: relative; overflow: hidden;
  padding: 4.5rem 0 3.5rem;
  border-bottom: 1px solid var(--border);
  background:
    radial-gradient(60rem 28rem at 20% -10%, color-mix(in oklab, var(--primary) 14%, transparent), transparent),
    radial-gradient(50rem 24rem at 85% 0%, color-mix(in oklab, var(--accent) 12%, transparent), transparent);
}
.eyebrow {
  display: inline-flex; align-items: center; gap: 0.5rem;
  padding: 0.3rem 0.85rem; border-radius: 999px;
  border: 1px solid color-mix(in oklab, var(--primary) 30%, var(--border));
  background: var(--primary-soft); color: var(--primary);
  font-size: 0.78rem; font-weight: 600; letter-spacing: 0.01em;
}
.hero h1 {
  margin: 1.15rem 0 1rem;
  font-size: clamp(2.4rem, 5.2vw, 4.25rem);
  line-height: 1.04; letter-spacing: -0.04em; font-weight: 800;
  max-width: 16ch;
}
.hero-sub {
  max-width: 44rem; font-size: 1.125rem; color: var(--ink-muted); margin: 0 0 2rem;
}
.hero-grid { display: grid; grid-template-columns: minmax(0, 1.2fr) minmax(0, 0.8fr); gap: 2.25rem; align-items: center; }
.hero-grid > *, .sp-grid > *, .play-grid > *, .bento > *, .metrics-strip > * { min-width: 0; }

/* Installer Box */
.installer {
  border: 1px solid var(--border); border-radius: var(--radius);
  background: var(--bg-elev); box-shadow: 0 16px 40px -24px rgba(0, 0, 0, 0.25);
  overflow: hidden; min-width: 0; max-width: 100%;
}
.installer-tabs {
  display: flex; align-items: center; justify-content: space-between;
  border-bottom: 1px solid var(--border); background: var(--bg-muted); padding: 0.4rem 0.75rem;
}
.tab-group { display: flex; gap: 0.25rem; }
.tab-btn {
  border: none; background: transparent; padding: 0.35rem 0.75rem; border-radius: 0.5rem;
  font-size: 0.8rem; font-weight: 600; color: var(--ink-muted);
}
.tab-btn.active { background: var(--bg-elev); color: var(--ink); box-shadow: 0 1px 2px rgba(0,0,0,0.06); }
.installer-body {
  display: flex; align-items: center; justify-content: space-between; gap: 0.75rem;
  padding: 1rem 1.1rem; background: var(--bg-code); color: var(--ink-code);
  font-family: var(--font-mono); font-size: 0.88rem; overflow-x: auto;
}
.installer-cmd { white-space: nowrap; }

.metrics-strip {
  display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 0.9rem; margin-top: 2.25rem;
}
.metric-pill {
  padding: 0.9rem 1rem; border-radius: var(--radius);
  border: 1px solid var(--border); background: var(--bg-elev);
}
.metric-val { font-weight: 800; font-size: 1.1rem; letter-spacing: -0.02em; }
.metric-lbl { font-size: 0.8rem; color: var(--ink-muted); }

/* Sections */
.section { padding: 4rem 0; border-bottom: 1px solid var(--border); }
.section-head { max-width: 44rem; margin-bottom: 2rem; }
.section-kicker {
  font-family: var(--font-mono); font-size: 0.75rem; font-weight: 700;
  text-transform: uppercase; letter-spacing: 0.08em; color: var(--primary);
}
.section-head h2 {
  margin: 0.4rem 0 0.65rem; font-size: clamp(1.65rem, 3vw, 2.35rem);
  letter-spacing: -0.03em; line-height: 1.15;
}
.section-head p { margin: 0; color: var(--ink-muted); }

/* Superpowers switcher */
.sp-shell {
  border: 1px solid var(--border); border-radius: var(--radius);
  background: var(--bg-elev); overflow: hidden; min-width: 0; max-width: 100%;
}
.sp-tabs {
  display: flex; flex-wrap: wrap; gap: 0.35rem; padding: 0.75rem;
  border-bottom: 1px solid var(--border); background: var(--bg-muted);
}
.sp-grid { display: grid; grid-template-columns: minmax(0, 0.9fr) minmax(0, 1.1fr); }
.sp-info { padding: 1.75rem; border-inline-end: 1px solid var(--border); }
.sp-info h3 { margin: 0 0 0.65rem; font-size: 1.25rem; letter-spacing: -0.02em; }
.sp-info p { margin: 0 0 1rem; color: var(--ink-muted); font-size: 0.95rem; }
.sp-bullets { margin: 0; padding-inline-start: 1.2rem; font-size: 0.9rem; color: var(--ink-muted); }
.sp-bullets li { margin-bottom: 0.4rem; }
.sp-code {
  margin: 0; padding: 1.5rem; background: var(--bg-code); color: var(--ink-code);
  font-size: 0.84rem; line-height: 1.55; overflow-x: auto;
}

/* Playground */
.play-grid { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 1.5rem; }
.card {
  border: 1px solid var(--border); border-radius: var(--radius);
  background: var(--bg-elev); padding: 1.5rem; min-width: 0; max-width: 100%;
}
.card h3 { margin: 0 0 0.5rem; font-size: 1.08rem; letter-spacing: -0.015em; }
.card-muted { color: var(--ink-muted); font-size: 0.9rem; margin: 0 0 1rem; }
.counter-row { display: flex; align-items: center; gap: 1rem; flex-wrap: wrap; margin: 1rem 0; }
.counter-num {
  font-family: var(--font-mono); font-size: 2.3rem; font-weight: 800;
  letter-spacing: -0.04em; min-width: 4rem;
}
.json-box {
  margin: 0.75rem 0 0; padding: 0.9rem 1rem; border-radius: 0.625rem;
  background: var(--bg-code); color: var(--ink-code); font-size: 0.8rem; overflow-x: auto;
}

/* Bento */
.bento { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 1rem; }
.bento-card {
  border: 1px solid var(--border); border-radius: var(--radius);
  background: var(--bg-elev); padding: 1.25rem;
  display: flex; flex-direction: column; gap: 0.45rem;
}
.bento-mod {
  font-family: var(--font-mono); font-size: 0.75rem; color: var(--primary); font-weight: 600;
}
.bento-card h3 { margin: 0; font-size: 1rem; }
.bento-card p { margin: 0; font-size: 0.875rem; color: var(--ink-muted); }

/* Comparison Table */
.table-wrap { overflow-x: auto; border: 1px solid var(--border); border-radius: var(--radius); background: var(--bg-elev); }
table { width: 100%; border-collapse: collapse; font-size: 0.9rem; }
th, td { padding: 0.85rem 1rem; text-align: start; border-bottom: 1px solid var(--border); }
th { background: var(--bg-muted); font-weight: 700; font-size: 0.82rem; text-transform: uppercase; letter-spacing: 0.04em; color: var(--ink-muted); }
tr:last-child td { border-bottom: 0; }

/* Docs 3-column layout */
.docs-layout {
  display: grid; grid-template-columns: 16rem minmax(0, 1fr) 15rem; gap: 2rem;
  padding: 2rem 1.25rem 4rem; max-width: 82rem; margin: 0 auto;
}
.docs-sidebar, .docs-toc { position: sticky; top: 5.25rem; align-self: start; }
.docs-search {
  width: 100%; padding: 0.5rem 0.75rem; border-radius: 0.625rem;
  border: 1px solid var(--border); background: var(--bg-elev); color: var(--ink);
  font-size: 0.85rem; margin-bottom: 0.85rem;
}
.docs-nav-item {
  display: flex; align-items: center; justify-content: space-between;
  padding: 0.5rem 0.75rem; border-radius: 0.55rem; font-size: 0.88rem;
  color: var(--ink-muted); margin-bottom: 0.25rem;
}
.docs-nav-item:hover { background: var(--bg-muted); color: var(--ink); }
.docs-nav-item.active { background: var(--primary-soft); color: var(--primary); font-weight: 600; }
.docs-cat { font-family: var(--font-mono); font-size: 0.68rem; opacity: 0.8; }

.docs-article { min-width: 0; }
.docs-article h1 { font-size: 2.2rem; letter-spacing: -0.03em; margin: 0.35rem 0 0.75rem; line-height: 1.15; }
.docs-article h2 { font-size: 1.45rem; letter-spacing: -0.02em; margin: 2.25rem 0 0.75rem; padding-top: 0.5rem; border-top: 1px solid var(--border); }
.docs-article h3 { font-size: 1.15rem; margin: 1.5rem 0 0.5rem; }
.docs-article p, .docs-article li { color: color-mix(in oklab, var(--ink) 88%, var(--ink-muted)); }
.docs-article a { color: var(--primary); text-decoration: underline; text-underline-offset: 3px; }
.docs-article code {
  background: var(--bg-muted); padding: 0.14rem 0.38rem; border-radius: 0.35rem; font-size: 0.85em;
}
.doc-anchor { text-decoration: none !important; color: var(--ink-muted) !important; opacity: 0.55; margin-inline-end: 0.2rem; }
.doc-code-wrap { margin: 1.15rem 0; border-radius: 0.75rem; overflow: hidden; border: 1px solid var(--border); }
.doc-code-head {
  display: flex; align-items: center; justify-content: space-between;
  padding: 0.4rem 0.85rem; background: var(--bg-muted); border-bottom: 1px solid var(--border);
  font-size: 0.75rem; font-family: var(--font-mono); color: var(--ink-muted);
}
.doc-copy-btn {
  border: 1px solid var(--border); background: var(--bg-elev); border-radius: 0.4rem;
  padding: 0.18rem 0.55rem; font-size: 0.72rem; font-weight: 600;
}
.doc-pre { margin: 0; padding: 1rem 1.1rem; background: var(--bg-code); color: var(--ink-code); overflow-x: auto; font-size: 0.84rem; }
.doc-pre code { background: transparent; padding: 0; color: inherit; }
.doc-table-wrap { overflow-x: auto; border: 1px solid var(--border); border-radius: 0.75rem; margin: 1rem 0; }
.doc-callout {
  padding: 0.9rem 1rem; border-radius: 0.75rem; margin: 1rem 0;
  border: 1px solid var(--border); border-inline-start: 4px solid var(--primary); background: var(--bg-elev);
}
.doc-callout-title { font-family: var(--font-mono); font-size: 0.75rem; font-weight: 700; margin-bottom: 0.25rem; color: var(--primary); }
.docs-pager {
  display: flex; justify-content: space-between; gap: 1rem; margin-top: 3rem; padding-top: 1.5rem; border-top: 1px solid var(--border);
}
.toc-title { font-size: 0.75rem; font-weight: 700; text-transform: uppercase; letter-spacing: 0.08em; color: var(--ink-muted); margin-bottom: 0.65rem; }
.toc-link { display: block; font-size: 0.82rem; color: var(--ink-muted); padding: 0.22rem 0; }
.toc-link:hover { color: var(--ink); }
.toc-l3 { padding-inline-start: 0.85rem; font-size: 0.78rem; }

/* Command Palette & Mobile Sheet */
.backdrop {
  position: fixed; inset: 0; z-index: 60; background: rgba(10, 12, 20, 0.55);
  backdrop-filter: blur(4px); display: none; align-items: flex-start; justify-content: center; padding: 5rem 1rem 1rem;
}
.backdrop.open { display: flex; }
.palette {
  width: 100%; max-width: 36rem; border-radius: var(--radius);
  border: 1px solid var(--border); background: var(--bg-elev); overflow: hidden;
  box-shadow: 0 24px 60px rgba(0,0,0,0.35);
}
.palette-input {
  width: 100%; padding: 0.95rem 1.1rem; border: 0; border-bottom: 1px solid var(--border);
  background: transparent; color: var(--ink); font-size: 0.95rem; outline: none;
}
.palette-list { max-height: 20rem; overflow-y: auto; padding: 0.5rem; }
.palette-item {
  display: flex; align-items: center; justify-content: space-between;
  padding: 0.65rem 0.75rem; border-radius: 0.55rem; font-size: 0.9rem;
}
.palette-item:hover { background: var(--bg-muted); }

.sheet-backdrop {
  position: fixed; inset: 0; z-index: 55; background: rgba(10,12,20,0.5);
  display: none; align-items: flex-end;
}
.sheet-backdrop.open { display: flex; }
.sheet {
  width: 100%; border-radius: 1.25rem 1.25rem 0 0; border-top: 1px solid var(--border);
  background: var(--bg-elev); padding: 1.25rem 1.25rem 2rem; display: flex; flex-direction: column; gap: 0.65rem;
}

.footer { padding: 2.5rem 0 3.5rem; font-size: 0.86rem; color: var(--ink-muted); }
.footer-inner { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 1.5rem; align-items: center; }
.footer-links { display: flex; flex-wrap: wrap; gap: 1.25rem; }
.footer-links a:hover { color: var(--ink); }

@media (max-width: 960px) {
  .hero-grid, .sp-grid, .play-grid { grid-template-columns: minmax(0, 1fr); }
  .sp-info { border-inline-end: 0; border-bottom: 1px solid var(--border); }
  .metrics-strip, .bento { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .docs-layout { grid-template-columns: minmax(0, 1fr); }
  .docs-sidebar, .docs-toc { position: static; }
}
@media (max-width: 720px) {
  .nav-links, .desktop-only { display: none; }
  .mobile-only { display: inline-flex; }
  .metrics-strip, .bento { grid-template-columns: minmax(0, 1fr); }
}
"""

_BRAND_SVG = (
    '<svg width="26" height="26" viewBox="0 0 28 28" fill="none" aria-hidden="true">'
    '<rect x="2" y="2" width="24" height="24" rx="7" fill="currentColor" fill-opacity="0.12" stroke="currentColor" stroke-width="1.8"/>'
    '<path d="M9 10.5L13.5 14L9 17.5M14.5 17.5H19" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>'
    "</svg>"
)

_INSTALLER_COMMANDS = {
    "uv": "uvx --from git+https://github.com/spaceCabbage/crapload.git crapload new my-app",
    "curl": "curl -fsSL https://raw.githubusercontent.com/spaceCabbage/crapload/main/ops/install.sh | sh",
    "docker": "git clone --depth 1 https://github.com/spaceCabbage/crapload.git && cd crapload/starter && make setup && make up",
}

_SUPERPOWERS = [
    {
        "id": "orm",
        "label": "ORM & CBVs",
        "title": "Typed Models, Migrations & Zero-Boilerplate ResourceViews",
        "summary": "Inherit from SoftDeleteModel or VersionedModel with pgvector + FTS built in, expose typed ResourceViews, and generate TypeScript @backend hooks automatically.",
        "bullets": [
            "Monotonic 26-char ULID primary keys + parameterized %s SQL",
            "Reversible UP_SQL / DOWN_SQL migrations + soft-delete Trash Bin",
            "Instant OpenAPI 3.1 (/api/openapi.json) and WS invalidation",
        ],
        "code": """from crapload.orm import Field, SearchVectorField, SoftDeleteModel, VectorField
from crapload.cbv import IsAuthenticated, ResourceView, Schema

class Article(SoftDeleteModel):
    title: str = Field(max_length=200, python_type=str)
    embedding: list[float] | None = VectorField(dimensions=1536, nullable=True)
    search_vector: str | None = SearchVectorField()

class ArticleOut(Schema):
    id: str
    title: str

class ArticleResource(ResourceView):
    model = Article
    output_schema = ArticleOut
    permission_classes = (IsAuthenticated,)
    invalidate_channels = ("articles",)""",
    },
    {
        "id": "stripe",
        "label": "Stay-Sane Stripe",
        "title": "Customer-First Stripe Sync (Benploni / Theo Pattern)",
        "summary": "Eliminate split-brain webhook race conditions. Eagerly bind a StripeCustomer before checkout, then funnel both /api/billing/success and allowlisted webhooks into one sync_stripe_data_to_db() function.",
        "bullets": [
            "get_or_create_stripe_customer() binds user/workspace IDs before checkout",
            "BillingSuccessSyncView syncs live Stripe state before redirecting user",
            "StripeWebhookView enforces HMAC signature, dedupe, & ALLOWED_STRIPE_EVENTS",
        ],
        "code": """from crapload.billing import (
    BillingCheckoutView,
    BillingSuccessSyncView,
    StripeWebhookView,
    HasEntitlement,
    sync_stripe_data_to_db,
)

# 1. Mount checkout, race-free success return, & allowlisted webhook receiver
path("/api/billing/checkout", BillingCheckoutView.as_view())
path("/api/billing/success", BillingSuccessSyncView.as_view())
path("/api/webhooks/stripe", StripeWebhookView.as_view())

# 2. Gate any CBV with declarative plan entitlements or quotas
class ProExportView(APIView):
    permission_classes = (IsAuthenticated, HasEntitlement("pro_export"))""",
    },
    {
        "id": "live",
        "label": "LiveView & Sync",
        "title": "Elixir-Style Asyncio Actors + Offline-First Vue 3 Client",
        "summary": "Multiplexed RFC 6455 WebSockets (wsproto) power server-driven LiveView actors, presence tracking, and @crapload/client queries with IndexedDB offline mutation replay.",
        "bullets": [
            "Postgres LISTEN/NOTIFY + Valkey PubSub invalidate useQuery() keys",
            "Zero-dep @crapload/client replaces Axios, Pinia, Vue Router & TanStack Query",
            "OfflineQueue replays mutations safely via Idempotency-Key",
        ],
        "code": """from crapload.live import LiveView, LiveSocket

class DeployStatusLive(LiveView):
    template = "<div>Active connections: {{ count }}</div>"

    async def mount(self, socket: LiveSocket, params: dict) -> None:
        socket.assign(count=1)

    async def handle_event(self, socket: LiveSocket, event: str, payload: dict) -> None:
        if event == "ping":
            socket.assign(count=socket.state["count"] + 1)""",
    },
    {
        "id": "ai",
        "label": "AI Streaming",
        "title": "Provider-Agnostic LLM Streaming & Cost Governance",
        "summary": "Stream tokens from OpenAI, Anthropic, Gemini, or local Ollama directly to WebSockets or LiveView sockets using pure Python stdlib—while recording every token in AIUsageRecord.",
        "bullets": [
            "Switch providers via AI_PROVIDER without rewriting application code",
            "stream_to_live_socket() pushes delta tokens over /ws in real time",
            "WithinAIBudget CBV permission enforces per-user/workspace spend caps",
        ],
        "code": """from crapload.ai import AIClient, WithinAIBudget, stream_to_live_socket

client = AIClient.from_settings(settings)

async def ask_assistant(socket, prompt: str, user_id: str) -> None:
    stream = client.stream_chat([{"role": "user", "content": prompt}])
    await stream_to_live_socket(stream, socket, target="assistant_reply")

class AIAskView(ActionView):
    permission_classes = (IsAuthenticated, WithinAIBudget(max_cost_cents=500))""",
    },
    {
        "id": "ops",
        "label": "Ops & Admin",
        "title": "Hardened Tailnet Ops, Encrypted Backups & /admin Control Plane",
        "summary": "Ship confidently on a single VPS or Swarm. ops/provision.sh closes Docker's UFW bypass via DOCKER-USER, while /admin gives you LiveView CRUD, Jobs, Flags, Errors, Billing, and /llms.txt.",
        "bullets": [
            "Zero 0.0.0.0 DB/Valkey ports; Caddy 2 + Tailnet-first previews (make up-ts)",
            "Encrypted pg_dump + media snapshots to S3/R2 via pure-Python SigV4",
            "AI-agent native: /llms.txt, Accept: text/markdown, & crapload doctor --json",
        ],
        "code": """# Provision Debian 13 / Ubuntu 24.04 with UFW + DOCKER-USER anti-bypass
sudo ./ops/provision.sh

# Preview privately over Tailscale or deploy with health gate + auto-rollback
make up-ts
make deploy ENV=production
make backup && make backup-verify""",
    },
]

_BENTO_ITEMS = [
    (
        "crapload.orm",
        "Async Postgres ORM & pgvector",
        "BaseModel, SoftDeleteModel, VersionedModel, SearchVectorField (GIN), and VectorField (.nearest() HNSW).",
    ),
    (
        "crapload.cbv",
        "DRF-Style Class-Based Views",
        "Dataclass Schema validation, ResourceView, ActionView, ScopedRateThrottle, CSV/JSONL export, and OpenAPI 3.1.",
    ),
    (
        "crapload.ws + wire",
        "RFC 6455 Bridge & @backend",
        "Multiplexed wsproto transport, ChannelHub, PresenceTracker, and automatic TypeScript @backend codegen.",
    ),
    (
        "crapload.inertia",
        "PageView & Bun Vue 3 SSR",
        "Server-routed Vue 3 pages with SEO HeadMeta, OpenGraph/JSON-LD, View Transitions, and Bun SSR worker.",
    ),
    (
        "crapload.live",
        "Elixir-Style LiveView Actors",
        "Stateful server asyncio actors pushing compact HTML diffs and JSON patches over WebSockets.",
    ),
    (
        "crapload.auth + workspaces",
        "Auth, Passkeys & Multi-Tenancy",
        "Valkey-cached sessions, PATs, WebAuthn Passkeys, PKCE OAuth2, and TenantMixin workspace isolation.",
    ),
    (
        "crapload.billing",
        "Stay-Sane Stripe Billing",
        "Eager customer binding, single sync_stripe_data_to_db, race-free return sync, credits, seats, and metered usage.",
    ),
    (
        "crapload.ai",
        "Multi-Provider AI Streaming",
        "Pure-stdlib streaming for OpenAI, Anthropic, Gemini & Ollama with AIUsageRecord ledger and WithinAIBudget.",
    ),
    (
        "crapload.jobs + email",
        "SKIP LOCKED Jobs & Email",
        "Postgres persistent job queue, dead-letter table, cron scheduler, /dev/mailbox UI, and Resend/SMTP.",
    ),
    (
        "crapload.media + flags",
        "SigV4 S3 & Feature Flags",
        "Magic-byte MIME checks, local or S3/R2 storage, and Valkey-cached runtime FeatureFlags.",
    ),
    (
        "crapload.errors + alerts",
        "Error Inbox & SSRF-Safe Alerts",
        "Fingerprinted server/browser exceptions with Slack, Discord, Telegram, and signed webhook notifications.",
    ),
    (
        "crapload.admin",
        "Per-App /admin Control Plane",
        "Model CRUD, Trash Bin, RBAC, Impersonation, Ops metrics, Jobs, Mail, Audit, Billing & AI consoles.",
    ),
]


def _escape_json_for_script(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).translate(
        _JSON_SCRIPT_TRANS
    )


def _render_shell(
    *,
    title: str,
    description: str,
    canonical_path: str,
    nonce: str,
    body_html: str,
    docs: list[DocPage],
    version: str,
    json_ld: dict[str, Any] | None = None,
) -> str:
    safe_title = html.escape(title, quote=True)
    safe_desc = html.escape(description, quote=True)
    safe_canon = html.escape(canonical_path, quote=True)
    safe_nonce = html.escape(nonce, quote=True)
    safe_ver = html.escape(version)

    search_index = [
        {
            "title": d.title,
            "slug": d.slug,
            "category": d.category,
            "description": d.description,
            "href": f"/docs/{d.slug}",
        }
        for d in docs
    ] + [
        {
            "title": "Admin Control Plane",
            "slug": "admin",
            "category": "App",
            "description": "LiveView /admin dashboard & ops console",
            "href": "/admin",
        },
        {
            "title": "OpenAPI Interactive Docs",
            "slug": "openapi",
            "category": "API",
            "description": "Generated OpenAPI 3.1 schema & explorer",
            "href": "/api/docs",
        },
        {
            "title": "llms.txt Index",
            "slug": "llms",
            "category": "AI DX",
            "description": "LLM-friendly documentation index",
            "href": "/llms.txt",
        },
    ]
    ld_tag = ""
    if json_ld is not None:
        ld_tag = f'<script type="application/ld+json" nonce="{safe_nonce}">{_escape_json_for_script(json_ld)}</script>'

    return f"""<!DOCTYPE html>
<html lang="en" dir="ltr">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover" />
  <title>{safe_title}</title>
  <link rel="icon" type="image/svg+xml" href="/favicon.ico" />
  <meta name="description" content="{safe_desc}" />
  <link rel="canonical" href="{safe_canon}" />
  <meta property="og:type" content="website" />
  <meta property="og:title" content="{safe_title}" />
  <meta property="og:description" content="{safe_desc}" />
  <meta property="og:url" content="{safe_canon}" />
  <meta name="twitter:card" content="summary_large_image" />
  <meta name="twitter:title" content="{safe_title}" />
  <meta name="twitter:description" content="{safe_desc}" />
  {ld_tag}
  <style>{_SITE_CSS}</style>
  <script nonce="{safe_nonce}">
    (function() {{
      try {{
        var saved = localStorage.getItem('crapload-theme') || 'system';
        var dark = saved === 'dark' || (saved === 'system' && window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches);
        if (dark) document.documentElement.classList.add('dark');
        var savedDir = localStorage.getItem('crapload-dir');
        if (savedDir === 'rtl' || savedDir === 'ltr') document.documentElement.setAttribute('dir', savedDir);
      }} catch (e) {{}}
    }})();
  </script>
</head>
<body>
  <header class="nav">
    <div class="container nav-inner">
      <div style="display:flex;align-items:center;gap:1.75rem;">
        <a href="/" class="brand" style="color:var(--primary);">
          {_BRAND_SVG}
          <span style="color:var(--ink);">crapload</span>
          <span class="brand-badge">v{safe_ver}</span>
          <span class="brand-badge">MIT</span>
        </a>
        <nav class="nav-links" aria-label="Primary">
          <a href="/#features">Features</a>
          <a href="/docs/architecture">Architecture</a>
          <a href="/docs">Docs</a>
          <a href="/admin">Admin</a>
          <a href="/llms.txt">llms.txt</a>
        </nav>
      </div>
      <div class="nav-actions">
        <button type="button" class="btn btn-sm" id="open-palette-btn" aria-label="Search documentation">
          <span>Search</span>
          <span class="kbd desktop-only">⌘K</span>
        </button>
        <button type="button" class="btn btn-sm desktop-only" id="toggle-dir-btn" aria-label="Toggle text direction">LTR</button>
        <button type="button" class="btn btn-sm desktop-only" id="cycle-theme-btn" aria-label="Switch color theme">Theme: System</button>
        <a href="/docs/getting-started" class="btn btn-primary btn-sm desktop-only">Get Started</a>
        <button type="button" class="btn btn-sm mobile-only" id="open-sheet-btn" aria-label="Open menu">Menu</button>
      </div>
    </div>
  </header>

  {body_html}

  <footer class="footer">
    <div class="container footer-inner">
      <div>
        <strong>crapload</strong> · Clean-room MIT Open Source Framework · Python 3.13+ · Vue 3 · Valkey 8
      </div>
      <div class="footer-links">
        <a href="/docs">Docs</a>
        <a href="/docs/architecture">Architecture</a>
        <a href="/llms.txt">/llms.txt</a>
        <a href="/llms-full.txt">/llms-full.txt</a>
        <a href="/install.sh">/install.sh</a>
        <a href="/api/openapi.json">OpenAPI</a>
        <a href="/api/docs">API Docs</a>
        <a href="/admin">/admin</a>
      </div>
    </div>
  </footer>

  <!-- Command Palette (⌘K) -->
  <div class="backdrop" id="palette-backdrop" role="dialog" aria-modal="true" aria-label="Command palette">
    <div class="palette">
      <input type="search" class="palette-input" id="palette-input" placeholder="Jump to docs, /admin, /api/docs, /llms.txt..." autocomplete="off" />
      <div class="palette-list" id="palette-list"></div>
    </div>
  </div>

  <!-- Mobile Sheet Nav -->
  <div class="sheet-backdrop" id="sheet-backdrop" role="dialog" aria-modal="true" aria-label="Mobile navigation">
    <div class="sheet">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:0.25rem;">
        <strong>Navigate Crapload</strong>
        <button type="button" class="btn btn-sm" id="close-sheet-btn">Close</button>
      </div>
      <a href="/#features" class="btn">Features</a>
      <a href="/docs/architecture" class="btn">Architecture</a>
      <a href="/docs" class="btn">Documentation Hub</a>
      <a href="/admin" class="btn">/admin Control Plane</a>
      <a href="/llms.txt" class="btn">/llms.txt</a>
      <a href="/docs/getting-started" class="btn btn-primary">Get Started</a>
    </div>
  </div>

  <script id="__crapload_search_index__" type="application/json" nonce="{safe_nonce}">{_escape_json_for_script(search_index)}</script>
  <script id="__crapload_installer__" type="application/json" nonce="{safe_nonce}">{_escape_json_for_script(_INSTALLER_COMMANDS)}</script>
  <script id="__crapload_superpowers__" type="application/json" nonce="{safe_nonce}">{_escape_json_for_script(_SUPERPOWERS)}</script>
  <script nonce="{safe_nonce}">
    (function() {{
      function getCookie(name) {{
        var parts = document.cookie ? document.cookie.split('; ') : [];
        for (var i = 0; i < parts.length; i++) {{
          var idx = parts[i].indexOf('=');
          if (idx > 0 && parts[i].slice(0, idx) === name) {{
            return decodeURIComponent(parts[i].slice(idx + 1));
          }}
        }}
        return '';
      }}

      // Theme switcher (Light / Dark / System)
      var modes = ['system', 'light', 'dark'];
      var themeBtn = document.getElementById('cycle-theme-btn');
      function applyTheme(mode) {{
        try {{ localStorage.setItem('crapload-theme', mode); }} catch (e) {{}}
        var dark = mode === 'dark' || (mode === 'system' && window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches);
        document.documentElement.classList.toggle('dark', dark);
        if (themeBtn) themeBtn.textContent = 'Theme: ' + mode.charAt(0).toUpperCase() + mode.slice(1);
        var playTheme = document.getElementById('playground-theme-state');
        if (playTheme) playTheme.textContent = mode + (dark ? ' (dark)' : ' (light)');
      }}
      var initialTheme = 'system';
      try {{ initialTheme = localStorage.getItem('crapload-theme') || 'system'; }} catch (e) {{}}
      applyTheme(initialTheme);
      if (themeBtn) {{
        themeBtn.addEventListener('click', function() {{
          var cur = 'system';
          try {{ cur = localStorage.getItem('crapload-theme') || 'system'; }} catch (e) {{}}
          var next = modes[(modes.indexOf(cur) + 1) % modes.length];
          applyTheme(next);
        }});
      }}
      document.querySelectorAll('[data-set-theme]').forEach(function(btn) {{
        btn.addEventListener('click', function() {{
          applyTheme(btn.getAttribute('data-set-theme') || 'system');
        }});
      }});

      // RTL toggle
      var dirBtn = document.getElementById('toggle-dir-btn');
      function applyDir(dir) {{
        document.documentElement.setAttribute('dir', dir);
        try {{ localStorage.setItem('crapload-dir', dir); }} catch (e) {{}}
        if (dirBtn) dirBtn.textContent = dir.toUpperCase();
        var playDir = document.getElementById('playground-dir-state');
        if (playDir) playDir.textContent = dir.toUpperCase();
      }}
      applyDir(document.documentElement.getAttribute('dir') || 'ltr');
      function toggleDir() {{
        var cur = document.documentElement.getAttribute('dir') || 'ltr';
        applyDir(cur === 'rtl' ? 'ltr' : 'rtl');
      }}
      if (dirBtn) dirBtn.addEventListener('click', toggleDir);
      var playDirBtn = document.getElementById('playground-dir-btn');
      if (playDirBtn) playDirBtn.addEventListener('click', toggleDir);

      // Mobile Sheet
      var sheetBackdrop = document.getElementById('sheet-backdrop');
      var openSheetBtn = document.getElementById('open-sheet-btn');
      var closeSheetBtn = document.getElementById('close-sheet-btn');
      if (openSheetBtn && sheetBackdrop) {{
        openSheetBtn.addEventListener('click', function() {{ sheetBackdrop.classList.add('open'); }});
      }}
      if (closeSheetBtn && sheetBackdrop) {{
        closeSheetBtn.addEventListener('click', function() {{ sheetBackdrop.classList.remove('open'); }});
      }}
      if (sheetBackdrop) {{
        sheetBackdrop.addEventListener('click', function(e) {{
          if (e.target === sheetBackdrop) sheetBackdrop.classList.remove('open');
        }});
      }}

      // Command Palette (⌘K)
      var searchIndexEl = document.getElementById('__crapload_search_index__');
      var searchItems = searchIndexEl ? JSON.parse(searchIndexEl.textContent || '[]') : [];
      var paletteBackdrop = document.getElementById('palette-backdrop');
      var paletteInput = document.getElementById('palette-input');
      var paletteList = document.getElementById('palette-list');
      function renderPalette(q) {{
        if (!paletteList) return;
        var needle = (q || '').trim().toLowerCase();
        var filtered = searchItems.filter(function(item) {{
          if (!needle) return true;
          return (item.title + ' ' + item.description + ' ' + item.category + ' ' + item.href).toLowerCase().indexOf(needle) !== -1;
        }});
        paletteList.innerHTML = '';
        if (filtered.length === 0) {{
          var empty = document.createElement('div');
          empty.style.padding = '1rem';
          empty.style.color = 'var(--ink-muted)';
          empty.textContent = 'No matching pages.';
          paletteList.appendChild(empty);
          return;
        }}
        filtered.forEach(function(item) {{
          var a = document.createElement('a');
          a.className = 'palette-item';
          a.href = item.href;
          var left = document.createElement('div');
          var titleEl = document.createElement('div');
          titleEl.style.fontWeight = '600';
          titleEl.textContent = item.title;
          var descEl = document.createElement('div');
          descEl.style.fontSize = '0.78rem';
          descEl.style.color = 'var(--ink-muted)';
          descEl.textContent = item.description;
          left.appendChild(titleEl);
          left.appendChild(descEl);
          var badge = document.createElement('span');
          badge.className = 'brand-badge';
          badge.textContent = item.category;
          a.appendChild(left);
          a.appendChild(badge);
          paletteList.appendChild(a);
        }});
      }}
      function openPalette() {{
        if (!paletteBackdrop) return;
        paletteBackdrop.classList.add('open');
        renderPalette(paletteInput ? paletteInput.value : '');
        if (paletteInput) paletteInput.focus();
      }}
      function closePalette() {{
        if (paletteBackdrop) paletteBackdrop.classList.remove('open');
      }}
      var openPaletteBtn = document.getElementById('open-palette-btn');
      if (openPaletteBtn) openPaletteBtn.addEventListener('click', openPalette);
      var playPaletteBtn = document.getElementById('playground-palette-btn');
      if (playPaletteBtn) playPaletteBtn.addEventListener('click', openPalette);
      if (paletteBackdrop) {{
        paletteBackdrop.addEventListener('click', function(e) {{
          if (e.target === paletteBackdrop) closePalette();
        }});
      }}
      if (paletteInput) {{
        paletteInput.addEventListener('input', function() {{ renderPalette(paletteInput.value); }});
      }}
      document.addEventListener('keydown', function(e) {{
        if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {{
          e.preventDefault();
          if (paletteBackdrop && paletteBackdrop.classList.contains('open')) closePalette();
          else openPalette();
        }} else if (e.key === 'Escape') {{
          closePalette();
          if (sheetBackdrop) sheetBackdrop.classList.remove('open');
        }}
      }});

      // Installer tabs & copy
      var installerEl = document.getElementById('__crapload_installer__');
      var installerCmds = installerEl ? JSON.parse(installerEl.textContent || '{{}}') : {{}};
      var installerCmdSpan = document.getElementById('installer-cmd');
      var installerCopyBtn = document.getElementById('installer-copy-btn');
      document.querySelectorAll('[data-install-tab]').forEach(function(tab) {{
        tab.addEventListener('click', function() {{
          var key = tab.getAttribute('data-install-tab') || 'curl';
          document.querySelectorAll('[data-install-tab]').forEach(function(t) {{ t.classList.remove('active'); }});
          tab.classList.add('active');
          if (installerCmdSpan && installerCmds[key]) installerCmdSpan.textContent = installerCmds[key];
        }});
      }});
      function copyText(text, btn, defaultLabel) {{
        if (navigator.clipboard && navigator.clipboard.writeText) {{
          navigator.clipboard.writeText(text).catch(function() {{}});
        }}
        if (btn) {{
          btn.textContent = 'Copied ✓';
          setTimeout(function() {{ btn.textContent = defaultLabel; }}, 1500);
        }}
      }}
      if (installerCopyBtn && installerCmdSpan) {{
        installerCopyBtn.addEventListener('click', function() {{
          copyText(installerCmdSpan.textContent || '', installerCopyBtn, 'Copy');
        }});
      }}

      // Superpowers switcher
      var spEl = document.getElementById('__crapload_superpowers__');
      var superpowers = spEl ? JSON.parse(spEl.textContent || '[]') : [];
      var spTitle = document.getElementById('sp-title');
      var spSummary = document.getElementById('sp-summary');
      var spBullets = document.getElementById('sp-bullets');
      var spCode = document.getElementById('sp-code');
      document.querySelectorAll('[data-sp-tab]').forEach(function(btn) {{
        btn.addEventListener('click', function() {{
          var id = btn.getAttribute('data-sp-tab');
          var item = superpowers.find(function(s) {{ return s.id === id; }});
          if (!item) return;
          document.querySelectorAll('[data-sp-tab]').forEach(function(b) {{ b.classList.remove('active'); }});
          btn.classList.add('active');
          if (spTitle) spTitle.textContent = item.title;
          if (spSummary) spSummary.textContent = item.summary;
          if (spCode) spCode.textContent = item.code;
          if (spBullets) {{
            spBullets.innerHTML = '';
            item.bullets.forEach(function(text) {{
              var li = document.createElement('li');
              li.textContent = text;
              spBullets.appendChild(li);
            }});
          }}
        }});
      }});

      // Live API Counter Demo
      var counterVal = document.getElementById('demo-counter-value');
      var counterMeta = document.getElementById('demo-counter-meta');
      var counterJson = document.getElementById('demo-counter-json');
      var counterIncrBtn = document.getElementById('demo-counter-incr');
      var counterResetBtn = document.getElementById('demo-counter-reset');
      async function callDemoCounter(method, action) {{
        var t0 = performance.now();
        try {{
          var opts = {{ method: method, headers: {{ 'Accept': 'application/json' }} }};
          if (method === 'POST') {{
            opts.headers['Content-Type'] = 'application/json';
            var csrf = getCookie('csrftoken');
            if (csrf) opts.headers['X-CSRF-Token'] = csrf;
            opts.body = JSON.stringify({{ action: action || 'increment' }});
          }}
          var res = await fetch('/api/demo/counter', opts);
          var data = await res.json();
          var rtt = (performance.now() - t0).toFixed(1);
          if (counterVal) counterVal.textContent = String(data.count);
          if (counterMeta) counterMeta.textContent = 'Server: ' + data.latency_ms + 'ms · RTT: ' + rtt + 'ms · Last: ' + data.last_action;
          if (counterJson) counterJson.textContent = JSON.stringify(data, null, 2);
        }} catch (err) {{
          if (counterMeta) counterMeta.textContent = 'Request failed';
        }}
      }}
      if (counterIncrBtn) counterIncrBtn.addEventListener('click', function() {{ callDemoCounter('POST', 'increment'); }});
      if (counterResetBtn) counterResetBtn.addEventListener('click', function() {{ callDemoCounter('POST', 'reset'); }});

      // Docs sidebar filter & code copy buttons
      var docsSearchInput = document.getElementById('docs-filter-input');
      if (docsSearchInput) {{
        docsSearchInput.addEventListener('input', function() {{
          var q = docsSearchInput.value.trim().toLowerCase();
          document.querySelectorAll('[data-doc-nav]').forEach(function(el) {{
            var hay = (el.getAttribute('data-doc-hay') || '').toLowerCase();
            el.style.display = !q || hay.indexOf(q) !== -1 ? 'flex' : 'none';
          }});
        }});
      }}
      document.querySelectorAll('[data-copy-code]').forEach(function(btn) {{
        btn.addEventListener('click', function() {{
          var wrap = btn.closest('.doc-code-wrap');
          var codeEl = wrap ? wrap.querySelector('pre code') : null;
          copyText(codeEl ? codeEl.textContent || '' : '', btn, 'Copy');
        }});
      }});
      var copyMdBtn = document.getElementById('copy-md-btn');
      if (copyMdBtn) {{
        copyMdBtn.addEventListener('click', async function() {{
          var mdUrl = copyMdBtn.getAttribute('data-md-url');
          if (!mdUrl) return;
          try {{
            var res = await fetch(mdUrl);
            var text = await res.text();
            copyText(text, copyMdBtn, 'Copy as Markdown');
          }} catch (e) {{}}
        }});
      }}
    }})();
  </script>
</body>
</html>"""


def render_homepage_html(
    *,
    nonce: str,
    docs: list[DocPage],
    counter_snapshot: dict[str, Any],
    version: str = "0.1.0",
) -> str:
    """Render the flagship Crapload homepage."""
    first_sp = _SUPERPOWERS[0]
    sp_tabs_html = "".join(
        f'<button type="button" class="tab-btn{" active" if i == 0 else ""}" data-sp-tab="{sp["id"]}">{html.escape(sp["label"])}</button>'
        for i, sp in enumerate(_SUPERPOWERS)
    )
    sp_bullets_html = "".join(f"<li>{html.escape(b)}</li>" for b in first_sp["bullets"])

    bento_html = "".join(
        f'<article class="bento-card"><span class="bento-mod">{html.escape(mod)}</span>'
        f"<h3>{html.escape(title)}</h3><p>{html.escape(desc)}</p></article>"
        for mod, title, desc in _BENTO_ITEMS
    )

    counter_json = html.escape(json.dumps(counter_snapshot, indent=2))
    count_num = html.escape(str(counter_snapshot.get("count", 0)))

    body_html = f"""
  <main>
    <section class="hero">
      <div class="container">
        <div class="hero-grid">
          <div>
            <span class="eyebrow">MIT Open Source · Python 3.13+ · Vue 3 · Valkey 8</span>
            <h1>The fullstack framework that ages well.</h1>
            <p class="hero-sub">
              Django/DRF ergonomics, Inertia + Bun Vue SSR, Elixir-style <code>LiveView</code>,
              stay-sane Stripe sync, multi-provider AI streaming, and hardened Tailnet ops — built on
              <strong>just 6 Python dependencies</strong> and <strong>zero JS framework bloat</strong>.
            </p>
            <div style="display:flex;gap:0.75rem;flex-wrap:wrap;">
              <a href="/docs/getting-started" class="btn btn-primary">Read the Guide</a>
              <a href="/docs" class="btn">Explore Docs</a>
              <a href="/admin" class="btn">Open /admin</a>
            </div>
          </div>

          <div class="installer" aria-label="Quickstart installer">
            <div class="installer-tabs">
              <div class="tab-group">
                <button type="button" class="tab-btn active" data-install-tab="curl">curl</button>
                <button type="button" class="tab-btn" data-install-tab="uv">uv</button>
                <button type="button" class="tab-btn" data-install-tab="docker">docker</button>
              </div>
              <button type="button" class="btn btn-sm" id="installer-copy-btn">Copy</button>
            </div>
            <div class="installer-body">
              <span class="installer-cmd" id="installer-cmd">{html.escape(_INSTALLER_COMMANDS["curl"])}</span>
            </div>
          </div>
        </div>

        <div class="metrics-strip">
          <div class="metric-pill">
            <div class="metric-val">6 Python Deps</div>
            <div class="metric-lbl">psycopg, psycopg-pool, uvicorn, wsproto, cryptography, httpx</div>
          </div>
          <div class="metric-pill">
            <div class="metric-val">0 JS State Bloat</div>
            <div class="metric-lbl">No Axios, Pinia, Vue Router, or TanStack Query</div>
          </div>
          <div class="metric-pill">
            <div class="metric-val">32+ UI Primitives</div>
            <div class="metric-lbl">Tailwind v4 OKLCH + mobile safe-area components</div>
          </div>
          <div class="metric-pill">
            <div class="metric-val">100% Clean-Room MIT</div>
            <div class="metric-lbl">Paired with BSD-3-Clause Valkey 8 &amp; Postgres 17</div>
          </div>
        </div>
      </div>
    </section>

    <section class="section" id="superpowers">
      <div class="container">
        <div class="section-head">
          <div class="section-kicker">One Stack, Five Superpowers</div>
          <h2>Everything coherent. Nothing bolted on.</h2>
          <p>Switch tabs to inspect how models, Stripe billing, LiveView actors, AI streaming, and hardened VPS ops fit together.</p>
        </div>

        <div class="sp-shell">
          <div class="sp-tabs" role="tablist">{sp_tabs_html}</div>
          <div class="sp-grid">
            <div class="sp-info">
              <h3 id="sp-title">{html.escape(first_sp["title"])}</h3>
              <p id="sp-summary">{html.escape(first_sp["summary"])}</p>
              <ul class="sp-bullets" id="sp-bullets">{sp_bullets_html}</ul>
            </div>
            <pre class="sp-code"><code id="sp-code">{html.escape(first_sp["code"])}</code></pre>
          </div>
        </div>
      </div>
    </section>

    <section class="section" id="playground">
      <div class="container">
        <div class="section-head">
          <div class="section-kicker">Live Interactive Playground</div>
          <h2>Test real ASGI endpoints &amp; UI runtime primitives right here.</h2>
          <p>Click below to invoke live backend endpoints with CSRF protection and inspect timing + JSON responses.</p>
        </div>

        <div class="play-grid">
          <div class="card">
            <h3>Real Backend Counter (<code>/api/demo/counter</code>)</h3>
            <p class="card-muted">Persisted in the live ASGI app process; returns server execution latency and JSON payload.</p>
            <div class="counter-row">
              <span class="counter-num" id="demo-counter-value">{count_num}</span>
              <button type="button" class="btn btn-primary" id="demo-counter-incr">+ Increment</button>
              <button type="button" class="btn" id="demo-counter-reset">Reset</button>
            </div>
            <div id="demo-counter-meta" style="font-size:0.82rem;color:var(--ink-muted);">Ready — click Increment to hit POST /api/demo/counter</div>
            <pre class="json-box" id="demo-counter-json">{counter_json}</pre>
          </div>

          <div class="card">
            <h3>Theme, RTL Direction &amp; Command Palette</h3>
            <p class="card-muted">Crapload's CSS tokens and logical layout classes adapt seamlessly to Dark mode and RTL locales.</p>
            <div style="display:flex;flex-wrap:wrap;gap:0.5rem;margin-bottom:1rem;">
              <button type="button" class="btn btn-sm" data-set-theme="light">Light</button>
              <button type="button" class="btn btn-sm" data-set-theme="dark">Dark</button>
              <button type="button" class="btn btn-sm" data-set-theme="system">System</button>
              <button type="button" class="btn btn-sm" id="playground-dir-btn">Toggle LTR / RTL</button>
              <button type="button" class="btn btn-sm btn-primary" id="playground-palette-btn">Open ⌘K Search</button>
            </div>
            <div style="display:grid;grid-template-columns:1fr 1fr;gap:0.75rem;font-size:0.85rem;">
              <div style="padding:0.75rem;border:1px solid var(--border);border-radius:0.625rem;">
                <div style="color:var(--ink-muted);font-size:0.75rem;">Active Theme</div>
                <strong id="playground-theme-state">system</strong>
              </div>
              <div style="padding:0.75rem;border:1px solid var(--border);border-radius:0.625rem;">
                <div style="color:var(--ink-muted);font-size:0.75rem;">Document Dir</div>
                <strong id="playground-dir-state">LTR</strong>
              </div>
            </div>
          </div>
        </div>
      </div>
    </section>

    <section class="section" id="features">
      <div class="container">
        <div class="section-head">
          <div class="section-kicker">Batteries Included</div>
          <h2>Twelve cohesive subsystems, zero external SaaS tax.</h2>
          <p>Toggle any module via <code>ENABLED_MODULES</code> and <code>.env</code> — unused modules contribute zero routes or tables.</p>
        </div>
        <div class="bento">{bento_html}</div>
      </div>
    </section>

    <section class="section" id="comparison">
      <div class="container">
        <div class="section-head">
          <div class="section-kicker">Why Crapload</div>
          <h2>Built to stay readable five years from now.</h2>
        </div>
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Dimension</th>
                <th>Crapload</th>
                <th>Typical Heavy Mega-Stack</th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <td><strong>Python Runtime Deps</strong></td>
                <td>6 exact-pinned packages (<code>psycopg</code>, <code>psycopg-pool</code>, <code>uvicorn[standard]</code>, <code>wsproto</code>, <code>cryptography</code>, <code>httpx</code>)</td>
                <td>40–120+ transitive packages (Pydantic, Starlette, Redis, Celery, Boto3, etc.)</td>
              </tr>
              <tr>
                <td><strong>Frontend State &amp; Routing</strong></td>
                <td>Zero-dep <code>@crapload/client</code> + Vue 3 + Tailwind v4 OKLCH</td>
                <td>Axios + Pinia + Vue Router + TanStack Query + Unhead</td>
              </tr>
              <tr>
                <td><strong>Licensing Posture</strong></td>
                <td>100% Clean-Room MIT + BSD-3-Clause Valkey 8</td>
                <td>Mixed AGPL / SSPL Redis / proprietary SaaS lock-in</td>
              </tr>
              <tr>
                <td><strong>AI-Agent Legibility</strong></td>
                <td><code>/llms.txt</code>, <code>Accept: text/markdown</code>, <code>--json</code> CLI, &lt;24KB <code>AGENTS.md</code></td>
                <td>Scattered docs &amp; implicit conventions causing hallucinated imports</td>
              </tr>
              <tr>
                <td><strong>Production Ops</strong></td>
                <td><code>DOCKER-USER</code> anti-bypass, Tailnet-first previews, encrypted SigV4 backups</td>
                <td>Manual Nginx/UFW footguns &amp; external backup SaaS</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </section>
  </main>"""

    description = (
        "Clean-room MIT async Python 3.13+ and Vue 3 fullstack framework built on "
        "just 6 Python dependencies and zero JS framework bloat."
    )
    json_ld = {
        "@context": "https://schema.org",
        "@type": "SoftwareApplication",
        "name": "Crapload",
        "applicationCategory": "DeveloperApplication",
        "operatingSystem": "Linux, macOS",
        "license": "https://opensource.org/licenses/MIT",
        "softwareVersion": version,
        "description": description,
    }
    return _render_shell(
        title="crapload — The fullstack framework that ages well.",
        description=description,
        canonical_path="/",
        nonce=nonce,
        body_html=body_html,
        docs=docs,
        version=version,
        json_ld=json_ld,
    )


def render_docs_page_html(
    *,
    doc: DocPage,
    rendered_article_html: str,
    docs: list[DocPage],
    nonce: str,
    version: str = "0.1.0",
) -> str:
    """Render the 3-column documentation hub page."""
    sidebar_items = []
    for item in docs:
        active_cls = " active" if item.slug == doc.slug else ""
        hay = html.escape(f"{item.title} {item.category} {item.description}", quote=True)
        sidebar_items.append(
            f'<a href="/docs/{html.escape(item.slug, quote=True)}" class="docs-nav-item{active_cls}" '
            f'data-doc-nav data-doc-hay="{hay}">'
            f"<span>{html.escape(item.title)}</span>"
            f'<span class="docs-cat">{html.escape(item.category)}</span>'
            "</a>"
        )

    toc_items = []
    for entry in doc.toc:
        indent_cls = " toc-l3" if entry.level >= 3 else ""
        toc_items.append(
            f'<a href="#{html.escape(entry.slug, quote=True)}" class="toc-link{indent_cls}">'
            f"{html.escape(entry.title)}</a>"
        )
    toc_html = (
        "".join(toc_items)
        or '<span style="font-size:0.82rem;color:var(--ink-muted);">No subsections</span>'
    )

    idx = next((i for i, d in enumerate(docs) if d.slug == doc.slug), 0)
    prev_doc = docs[idx - 1] if idx > 0 else None
    next_doc = docs[idx + 1] if idx + 1 < len(docs) else None
    prev_html = (
        f'<a class="btn" href="/docs/{html.escape(prev_doc.slug, quote=True)}">← {html.escape(prev_doc.title)}</a>'
        if prev_doc
        else "<span></span>"
    )
    next_html = (
        f'<a class="btn" href="/docs/{html.escape(next_doc.slug, quote=True)}">{html.escape(next_doc.title)} →</a>'
        if next_doc
        else "<span></span>"
    )

    md_href = f"/docs/{html.escape(doc.slug, quote=True)}.md"

    body_html = f"""
  <div class="docs-layout">
    <aside class="docs-sidebar" aria-label="Documentation navigation">
      <input type="search" class="docs-search" id="docs-filter-input" placeholder="Filter docs..." />
      <nav>{"".join(sidebar_items)}</nav>
      <div style="margin-top:1.25rem;padding-top:1rem;border-top:1px solid var(--border);font-size:0.8rem;color:var(--ink-muted);display:flex;flex-direction:column;gap:0.35rem;">
        <a href="/llms.txt">View /llms.txt</a>
        <a href="/llms-full.txt">View /llms-full.txt</a>
      </div>
    </aside>

    <article class="docs-article">
      <div style="display:flex;align-items:center;gap:0.5rem;margin-bottom:0.5rem;">
        <span class="brand-badge">{html.escape(doc.category)}</span>
        <span style="font-size:0.82rem;color:var(--ink-muted);">/docs/{html.escape(doc.slug)}</span>
      </div>
      {rendered_article_html}
      <div class="docs-pager">
        {prev_html}
        {next_html}
      </div>
    </article>

    <aside class="docs-toc" aria-label="On this page">
      <div class="toc-title">On This Page</div>
      <nav style="margin-bottom:1.25rem;">{toc_html}</nav>
      <div style="display:flex;flex-direction:column;gap:0.5rem;">
        <button type="button" class="btn btn-sm" id="copy-md-btn" data-md-url="{md_href}">Copy as Markdown</button>
        <a href="{md_href}" class="btn btn-sm">Raw .md Source</a>
      </div>
    </aside>
  </div>"""

    return _render_shell(
        title=f"{doc.title} — crapload Docs",
        description=doc.description or f"{doc.title} documentation for Crapload.",
        canonical_path=f"/docs/{doc.slug}",
        nonce=nonce,
        body_html=body_html,
        docs=docs,
        version=version,
    )
