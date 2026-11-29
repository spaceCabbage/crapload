"""Valkey-backed brute-force account lockout with in-memory fallback."""

from __future__ import annotations

import asyncio
import math
import time
from typing import TYPE_CHECKING

from crapload.logging import get_logger
from crapload.utils.crypto import sha256_hex

if TYPE_CHECKING:
    from crapload.redis import RedisClient

_logger = get_logger("auth.lockout")


class AccountLockout:
    """Track failed login attempts per identifier and enforce timed lockouts."""

    def __init__(
        self,
        *,
        max_attempts: int = 5,
        lockout_seconds: int = 900,
        redis_prefix: str = "crapload:lockout:",
    ) -> None:
        self.max_attempts = max(1, int(max_attempts))
        self.lockout_seconds = max(1, int(lockout_seconds))
        self.redis_prefix = redis_prefix
        self._memory_counts: dict[str, tuple[int, float]] = {}
        self._memory_locks: dict[str, float] = {}
        self._lock = asyncio.Lock()

    def _keys(self, identifier: str) -> tuple[str, str]:
        digest = sha256_hex(identifier.strip().lower())
        return (
            f"{self.redis_prefix}fail:{digest}",
            f"{self.redis_prefix}lock:{digest}",
        )

    async def is_locked(
        self,
        identifier: str,
        *,
        redis: RedisClient | None = None,
    ) -> tuple[bool, int]:
        """Return ``(locked, retry_after_seconds)`` for ``identifier``."""
        if not identifier:
            return False, 0
        _fail_key, lock_key = self._keys(identifier)
        if redis is not None:
            try:
                val = await redis.get(lock_key)
                if val is not None:
                    ttl = await redis.ttl(lock_key)
                    return True, max(1, int(ttl) if ttl and ttl > 0 else self.lockout_seconds)
                return False, 0
            except Exception as exc:
                _logger.warning("AccountLockout Redis check failed: %s", exc)

        async with self._lock:
            now = time.monotonic()
            until = self._memory_locks.get(lock_key)
            if until is None:
                return False, 0
            if until <= now:
                self._memory_locks.pop(lock_key, None)
                return False, 0
            return True, max(1, math.ceil(until - now))

    async def record_failure(
        self,
        identifier: str,
        *,
        redis: RedisClient | None = None,
    ) -> tuple[int, bool]:
        """Record a failed login attempt, returning ``(attempt_count, now_locked)``."""
        if not identifier:
            return 0, False
        fail_key, lock_key = self._keys(identifier)
        if redis is not None:
            try:
                count = await redis.incr(fail_key)
                if count == 1:
                    await redis.expire(fail_key, self.lockout_seconds)
                if count >= self.max_attempts:
                    await redis.set(lock_key, "1", ex=self.lockout_seconds)
                    return count, True
                return count, False
            except Exception as exc:
                _logger.warning("AccountLockout Redis record failed: %s", exc)

        async with self._lock:
            now = time.monotonic()
            prev_count, prev_exp = self._memory_counts.get(fail_key, (0, 0.0))
            count = 1 if prev_exp <= now else prev_count + 1
            self._memory_counts[fail_key] = (count, now + self.lockout_seconds)
            if count >= self.max_attempts:
                self._memory_locks[lock_key] = now + self.lockout_seconds
                return count, True
            return count, False

    async def reset(
        self,
        identifier: str,
        *,
        redis: RedisClient | None = None,
    ) -> None:
        """Clear failure counters and lockouts after successful authentication."""
        if not identifier:
            return
        fail_key, lock_key = self._keys(identifier)
        if redis is not None:
            try:
                await redis.delete(fail_key, lock_key)
            except Exception as exc:
                _logger.warning("AccountLockout Redis reset failed: %s", exc)
        async with self._lock:
            self._memory_counts.pop(fail_key, None)
            self._memory_locks.pop(lock_key, None)


default_account_lockout = AccountLockout()

__all__ = ["AccountLockout", "default_account_lockout"]
