"""Inertia-style PageView CBV, HeadMeta SEO helper, and SSR-ready HTML5 shell."""

from __future__ import annotations

import html
import inspect
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from crapload.cbv.views import APIView
from crapload.di import compile_callable, resolve_and_call
from crapload.http.response import HTMLResponse, JSONResponse, Response, _json_default
from crapload.inertia.ssr import BunSSRClient

if TYPE_CHECKING:
    from crapload.http.request import Request


_JSON_SCRIPT_TRANS = str.maketrans({"<": "\\u003c", ">": "\\u003e", "&": "\\u0026"})


def _escape_script_json(payload: Any) -> str:
    raw = json.dumps(payload, default=_json_default, ensure_ascii=False, separators=(",", ":"))
    return raw.translate(_JSON_SCRIPT_TRANS)


def _render_client_tags(request: Request, nonce_attr: str) -> str:
    """Emit Vite HMR scripts in debug development or hashed manifest assets in production."""
    app = getattr(request, "app", None)
    settings = getattr(app, "settings", None) if app is not None else None
    if settings is None:
        return ""

    if settings.environment == "development" and settings.debug:
        return (
            f'  <script type="module"{nonce_attr} src="/@vite/client"></script>\n'
            f'  <script type="module"{nonce_attr} src="/src/main.ts"></script>\n'
        )

    candidates = [
        settings.static_root / ".vite" / "manifest.json",
        settings.base_dir / "staticfiles" / ".vite" / "manifest.json",
        settings.base_dir / "client" / "dist" / ".vite" / "manifest.json",
        Path("/srv/static/.vite/manifest.json"),
    ]
    manifest_data: dict[str, Any] | None = None
    for cand in candidates:
        if cand.is_file():
            try:
                manifest_data = json.loads(cand.read_text(encoding="utf-8"))
                break
            except Exception:
                continue
    if not isinstance(manifest_data, dict):
        return ""

    entry = manifest_data.get("src/main.ts")
    if not isinstance(entry, dict):
        entry = next(
            (v for v in manifest_data.values() if isinstance(v, dict) and v.get("isEntry")),
            None,
        )
    if not isinstance(entry, dict):
        return ""

    tags: list[str] = []
    for css_path in entry.get("css") or ():
        safe_css = html.escape(str(css_path).lstrip("/"), quote=True)
        tags.append(f'  <link rel="stylesheet" href="/{safe_css}">\n')
    file_path = entry.get("file")
    if file_path:
        safe_js = html.escape(str(file_path).lstrip("/"), quote=True)
        tags.append(f'  <script type="module"{nonce_attr} src="/{safe_js}"></script>\n')
    return "".join(tags)


