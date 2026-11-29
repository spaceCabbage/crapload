"""Async client for the read-only Crapload Swarm Agent built on ``httpx``."""

from __future__ import annotations

import asyncio
import weakref
from typing import Any

import httpx

_SWARM_LOOP_CLIENTS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, httpx.AsyncClient] = (
    weakref.WeakKeyDictionary()
)


def _get_swarm_http_client() -> httpx.AsyncClient:
    loop = asyncio.get_running_loop()
    client = _SWARM_LOOP_CLIENTS.get(loop)
    if client is None or client.is_closed:
        client = httpx.AsyncClient(
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=5),
        )
        _SWARM_LOOP_CLIENTS[loop] = client
    return client


class SwarmClient:
    """Async HTTP client talking strictly to the read-only ``swarm-agent`` sidecar."""

    def __init__(
        self,
        base_url: str,
        *,
        token: str = "",
        timeout: float = 4.0,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout
        self._http_client = http_client

    async def _fetch(self, path: str) -> dict[str, Any]:
        if not self.base_url:
            return {
                "available": False,
                "swarm_active": False,
                "error": "SWARM_AGENT_URL is not configured",
                "nodes": [],
                "services": [],
                "tasks": [],
            }
        url = f"{self.base_url}{path}"
        headers = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        client = self._http_client or _get_swarm_http_client()
        try:
            resp = await client.get(url, headers=headers, timeout=self.timeout)
            if resp.status_code >= 400:
                return {
                    "available": False,
                    "swarm_active": False,
                    "error": f"Swarm agent returned HTTP {resp.status_code}: {resp.text}",
                    "nodes": [],
                    "services": [],
                    "tasks": [],
                }
            parsed = resp.json() if resp.content else {}
            if isinstance(parsed, dict):
                parsed.setdefault("available", True)
                return parsed
            return {"available": True, "data": parsed}
        except Exception as exc:
            return {
                "available": False,
                "swarm_active": False,
                "error": f"Unable to reach Swarm agent ({self.base_url}): {exc}",
                "nodes": [],
                "services": [],
                "tasks": [],
            }

    async def get_cluster_snapshot(self) -> dict[str, Any]:
        """Fetch the sanitized Swarm cluster, nodes, services, and tasks snapshot."""
        return await self._fetch("/cluster")


__all__ = ["SwarmClient"]
