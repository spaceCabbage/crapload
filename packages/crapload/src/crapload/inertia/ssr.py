"""Pooled async HTTP client for Bun Vue 3 SSR worker with graceful hydration fallback."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

from crapload.http.client import get_shared_http_client
from crapload.http.response import _json_default
from crapload.logging import get_logger

_logger = get_logger("inertia.ssr")


@dataclass(slots=True, frozen=True)
class SSRResult:
    """Rendered HTML fragment and optional head tags returned by the Bun SSR worker."""

    html: str
    head: str = ""


class BunSSRClient:
    """Pooled async HTTP client communicating with a Bun Vue SSR server."""

    def __init__(
        self,
        url: str = "",
        *,
        enabled: bool = False,
        timeout: float = 2.0,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.url = url.strip()
        self.enabled = bool(enabled)
        self.timeout = float(timeout)
        self._http_client = http_client

    async def render(
        self,
        page_payload: dict[str, Any],
        *,
        url: str | None = None,
    ) -> SSRResult | None:
        """Render ``page_payload`` via Bun SSR, returning ``None`` if disabled or unreachable."""
        target_url = (url or self.url).strip()
        if not self.enabled or not target_url:
            return None
        parsed = urlsplit(target_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return None

        body = json.dumps(page_payload, default=_json_default, ensure_ascii=False).encode("utf-8")
        client = self._http_client or get_shared_http_client()
        try:
            resp = await client.post(
                target_url,
                content=body,
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/html",
                },
                timeout=self.timeout,
            )
            if resp.status_code < 200 or resp.status_code >= 300:
                return None
            raw = resp.text
            ctype = resp.headers.get("content-type", "").lower()
            if "application/json" in ctype or raw.lstrip().startswith("{"):
                try:
                    data = json.loads(raw)
                    if isinstance(data, dict):
                        return SSRResult(
                            html=str(data.get("html", "")),
                            head=str(data.get("head", "")),
                        )
                except json.JSONDecodeError:
                    return None
            return SSRResult(html=raw, head="")
        except (httpx.HTTPError, ValueError) as exc:
            _logger.debug("Bun SSR unavailable (%s); falling back to client hydration", exc)
            return None


__all__ = ["BunSSRClient", "SSRResult"]