@dataclass(slots=True)
class HeadMeta:
    """Typed SEO / OpenGraph / JSON-LD head metadata rendered with strict HTML escaping."""

    title: str = ""
    description: str = ""
    canonical: str = ""
    og_image: str = ""
    json_ld: dict[str, Any] | None = None
    extra_meta: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Serialize head metadata into a JSON-compatible payload."""
        return {
            "title": self.title,
            "description": self.description,
            "canonical": self.canonical,
            "og_image": self.og_image,
            "json_ld": self.json_ld,
            "extra_meta": [dict(m) for m in self.extra_meta],
        }

    def render_html(self, nonce: str = "") -> str:
        """Render escaped ``<title>``, ``<meta>``, ``<link>``, and ``ld+json`` tags."""
        tags: list[str] = []
        if self.title:
            safe_title = html.escape(self.title, quote=True)
            tags.append(f"<title>{safe_title}</title>")
            tags.append(f'<meta property="og:title" content="{safe_title}">')
        if self.description:
            safe_desc = html.escape(self.description, quote=True)
            tags.append(f'<meta name="description" content="{safe_desc}">')
            tags.append(f'<meta property="og:description" content="{safe_desc}">')
        if self.canonical:
            safe_canonical = html.escape(self.canonical, quote=True)
            tags.append(f'<link rel="canonical" href="{safe_canonical}">')
        if self.og_image:
            safe_img = html.escape(self.og_image, quote=True)
            tags.append(f'<meta property="og:image" content="{safe_img}">')

        for item in self.extra_meta:
            attrs = " ".join(
                f'{html.escape(str(k), quote=True)}="{html.escape(str(v), quote=True)}"'
                for k, v in item.items()
            )
            if attrs:
                tags.append(f"<meta {attrs}>")

        if self.json_ld is not None:
            nonce_attr = f' nonce="{html.escape(nonce, quote=True)}"' if nonce else ""
            safe_ld = _escape_script_json(self.json_ld)
            tags.append(f'<script type="application/ld+json"{nonce_attr}>{safe_ld}</script>')

        return "\n  ".join(tags)


class PageView(APIView):
    """Server-routed Vue page CBV supporting partial JSON navigation and Bun SSR HTML."""

    component: str = ""
    ssr: bool | None = None

    async def get_props(self, request: Request, **kwargs: Any) -> dict[str, Any]:
        """Override to return JSON-serializable props for the page component."""
        return {}

    async def get_head(self, request: Request, props: dict[str, Any]) -> HeadMeta:
        """Override to build dynamic SEO metadata for the page."""
        title = str(props.get("title") or self.component or type(self).__name__)
        return HeadMeta(title=title)

    def get_version(self, request: Request) -> str:
        """Return the current asset/application version string."""
        if request.app is not None:
            return str(getattr(request.app.settings, "version", "0.1.0"))
        return "0.1.0"

    def _get_ssr_client(self, request: Request) -> BunSSRClient:
        settings = request.app.settings if request.app is not None else None
        enabled = (
            bool(self.ssr)
            if self.ssr is not None
            else bool(getattr(settings, "ssr_enabled", False))
        )
        ssr_url = str(getattr(settings, "ssr_url", "") or "")
        return BunSSRClient(url=ssr_url, enabled=enabled)

    async def get(self, request: Request, **kwargs: Any) -> Response:
        """Serve JSON page payload on ``X-Crapload-Nav: 1`` or full SSR HTML5 shell."""
        component_name = self.component or type(self).__name__

        app = getattr(request, "app", None)
        di = getattr(app, "di", None)
        props_fn = getattr(type(self), "get_props", self.get_props)
        compiled_props = compile_callable(
            props_fn,
            skip_self=True,
            owner_type=type(self),
            known_types=getattr(di, "_known_types_by_name", None),
        )
        if compiled_props.uses_di:
            props = await resolve_and_call(
                self.get_props,
                container=di,
                request=request,
                app=app,
                extra_kwargs=kwargs,
                bound_self=self,
            )
        else:
            props_result = self.get_props(request, **kwargs)
            props = await props_result if inspect.isawaitable(props_result) else props_result

        head_result = self.get_head(request, props)
        head_obj = await head_result if inspect.isawaitable(head_result) else head_result
        head_meta = head_obj if isinstance(head_obj, HeadMeta) else HeadMeta(**dict(head_obj))

        qs = request.query_string.decode("latin-1") if request.query_string else ""
        page_url = f"{request.path}?{qs}" if qs else request.path

        page_payload: dict[str, Any] = {
            "component": component_name,
            "props": props,
            "head": head_meta.to_dict(),
            "url": page_url,
            "version": self.get_version(request),
        }

        if request.headers.get("x-crapload-nav", "").strip() == "1":
            return JSONResponse(
                page_payload,
                headers={
                    "X-Crapload-Page": "1",
                    "Vary": "X-Crapload-Nav",
                },
            )

        nonce = str(request.state.get("csp_nonce", ""))
        nonce_attr = f' nonce="{html.escape(nonce, quote=True)}"' if nonce else ""

        ssr_client = self._get_ssr_client(request)
        ssr_result = await ssr_client.render(page_payload)
        app_inner = ssr_result.html if ssr_result is not None else ""
        ssr_head = f"\n  {ssr_result.head}" if (ssr_result is not None and ssr_result.head) else ""

        head_html = head_meta.render_html(nonce=nonce)
        safe_page_json = _escape_script_json(page_payload)
        client_tags = _render_client_tags(request, nonce_attr)

        document = (
            "<!DOCTYPE html>\n"
            '<html lang="en">\n'
            "<head>\n"
            '  <meta charset="utf-8">\n'
            '  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">\n'
            "  <link rel=\"icon\" type=\"image/svg+xml\" href=\"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='8' fill='%234f46e5'/%3E%3Ctext x='16' y='22' text-anchor='middle' font-size='18' font-family='sans-serif' font-weight='bold' fill='white'%3EC%3C/text%3E%3C/svg%3E\">\n"
            f"  {head_html}{ssr_head}\n"
            "</head>\n"
            "<body>\n"
            f'  <div id="app">{app_inner}</div>\n'
            f'  <script id="__crapload_page__" type="application/json"{nonce_attr}>{safe_page_json}</script>\n'
            f"{client_tags}"
            "</body>\n"
            "</html>\n"
        )
        return HTMLResponse(document, headers={"Vary": "X-Crapload-Nav"})


__all__ = ["HeadMeta", "PageView"]
