"""SEO utilities: XML sitemap and robots.txt CBVs."""

from __future__ import annotations

import inspect
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from xml.sax.saxutils import escape as xml_escape

from crapload.cbv import AllowAny, APIView
from crapload.http.request import Request
from crapload.http.response import Response


@dataclass(slots=True, frozen=True)
class SitemapEntry:
    """Single URL entry rendered into ``/sitemap.xml``."""

    loc: str
    lastmod: str | None = None
    changefreq: str | None = None
    priority: float | None = None


class SitemapView(APIView):
    """Serve valid XML ``/sitemap.xml`` from static entries or async ``get_entries``."""

    permission_classes = (AllowAny,)
    entries: Sequence[SitemapEntry] = ()

    async def get_entries(self, request: Request) -> Sequence[SitemapEntry]:
        """Override cleanly in subclasses to yield dynamic DB/doc entries."""
        return self.entries

    async def get(self, request: Request, **kwargs: Any) -> Response:
        resolved = self.get_entries(request)
        items = await resolved if inspect.isawaitable(resolved) else resolved

        scheme = request.scheme or "https"
        host = request.host or (
            request.app.settings.domain if request.app is not None else "localhost"
        )
        base_url = f"{scheme}://{host}"

        lines = [
            '<?xml version="1.0" encoding="UTF-8"?>',
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
        ]
        for entry in items:
            loc = entry.loc
            if loc.startswith("/"):
                loc = f"{base_url}{loc}"
            lines.append("  <url>")
            lines.append(f"    <loc>{xml_escape(loc)}</loc>")
            if entry.lastmod:
                lines.append(f"    <lastmod>{xml_escape(entry.lastmod)}</lastmod>")
            if entry.changefreq:
                lines.append(f"    <changefreq>{xml_escape(entry.changefreq)}</changefreq>")
            if entry.priority is not None:
                lines.append(f"    <priority>{entry.priority:.1f}</priority>")
            lines.append("  </url>")
        lines.append("</urlset>")

        return Response(
            content="\n".join(lines),
            status_code=200,
            media_type="application/xml; charset=utf-8",
        )


class RobotsView(APIView):
    """Serve ``/robots.txt`` with sane defaults and sitemap link."""

    permission_classes = (AllowAny,)
    allow_paths: Sequence[str] = ("/",)
    disallow_paths: Sequence[str] = ("/admin", "/api", "/dev")
    sitemap_path: str = "/sitemap.xml"

    async def get(self, request: Request, **kwargs: Any) -> Response:
        scheme = request.scheme or "https"
        host = request.host or (
            request.app.settings.domain if request.app is not None else "localhost"
        )
        sitemap_url = (
            self.sitemap_path
            if self.sitemap_path.startswith("http")
            else f"{scheme}://{host}{self.sitemap_path}"
        )
        lines = ["User-agent: *"]
        lines.extend(f"Allow: {p}" for p in self.allow_paths)
        lines.extend(f"Disallow: {p}" for p in self.disallow_paths)
        lines.append(f"Sitemap: {sitemap_url}")
        return Response(
            content="\n".join(lines) + "\n",
            status_code=200,
            media_type="text/plain; charset=utf-8",
        )


__all__ = ["RobotsView", "SitemapEntry", "SitemapView"]
