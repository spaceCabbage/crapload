"""Channel presence tracking over ChannelHub for live online/viewing/typing state."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from crapload.ws.hub import ChannelHub


class PresenceTracker:
    """Track active client presence metadata per channel and broadcast updates."""

    def __init__(self, hub: ChannelHub) -> None:
        self.hub = hub
        self._channels: dict[str, dict[str, dict[str, Any]]] = {}
        self._client_channels: dict[str, set[str]] = {}
        self._lock = asyncio.Lock()

    def _snapshot(self, channel: str) -> list[dict[str, Any]]:
        members = self._channels.get(channel, {})
        return [
            {
                "client_id": cid,
                "meta": dict(entry["meta"]),
                "joined_at": entry["joined_at"],
            }
            for cid, entry in members.items()
        ]

    async def join(
        self,
        channel: str,
        client_id: str,
        meta: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Register ``client_id`` on ``channel`` and broadcast ``presence:join``."""
        async with self._lock:
            members = self._channels.setdefault(channel, {})
            entry = {
                "client_id": client_id,
                "meta": dict(meta or {}),
                "joined_at": time.time(),
            }
            members[client_id] = entry
            self._client_channels.setdefault(client_id, set()).add(channel)
            snapshot = self._snapshot(channel)

        await self.hub.broadcast(
            channel,
            "presence:join",
            {
                "client_id": client_id,
                "meta": dict(entry["meta"]),
                "members": snapshot,
            },
        )
        return snapshot

    async def update(
        self,
        channel: str,
        client_id: str,
        meta: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """Update presence metadata for ``client_id`` and broadcast ``presence:sync``."""
        async with self._lock:
            members = self._channels.setdefault(channel, {})
            existing = members.get(client_id)
            if existing is None:
                existing = {
                    "client_id": client_id,
                    "meta": dict(meta),
                    "joined_at": time.time(),
                }
                members[client_id] = existing
                self._client_channels.setdefault(client_id, set()).add(channel)
            else:
                merged = dict(existing["meta"])
                merged.update(meta)
                existing["meta"] = merged
            updated_meta = dict(existing["meta"])
            snapshot = self._snapshot(channel)

        await self.hub.broadcast(
            channel,
            "presence:sync",
            {
                "client_id": client_id,
                "meta": updated_meta,
                "members": snapshot,
            },
        )
        return snapshot

    async def leave(self, channel: str, client_id: str) -> list[dict[str, Any]]:
        """Remove ``client_id`` from ``channel`` and broadcast ``presence:leave``."""
        async with self._lock:
            members = self._channels.get(channel)
            removed = members.pop(client_id, None) if members is not None else None
            if members is not None and not members:
                self._channels.pop(channel, None)
            channels = self._client_channels.get(client_id)
            if channels is not None:
                channels.discard(channel)
                if not channels:
                    self._client_channels.pop(client_id, None)
            snapshot = self._snapshot(channel)

        if removed is not None:
            await self.hub.broadcast(
                channel,
                "presence:leave",
                {
                    "client_id": client_id,
                    "meta": dict(removed["meta"]),
                    "members": snapshot,
                },
            )
        return snapshot

    async def leave_all(self, client_id: str) -> list[str]:
        """Remove ``client_id`` from every channel it joined."""
        async with self._lock:
            channels = list(self._client_channels.get(client_id, ()))
        for channel in channels:
            await self.leave(channel, client_id)
        return channels

    async def sync(self, channel: str) -> list[dict[str, Any]]:
        """Broadcast a full ``presence:sync`` snapshot for ``channel``."""
        async with self._lock:
            snapshot = self._snapshot(channel)
        await self.hub.broadcast(channel, "presence:sync", {"members": snapshot})
        return snapshot

    def list(self, channel: str) -> list[dict[str, Any]]:
        """Return the current presence member list for ``channel``."""
        return self._snapshot(channel)


__all__ = ["PresenceTracker"]
