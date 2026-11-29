"""Valkey + in-memory cache with O(1) versioned tag invalidation & stampede locks."""

from __future__ import annotations

import asyncio
import functools
import inspect
import json
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterable
from typing import TYPE_CHECKING, Any

from crapload.logging import get_logger
from crapload.utils.crypto import sha256_hex

if TYPE_CHECKING:
    from crapload.redis import RedisClient

_logger = get_logger("cache")
_MISS = object()


class Cache:
    """Application cache backed by Valkey/Redis when available or bounded LRU memory."""

    def __init__(
        self,
        *,
        redis: RedisClient | None = None,
        prefix: str = "crapload:cache:",
        default_ttl: int = 300,
        max_memory_entries: int = 1000,
    ) -> None:
        self._redis = redis
        self.prefix = prefix
        self.default_ttl = max(1, int(default_ttl))
        self.max_memory_entries = max(10, int(max_memory_entries))
        self._memory: OrderedDict[str, tuple[Any, float]] = OrderedDict()
        self._tag_epochs: dict[str, str] = {}
        self._key_locks: dict[str, asyncio.Lock] = {}
        self._guard = asyncio.Lock()

    def bind_redis(self, redis: RedisClient | None) -> None:
        """Attach or replace the Valkey/Redis client."""
        self._redis = redis

    def _raw_key(self, key: str) -> str:
        return f"{self.prefix}{key}"

    def _tag_epoch_key(self, tag: str) -> str:
        return f"{self.prefix}tag:{tag}"

    def _lock_for(self, key: str) -> asyncio.Lock:
        lock = self._key_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._key_locks[key] = lock
        return lock

    async def _get_tag_epochs(self, tags: Iterable[str]) -> dict[str, str]:
        epochs: dict[str, str] = {}
        for tag in tags:
            tag_str = str(tag)
            if self._redis is not None:
                try:
                    raw = await self._redis.get(self._tag_epoch_key(tag_str))
                    if raw is not None:
                        val = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
                        epochs[tag_str] = val
                        continue
                except Exception as exc:
                    _logger.warning("Cache tag read failed for %s: %s", tag_str, exc)
            epochs[tag_str] = self._tag_epochs.get(tag_str, "0")
        return epochs

    async def _envelope_is_fresh(self, envelope: dict[str, Any]) -> bool:
        recorded = envelope.get("tags")
        if not isinstance(recorded, dict) or not recorded:
            return True
        current = await self._get_tag_epochs(recorded.keys())
        return all(str(recorded[t]) == str(current.get(t, "0")) for t in recorded)

    async def get(self, key: str, default: Any = None) -> Any:
        """Return cached value or ``default`` if absent, expired, or tag-invalidated."""
        full_key = self._raw_key(key)
        if self._redis is not None:
            try:
                raw = await self._redis.get(full_key)
                if raw is not None:
                    text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
                    env = json.loads(text)
                    if isinstance(env, dict) and await self._envelope_is_fresh(env):
                        return env.get("value")
                    await self._redis.delete(full_key)
                    return default
            except Exception as exc:
                _logger.warning("Cache Redis get failed for %s: %s", key, exc)

        async with self._guard:
            item = self._memory.get(full_key)
            if item is None:
                return default
            env, expires_at = item
            if expires_at <= time.monotonic():
                self._memory.pop(full_key, None)
                return default
            self._memory.move_to_end(full_key)

        if isinstance(env, dict) and await self._envelope_is_fresh(env):
            return env.get("value")
        async with self._guard:
            self._memory.pop(full_key, None)
        return default

    async def set(
        self,
        key: str,
        value: Any,
        *,
        ttl: int | None = None,
        tags: Iterable[str] = (),
    ) -> None:
        """Store JSON-serializable ``value`` under ``key`` with optional TTL & tags."""
        ttl_s = self.default_ttl if ttl is None else max(1, int(ttl))
        tag_list = [str(t) for t in tags if str(t)]
        tag_map = await self._get_tag_epochs(tag_list) if tag_list else {}
        envelope = {"value": value, "tags": tag_map}
        full_key = self._raw_key(key)

        if self._redis is not None:
            try:
                payload = json.dumps(envelope, separators=(",", ":"), default=str)
                await self._redis.set(full_key, payload, ex=ttl_s)
                return
            except Exception as exc:
                _logger.warning("Cache Redis set failed for %s: %s", key, exc)

        async with self._guard:
            self._memory[full_key] = (envelope, time.monotonic() + ttl_s)
            self._memory.move_to_end(full_key)
            while len(self._memory) > self.max_memory_entries:
                self._memory.popitem(last=False)

    async def delete(self, key: str) -> None:
        """Remove a single key from Redis and in-memory storage."""
        full_key = self._raw_key(key)
        if self._redis is not None:
            try:
                await self._redis.delete(full_key)
            except Exception as exc:
                _logger.warning("Cache Redis delete failed for %s: %s", key, exc)
        async with self._guard:
            self._memory.pop(full_key, None)

    async def invalidate_tag(self, *tags: str) -> None:
        """Invalidate every cached key associated with ``tags`` in O(1) time."""
        for tag in tags:
            tag_str = str(tag)
            if not tag_str:
                continue
            if self._redis is not None:
                try:
                    await self._redis.incr(self._tag_epoch_key(tag_str))
                    continue
                except Exception as exc:
                    _logger.warning("Cache Redis tag invalidate failed for %s: %s", tag_str, exc)
            current = int(self._tag_epochs.get(tag_str, "0"))
            self._tag_epochs[tag_str] = str(current + 1)

    async def get_or_set(
        self,
        key: str,
        loader: Callable[[], Awaitable[Any] | Any],
        *,
        ttl: int | None = None,
        tags: Iterable[str] = (),
    ) -> Any:
        """Return cached value or compute once via singleflight lock (anti-stampede)."""
        hit = await self.get(key, default=_MISS)
        if hit is not _MISS:
            return hit

        async with self._lock_for(key):
            hit = await self.get(key, default=_MISS)
            if hit is not _MISS:
                return hit
            loaded = loader()
            if inspect.isawaitable(loaded):
                loaded = await loaded
            await self.set(key, loaded, ttl=ttl, tags=tags)
            return loaded

    async def clear(self) -> None:
        """Clear all in-process cached keys and local tag epochs."""
        async with self._guard:
            self._memory.clear()
            self._tag_epochs.clear()


default_cache = Cache()


def cached(
    *,
    ttl: int = 60,
    key: str | Callable[..., str] | None = None,
    tags: Iterable[str] = (),
    cache: Cache | None = None,
) -> Callable[[Callable[..., Awaitable[Any]]], Callable[..., Awaitable[Any]]]:
    """Decorator caching async function results via ``Cache.get_or_set``."""
    tag_tuple = tuple(str(t) for t in tags)

    def _decorator(fn: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
        target_cache = cache or default_cache

        @functools.wraps(fn)
        async def _wrapper(*args: Any, **kwargs: Any) -> Any:
            if callable(key):
                resolved_key = key(*args, **kwargs)
            elif isinstance(key, str) and key:
                resolved_key = key
            else:
                raw_sig = json.dumps(
                    {"args": args, "kwargs": sorted(kwargs.items())},
                    default=str,
                    separators=(",", ":"),
                )
                resolved_key = f"{fn.__module__}.{fn.__qualname__}:{sha256_hex(raw_sig)[:24]}"

            return await target_cache.get_or_set(
                resolved_key,
                lambda: fn(*args, **kwargs),
                ttl=ttl,
                tags=tag_tuple,
            )

        return _wrapper

    return _decorator


__all__ = ["Cache", "cached", "default_cache"]
