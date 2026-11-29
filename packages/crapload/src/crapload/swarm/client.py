"""Pure-stdlib async client for the read-only Crapload Swarm Agent."""

from __future__ import annotations

import asyncio
import json
import urllib.error
import urllib.request
from typing import Any


class SwarmClient:
    """Async HTTP client talking strictly to the read-only ``swarm-agent`` sidecar."""

    def __init__(
        self,
        base_url: str,
        *,
        token: str = "",
        timeout: float = 4.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout

    def _fetch_sync(self, path: str) -> dict[str, Any]:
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
        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8")
                parsed = json.loads(raw) if raw else {}
                if isinstance(parsed, dict):
                    parsed.setdefault("available", True)
                    return parsed
                return {"available": True, "data": parsed}
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            return {
                "available": False,
                "swarm_active": False,
                "error": f"Swarm agent returned HTTP {exc.code}: {body}",
                "nodes": [],
                "services": [],
                "tasks": [],
            }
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
        return await asyncio.to_thread(self._fetch_sync, "/cluster")


__all__ = ["SwarmClient"]
