"""Scoped rate throttling backed by Redis/Valkey with in-memory fallback."""

from __future__ import annotations

import asyncio
import math
import re
import time
from collections import deque
from typing import TYPE_CHECKING, Any

from crapload.http.exceptions import TooManyRequestsError
from crapload.redis import RateLimitResult

if TYPE_CHECKING:
    from crapload.http.request import Request

_RATE_RE = re.compile(r"^\s*(\d+)\s*/\s*([a-zA-Z]+)\s*$")
_UNIT_SECONDS: dict[str, int] = {
    "s": 1,
    "sec": 1,
    "second": 1,
    "seconds": 1,
    "m": 60,
    "min": 60,
    "minute": 60,
    "minutes": 60,
    "h": 3600,
    "hr": 3600,
    "hour": 3600,
    "hours": 3600,
    "d": 86400,
    "day": 86400,
    "days": 86400,
}


def parse_rate(rate: str) -> tuple[int, int]:
    """Parse a rate expression like ``'5/m'`` or ``'100/hour'`` into ``(limit, seconds)``."""
    match = _RATE_RE.match(rate)
    if not match:
        raise ValueError(f"Invalid rate format: {rate!r}")
    limit = int(match.group(1))
    unit = match.group(2).lower()
    if unit not in _UNIT_SECONDS:
        raise ValueError(f"Unsupported rate unit {unit!r} in {rate!r}")
    return limit, _UNIT_SECONDS[unit]


class InMemoryThrottleStore:
    """Process-local sliding-window rate-limit store used when Redis is unavailable."""

    def __init__(self) -> None:
        self._buckets: dict[str, deque[float]] = {}
        self._lock = asyncio.Lock()

    async def check(self, key: str, limit: int, window_seconds: int) -> RateLimitResult:
        """Record a hit for ``key`` and return a ``RateLimitResult``."""
        if limit < 0:
            raise ValueError("limit must be >= 0")
        if window_seconds <= 0:
            raise ValueError("window_seconds must be > 0")

        now = time.monotonic()
        cutoff = now - window_seconds
        async with self._lock:
            bucket = self._buckets.setdefault(key, deque())
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()

            if len(bucket) < limit:
                bucket.append(now)
                remaining = max(0, limit - len(bucket))
                reset_after = float(window_seconds)
                return RateLimitResult(
                    allowed=True,
                    remaining=remaining,
                    reset_after=reset_after,
                    limit=limit,
                )

            reset_after = (
                max(1.0, (bucket[0] + window_seconds) - now) if bucket else float(window_seconds)
            )
            return RateLimitResult(
                allowed=False,
                remaining=0,
                reset_after=reset_after,
                limit=limit,
            )

    async def clear(self) -> None:
        """Reset all stored throttle buckets."""
        async with self._lock:
            self._buckets.clear()


_default_memory_store = InMemoryThrottleStore()


class ScopedRateThrottle:
    """Configurable per-scope sliding-window rate limiter."""

    scope: str = "anon"
    rate: str | None = None

    def __init__(
        self,
        *,
        scope: str | None = None,
        rate: str | None = None,
        store: InMemoryThrottleStore | None = None,
    ) -> None:
        if scope is not None:
            self.scope = scope
        if rate is not None:
            self.rate = rate
        self._store = store or _default_memory_store

    def should_throttle(self, request: Request, view: Any) -> bool:
        """Return True if this throttle applies to the current request."""
        return True

    def get_rate(self, request: Request) -> str | None:
        """Resolve the rate string from instance override or ``Settings.throttle_rates``."""
        if self.rate is not None:
            return self.rate
        if request.app is not None:
            return request.app.settings.throttle_rates.get(self.scope)
        return None

    def get_cache_key(self, request: Request, view: Any) -> str:
        """Build a stable throttle bucket key per authenticated user or client IP."""
        user_pk = getattr(request.user, "pk", None)
        if user_pk is not None:
            ident = f"user:{user_pk}"
        else:
            num_proxies = request.app.settings.num_proxies if request.app is not None else 1
            ident = f"ip:{request.client_ip(num_proxies) or 'unknown'}"
        return f"throttle:{self.scope}:{ident}"

    async def check_throttle(self, request: Request, view: Any) -> None:
        """Check rate limit for ``request``, raising ``TooManyRequestsError`` when exceeded."""
        if not self.should_throttle(request, view):
            return
        rate_str = self.get_rate(request)
        if not rate_str:
            return
        limit, window_seconds = parse_rate(rate_str)
        key = self.get_cache_key(request, view)

        result: RateLimitResult | None = None
        redis_client = request.app.redis if request.app is not None else None
        if redis_client is not None:
            try:
                result = await redis_client.rate_limit(key, limit, window_seconds)
            except Exception:
                result = None

        if result is None:
            result = await self._store.check(key, limit, window_seconds)

        if not result.allowed:
            retry_after = max(1, math.ceil(result.reset_after))
            raise TooManyRequestsError(
                f"Rate limit exceeded for scope '{self.scope}'",
                retry_after=retry_after,
            )


class AnonRateThrottle(ScopedRateThrottle):
    """Throttle anonymous (unauthenticated) requests."""

    scope = "anon"

    def should_throttle(self, request: Request, view: Any) -> bool:
        return request.user is None


class UserRateThrottle(ScopedRateThrottle):
    """Throttle authenticated user requests."""

    scope = "user"

    def should_throttle(self, request: Request, view: Any) -> bool:
        return request.user is not None


class LoginRateThrottle(ScopedRateThrottle):
    """Throttle login attempts."""

    scope = "login"


class RegisterRateThrottle(ScopedRateThrottle):
    """Throttle account registration attempts."""

    scope = "register"


class PasswordResetRateThrottle(ScopedRateThrottle):
    """Throttle password reset attempts."""

    scope = "password_reset"


__all__ = [
    "AnonRateThrottle",
    "InMemoryThrottleStore",
    "LoginRateThrottle",
    "PasswordResetRateThrottle",
    "RegisterRateThrottle",
    "ScopedRateThrottle",
    "UserRateThrottle",
    "parse_rate",
]
