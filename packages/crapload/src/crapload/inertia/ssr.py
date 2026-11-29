"""Stdlib async HTTP client for Bun Vue 3 SSR worker with graceful hydration fallback."""

from __future__ import annotations

import asyncio
import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from crapload.http.response import _json_default
from crapload.logging import get_logger

_logger = get_logger("inertia.ssr")


@dataclass(slots=True, frozen=True)
class SSRResult:
    """Rendered HTML fragment and optional head tags returned by the Bun SSR worker."""

    html: str
    head: str = ""


class BunSSRClient:
    """Pure-stdlib non-blocking HTTP client communicating with a Bun Vue SSR server."""

    def __init__(
        self,
        url: str = "",
        *,
        enabled: bool = False,
        timeout: float = 2.0,
    ) -> None:
        self.url = url.strip()
        self.enabled = bool(enabled)
        self.timeout = float(timeout)

    def _post_sync(self, target_url: str, body: bytes) -> SSRResult | None:
        parsed = urlsplit(target_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return None

        req = urllib.request.Request(
            target_url,
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json, text/html",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                status = getattr(resp, "status", 200)
                if status < 200 or status >= 300:
                    return None
                raw = resp.read().decode("utf-8", errors="replace")
                ctype = str(resp.headers.get("Content-Type", "")).lower()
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
        except (urllib.error.URLError, OSError, TimeoutError, ValueError) as exc:
            _logger.debug("Bun SSR unavailable (%s); falling back to client hydration", exc)
            return None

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
        body = json.dumps(page_payload, default=_json_default, ensure_ascii=False).encode("utf-8")
        return await asyncio.to_thread(self._post_sync, target_url, body)


__all__ = ["BunSSRClient", "SSRResult"]
