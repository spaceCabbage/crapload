"""Channel presence tracking over ChannelHub with optional Valkey/Redis distribution."""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from typing import TYPE_CHECKING, Any

from crapload.logging import get_logger
from crapload.ws.hub import ChannelHub

if TYPE_CHECKING:
    from crapload.redis import RedisClient

_logger = get_logger("ws.presence")


class PresenceTracker:
    """Track active client presence metadata per channel and broadcast updates."""

    def __init__(
        self,
        hub: ChannelHub,
        *,
        redis: RedisClient | None = None,
        redis_prefix: str = "crapload:presence:",
        ttl_seconds: int = 300,
    ) -> None:
        self.hub = hub
        self._redis = redis
        self._redis_prefix = redis_prefix
        self._ttl_seconds = max(10, int(ttl_seconds))
        self._channels: dict[str, dict[str, dict[str, Any]]] = {}
        self._client_channels: dict[str, set[str]] = {}
        self._lock = asyncio.Lock()

    def bind_redis(self, redis: RedisClient | None) -> None:
        """Attach or replace the Valkey/Redis client used for multi-replica presence."""
        self._redis = redis

    def _hash_key(self, channel: str) -> str:
        return f"{self._redis_prefix}{channel}"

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

    async def _redis_snapshot(self, channel: str) -> list[dict[str, Any]] | None:
        if self._redis is None:
            return None
        hash_key = self._hash_key(channel)
        try:
            raw_map = await self._redis.hgetall(hash_key)
        except Exception as exc:
            _logger.warning("Presence Redis hgetall failed for %s: %s", channel, exc)
            return None

        now = time.time()
        stale_fields: list[str] = []
        active_members: dict[str, dict[str, Any]] = {}
        for cid, raw_json in raw_map.items():
            try:
                parsed = json.loads(raw_json)
            except ValueError:
                stale_fields.append(cid)
                continue
            joined_at = float(parsed.get("joined_at", now))
            if (now - joined_at) > self._ttl_seconds * 2:
                stale_fields.append(cid)
                continue
            active_members[cid] = {
                "client_id": str(parsed.get("client_id", cid)),
                "meta": dict(parsed.get("meta") or {}),
                "joined_at": joined_at,
            }

        if stale_fields:
            with contextlib.suppress(Exception):
                await self._redis.hdel(hash_key, *stale_fields)

        async with self._lock:
            if active_members:
                self._channels[channel] = active_members
            else:
                self._channels.pop(channel, None)
        return self._snapshot(channel)

    async def join(
        self,
        channel: str,
        client_id: str,
        meta: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Register ``client_id`` on ``channel`` and broadcast ``presence:join``."""
        entry = {
            "client_id": client_id,
            "meta": dict(meta or {}),
            "joined_at": time.time(),
        }
        async with self._lock:
            members = self._channels.setdefault(channel, {})
            members[client_id] = entry
            self._client_channels.setdefault(client_id, set()).add(channel)
            snapshot = self._snapshot(channel)

        if self._redis is not None:
            hash_key = self._hash_key(channel)
            try:
                await self._redis.hset(
                    hash_key, client_id, json.dumps(entry, separators=(",", ":"))
                )
                await self._redis.expire(hash_key, self._ttl_seconds)
                dist = await self._redis_snapshot(channel)
                if dist is not None:
                    snapshot = dist
            except Exception as exc:
                _logger.warning("Presence Redis join failed for %s: %s", channel, exc)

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
                existing["joined_at"] = time.time()
            entry = dict(existing)
            updated_meta = dict(existing["meta"])
            snapshot = self._snapshot(channel)

        if self._redis is not None:
            hash_key = self._hash_key(channel)
            try:
                await self._redis.hset(
                    hash_key, client_id, json.dumps(entry, separators=(",", ":"))
                )
                await self._redis.expire(hash_key, self._ttl_seconds)
                dist = await self._redis_snapshot(channel)
                if dist is not None:
                    snapshot = dist
            except Exception as exc:
                _logger.warning("Presence Redis update failed for %s: %s", channel, exc)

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

        if self._redis is not None:
            hash_key = self._hash_key(channel)
            try:
                deleted = await self._redis.hdel(hash_key, client_id)
                if removed is None and deleted > 0:
                    removed = {"meta": {}}
                dist = await self._redis_snapshot(channel)
                if dist is not None:
                    snapshot = dist
            except Exception as exc:
                _logger.warning("Presence Redis leave failed for %s: %s", channel, exc)

        if removed is not None:
            await self.hub.broadcast(
                channel,
                "presence:leave",
                {
                    "client_id": client_id,
                    "meta": dict(removed.get("meta") or {}),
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

    async def list_distributed(self, channel: str) -> list[dict[str, Any]]:
        """Return cross-replica channel member list when Redis is attached."""
        dist = await self._redis_snapshot(channel)
        if dist is not None:
            return dist
        return self._snapshot(channel)

    async def sync(self, channel: str) -> list[dict[str, Any]]:
        """Broadcast a full ``presence:sync`` snapshot for ``channel``."""
        snapshot = await self.list_distributed(channel)
        await self.hub.broadcast(channel, "presence:sync", {"members": snapshot})
        return snapshot

    def list(self, channel: str) -> list[dict[str, Any]]:
        """Return the current presence member list for ``channel``."""
        return self._snapshot(channel)


__all__ = ["PresenceTracker"]
