"""Valkey/Redis-cached feature flag evaluation and runtime settings service."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from crapload.auth.sessions import _resolve_default_db_or_none
from crapload.flags.models import FeatureFlag, RuntimeSetting
from crapload.logging import get_logger
from crapload.utils.crypto import sha256_hex

if TYPE_CHECKING:
    from crapload.db.pool import DatabasePool
    from crapload.redis import RedisClient

_logger = get_logger("flags")


def _extract_user_id(user: Any) -> str | None:
    if user is None:
        return None
    if isinstance(user, str):
        return user or None
    pk = getattr(user, "pk", None)
    if pk is not None:
        return str(pk)
    uid = getattr(user, "id", None)
    return str(uid) if uid is not None else None


def _rollout_bucket(key: str, user_id: str) -> int:
    digest = sha256_hex(f"{key}:{user_id}")
    return int(digest[:8], 16) % 100


def _evaluate_flag_dict(
    flag_data: dict[str, Any],
    *,
    key: str,
    user: Any,
) -> bool:
    if not bool(flag_data.get("enabled", False)):
        return False

    rules = flag_data.get("rules") or {}
    user_id = _extract_user_id(user)

    if isinstance(rules, dict) and rules:
        allow_ids = rules.get("user_ids")
        if (
            isinstance(allow_ids, list)
            and user_id is not None
            and user_id in {str(x) for x in allow_ids}
        ):
            return True

        allow_emails = rules.get("emails")
        user_email = str(getattr(user, "email", "") or "").strip().lower()
        if (
            isinstance(allow_emails, list)
            and user_email
            and user_email in {str(e).strip().lower() for e in allow_emails}
        ):
            return True

        if rules.get("superuser_only") and not bool(getattr(user, "is_superuser", False)):
            return False
        if rules.get("staff_only") and not (
            bool(getattr(user, "is_staff", False)) or bool(getattr(user, "is_superuser", False))
        ):
            return False

    raw_pct = flag_data.get("rollout_percent", 100)
    pct = max(0, min(100, int(100 if raw_pct is None else raw_pct)))
    if pct >= 100:
        return True
    if pct <= 0:
        return False
    if user_id is None:
        return False
    return _rollout_bucket(key, user_id) < pct


class FlagService:
    """Feature flag & runtime setting service backed by PostgreSQL + Valkey/Redis cache."""

    def __init__(
        self,
        *,
        db: DatabasePool | None = None,
        redis: RedisClient | None = None,
        cache_ttl: int = 60,
        prefix: str = "crapload:flags:",
    ) -> None:
        self.db = db
        self.redis = redis
        self.cache_ttl = max(1, int(cache_ttl))
        self.prefix = prefix

    def _cache_key(self, key: str) -> str:
        return f"{self.prefix}{key}"

    def _setting_cache_key(self, key: str) -> str:
        return f"{self.prefix}setting:{key}"

    def _flag_to_cache(self, flag: FeatureFlag) -> dict[str, Any]:
        return {
            "key": flag.key,
            "enabled": bool(flag.enabled),
            "description": flag.description,
            "rollout_percent": int(flag.rollout_percent),
            "rules": dict(flag.rules or {}),
        }

    async def _cache_get(self, cache_key: str) -> dict[str, Any] | None:
        if self.redis is None:
            return None
        try:
            raw = await self.redis.get(cache_key)
        except Exception as exc:
            _logger.warning("Flag cache read failed: %s", exc)
            return None
        if not raw:
            return None
        text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
        try:
            parsed = json.loads(text)
            return parsed if isinstance(parsed, dict) else None
        except json.JSONDecodeError:
            return None

    async def _cache_set(self, cache_key: str, payload: dict[str, Any]) -> None:
        if self.redis is None:
            return
        try:
            await self.redis.set(
                cache_key,
                json.dumps(payload, separators=(",", ":")),
                ex=self.cache_ttl,
            )
        except Exception as exc:
            _logger.warning("Flag cache write failed: %s", exc)

    async def is_enabled(
        self,
        key: str,
        user: Any = None,
        default: bool = False,
        *,
        db: DatabasePool | None = None,
    ) -> bool:
        """Evaluate whether feature flag ``key`` is enabled for ``user``."""
        cached = await self._cache_get(self._cache_key(key))
        if cached is not None:
            if cached.get("_missing"):
                return default
            return _evaluate_flag_dict(cached, key=key, user=user)

        pool = _resolve_default_db_or_none(db if db is not None else self.db)
        if pool is None:
            return default

        flag = await FeatureFlag.objects.filter(key=key).first(db=pool)
        if flag is None:
            await self._cache_set(self._cache_key(key), {"_missing": True})
            return default

        payload = self._flag_to_cache(flag)
        await self._cache_set(self._cache_key(key), payload)
        return _evaluate_flag_dict(payload, key=key, user=user)

    async def set_flag(
        self,
        key: str,
        enabled: bool,
        *,
        description: str = "",
        rollout_percent: int = 100,
        rules: dict[str, Any] | None = None,
        db: DatabasePool | None = None,
    ) -> FeatureFlag:
        """Create or update a ``FeatureFlag`` and refresh its Valkey/Redis cache entry."""
        pool = _resolve_default_db_or_none(db if db is not None else self.db)
        if pool is None:
            raise RuntimeError("No database pool configured for FlagService.set_flag()")

        existing = await FeatureFlag.objects.filter(key=key).first(db=pool)
        if existing is None:
            flag = await FeatureFlag.objects.create(
                db=pool,
                key=key,
                enabled=bool(enabled),
                description=description,
                rollout_percent=int(rollout_percent),
                rules=dict(rules or {}),
            )
        else:
            existing.enabled = bool(enabled)
            if description:
                existing.description = description
            existing.rollout_percent = int(rollout_percent)
            if rules is not None:
                existing.rules = dict(rules)
            flag = await existing.save(db=pool, force_update=True)

        await self._cache_set(self._cache_key(key), self._flag_to_cache(flag))
        return flag

    async def all_flags(self, *, db: DatabasePool | None = None) -> list[FeatureFlag]:
        """Return all persisted ``FeatureFlag`` definitions ordered by key."""
        pool = _resolve_default_db_or_none(db if db is not None else self.db)
        if pool is None:
            return []
        return await FeatureFlag.objects.order_by("key").all(db=pool)

    async def get_setting(
        self,
        key: str,
        default: Any = None,
        *,
        db: DatabasePool | None = None,
    ) -> Any:
        """Fetch a dynamic ``RuntimeSetting`` value with Valkey/Redis caching."""
        cached = await self._cache_get(self._setting_cache_key(key))
        if cached is not None:
            if cached.get("_missing"):
                return default
            return cached.get("value", default)

        pool = _resolve_default_db_or_none(db if db is not None else self.db)
        if pool is None:
            return default

        setting = await RuntimeSetting.objects.filter(key=key).first(db=pool)
        if setting is None:
            await self._cache_set(self._setting_cache_key(key), {"_missing": True})
            return default

        await self._cache_set(self._setting_cache_key(key), {"value": setting.value})
        return setting.value

    async def set_setting(
        self,
        key: str,
        value: Any,
        *,
        description: str = "",
        is_secret: bool = False,
        db: DatabasePool | None = None,
    ) -> RuntimeSetting:
        """Create or update a ``RuntimeSetting`` and refresh its Valkey/Redis cache entry."""
        pool = _resolve_default_db_or_none(db if db is not None else self.db)
        if pool is None:
            raise RuntimeError("No database pool configured for FlagService.set_setting()")

        existing = await RuntimeSetting.objects.filter(key=key).first(db=pool)
        if existing is None:
            setting = await RuntimeSetting.objects.create(
                db=pool,
                key=key,
                value=value,
                description=description,
                is_secret=bool(is_secret),
            )
        else:
            existing.value = value
            if description:
                existing.description = description
            existing.is_secret = bool(is_secret)
            setting = await existing.save(db=pool, force_update=True)

        await self._cache_set(self._setting_cache_key(key), {"value": setting.value})
        return setting


__all__ = ["FlagService"]
