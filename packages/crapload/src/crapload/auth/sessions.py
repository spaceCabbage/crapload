"""Session management, Personal Access Token authentication, and AuthMiddleware."""

from __future__ import annotations

import contextlib
import json
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from crapload.auth.models import PersonalAccessToken, Session, _ensure_utc
from crapload.orm.fields import utc_now
from crapload.rbac.models import User
from crapload.utils.crypto import generate_token, sha256_hex

if TYPE_CHECKING:
    from crapload.config import Settings
    from crapload.db.pool import DatabasePool
    from crapload.http.middleware import CallNext
    from crapload.http.request import Request
    from crapload.http.response import Response
    from crapload.redis import RedisClient

SESSION_COOKIE_NAME = "crapload_session"
SESSION_REDIS_PREFIX = "crapload:session:"
PAT_PREFIX = "pat_"


def serialize_user(user: User) -> dict[str, Any]:
    """Return a safe public dictionary representation of ``User`` (never password_hash)."""
    return {
        "id": user.pk,
        "email": user.email,
        "first_name": user.first_name,
        "last_name": user.last_name,
        "full_name": user.full_name,
        "is_active": bool(user.is_active),
        "is_staff": bool(user.is_staff),
        "is_superuser": bool(user.is_superuser),
        "email_verified_at": user.email_verified_at.isoformat() if user.email_verified_at else None,
        "last_login": user.last_login.isoformat() if user.last_login else None,
    }


def _parse_dt(raw: Any) -> datetime | None:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return _ensure_utc(raw)
    if isinstance(raw, str) and raw:
        with contextlib.suppress(ValueError):
            return _ensure_utc(datetime.fromisoformat(raw))
    return None


def _resolve_default_db_or_none(db: DatabasePool | None) -> DatabasePool | None:
    if db is not None:
        return db
    from crapload.orm.queryset import get_default_db

    try:
        return get_default_db()
    except RuntimeError:
        return None


class SessionManager:
    """Manage DB-backed, Redis-cached opaque sessions and Personal Access Tokens."""

    def __init__(
        self,
        *,
        cookie_name: str = SESSION_COOKIE_NAME,
        redis_prefix: str = SESSION_REDIS_PREFIX,
        default_ttl_seconds: int = 60 * 60 * 24 * 7,
    ) -> None:
        self.cookie_name = cookie_name
        self.redis_prefix = redis_prefix
        self.default_ttl_seconds = int(default_ttl_seconds)

    def _cache_key(self, token_hash: str) -> str:
        return f"{self.redis_prefix}{token_hash}"

    def _ttl_for(self, settings: Settings | None, ttl_seconds: int | None) -> int:
        if ttl_seconds is not None:
            return max(1, int(ttl_seconds))
        if settings is not None:
            return max(1, int(settings.session_ttl_seconds))
        return self.default_ttl_seconds

    async def _cache_session(
        self,
        session: Session,
        user: User,
        redis: RedisClient | None,
    ) -> None:
        if redis is None:
            return
        now = utc_now()
        exp = _ensure_utc(session.expires_at)
        remaining = int((exp - now).total_seconds())
        if remaining <= 0:
            return
        payload = {
            "session": {
                "id": session.pk,
                "user_id": user.pk,
                "token_hash": session.token_hash,
                "csrf_secret": session.csrf_secret,
                "ip_address": session.ip_address,
                "user_agent": session.user_agent,
                "expires_at": exp.isoformat(),
                "revoked_at": session.revoked_at.isoformat() if session.revoked_at else None,
                "last_seen_at": (
                    session.last_seen_at.isoformat() if session.last_seen_at else None
                ),
                "created_at": session.created_at.isoformat() if session.created_at else None,
                "updated_at": session.updated_at.isoformat() if session.updated_at else None,
            },
            "user": {
                "id": user.pk,
                "email": user.email,
                "first_name": user.first_name,
                "last_name": user.last_name,
                "password_hash": "",
                "is_active": bool(user.is_active),
                "is_staff": bool(user.is_staff),
                "is_superuser": bool(user.is_superuser),
                "last_login": user.last_login.isoformat() if user.last_login else None,
                "email_verified_at": (
                    user.email_verified_at.isoformat() if user.email_verified_at else None
                ),
                "created_at": user.created_at.isoformat() if user.created_at else None,
                "updated_at": user.updated_at.isoformat() if user.updated_at else None,
            },
            "perms": sorted(getattr(user, "_perm_cache", set())),
            "groups": sorted(getattr(user, "_group_cache", set())),
        }
        with contextlib.suppress(Exception):
            await redis.set(
                self._cache_key(session.token_hash),
                json.dumps(payload, separators=(",", ":")),
                ex=remaining,
            )

    async def _evict_cache(self, token_hash: str, redis: RedisClient | None) -> None:
        if redis is None or not token_hash:
            return
        with contextlib.suppress(Exception):
            await redis.delete(self._cache_key(token_hash))

    async def _load_cached_session(
        self,
        token_hash: str,
        redis: RedisClient | None,
    ) -> tuple[User, Session] | None:
        if redis is None:
            return None
        try:
            raw = await redis.get(self._cache_key(token_hash))
        except Exception:
            return None
        if raw is None:
            return None
        try:
            text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
            data = json.loads(text)
        except (ValueError, UnicodeDecodeError):
            return None
        if not isinstance(data, dict):
            return None

        sess_raw = data.get("session")
        user_raw = data.get("user")
        if not isinstance(sess_raw, dict) or not isinstance(user_raw, dict):
            return None

        sess_row = dict(sess_raw)
        sess_row["expires_at"] = _parse_dt(sess_row.get("expires_at"))
        sess_row["revoked_at"] = _parse_dt(sess_row.get("revoked_at"))
        sess_row["last_seen_at"] = _parse_dt(sess_row.get("last_seen_at"))
        sess_row["created_at"] = _parse_dt(sess_row.get("created_at"))
        sess_row["updated_at"] = _parse_dt(sess_row.get("updated_at"))

        user_row = dict(user_raw)
        user_row["last_login"] = _parse_dt(user_row.get("last_login"))
        user_row["email_verified_at"] = _parse_dt(user_row.get("email_verified_at"))
        user_row["created_at"] = _parse_dt(user_row.get("created_at"))
        user_row["updated_at"] = _parse_dt(user_row.get("updated_at"))

        session = Session._from_row(sess_row)
        user = User._from_row(user_row)
        user._perm_cache = set(data.get("perms") or ())
        user._group_cache = set(data.get("groups") or ())
        session._related_cache["user"] = user

        if not session.is_active() or not user.is_active:
            return None
        return user, session

    async def _load_user_rbac(self, user: User, db: DatabasePool | None) -> None:
        if db is None or not user.pk:
            return
        with contextlib.suppress(Exception):
            await user.load_permissions(db=db)
        with contextlib.suppress(Exception):
            await user.load_groups(db=db)

    async def create_session(
        self,
        user: User,
        *,
        request: Request | None = None,
        db: DatabasePool | None = None,
        redis: RedisClient | None = None,
        settings: Settings | None = None,
        ttl_seconds: int | None = None,
    ) -> tuple[Session, str]:
        """Create and persist a new opaque session for ``user``, returning ``(Session, raw_token)``."""
        resolved_settings = settings or (
            request.app.settings if request is not None and request.app is not None else None
        )
        ttl = self._ttl_for(resolved_settings, ttl_seconds)
        raw_token = generate_token(32)
        token_hash = sha256_hex(raw_token)
        csrf_secret = generate_token(24)

        ip_address = ""
        user_agent = ""
        if request is not None:
            num_proxies = resolved_settings.num_proxies if resolved_settings is not None else 1
            ip_address = request.client_ip(num_proxies)[:64]
            user_agent = request.headers.get("user-agent", "")[:512]

        now = utc_now()
        expires_at = now + timedelta(seconds=ttl)

        pool = _resolve_default_db_or_none(
            db or (request.app.db if request is not None and request.app is not None else None)
        )
        if pool is not None:
            session = await Session.objects.create(
                db=pool,
                user=user,
                token_hash=token_hash,
                csrf_secret=csrf_secret,
                ip_address=ip_address,
                user_agent=user_agent,
                expires_at=expires_at,
                last_seen_at=now,
            )
            await self._load_user_rbac(user, pool)
        else:
            session = Session(
                user=user,
                token_hash=token_hash,
                csrf_secret=csrf_secret,
                ip_address=ip_address,
                user_agent=user_agent,
                expires_at=expires_at,
                last_seen_at=now,
            )
            session.created_at = now
            session.updated_at = now

        resolved_redis = redis or (
            request.app.redis if request is not None and request.app is not None else None
        )
        await self._cache_session(session, user, resolved_redis)
        return session, raw_token

    def set_session_cookie(
        self,
        response: Response,
        raw_token: str,
        *,
        settings: Settings | None = None,
        max_age: int | None = None,
    ) -> None:
        """Attach the hardened ``HttpOnly`` session cookie to ``response``."""
        env = settings.environment if settings is not None else "development"
        ttl = self._ttl_for(settings, max_age)
        response.set_cookie(
            self.cookie_name,
            raw_token,
            max_age=ttl,
            path="/",
            secure=(env != "development"),
            httponly=True,
            samesite="lax",
        )

    def clear_session_cookie(
        self,
        response: Response,
        *,
        settings: Settings | None = None,
    ) -> None:
        """Expire the session cookie on ``response``."""
        env = settings.environment if settings is not None else "development"
        response.delete_cookie(
            self.cookie_name,
            path="/",
            secure=(env != "development"),
            httponly=True,
            samesite="lax",
        )

    async def revoke_session(
        self,
        session: Session,
        db: DatabasePool | None = None,
        redis: RedisClient | None = None,
    ) -> None:
        """Revoke a single session in the database and evict it from Redis."""
        now = utc_now()
        session.revoked_at = now
        pool = _resolve_default_db_or_none(db)
        if pool is not None and session.pk:
            await Session.objects.filter(id=session.pk).update(db=pool, revoked_at=now)
        await self._evict_cache(session.token_hash, redis)

    async def revoke_all_user_sessions(
        self,
        user: User | str,
        db: DatabasePool | None = None,
        redis: RedisClient | None = None,
    ) -> int:
        """Revoke all active sessions belonging to ``user``."""
        user_id = user.pk if isinstance(user, User) else str(user)
        pool = _resolve_default_db_or_none(db)
        if pool is None:
            return 0
        sessions = await Session.objects.filter(user=user_id, revoked_at__isnull=True).all(db=pool)
        if not sessions:
            return 0
        for sess in sessions:
            await self._evict_cache(sess.token_hash, redis)
        now = utc_now()
        return await Session.objects.filter(user=user_id, revoked_at__isnull=True).update(
            db=pool, revoked_at=now
        )

    async def rotate_session(
        self,
        session: Session,
        db: DatabasePool | None = None,
        redis: RedisClient | None = None,
        *,
        request: Request | None = None,
        settings: Settings | None = None,
        ttl_seconds: int | None = None,
    ) -> tuple[Session, str]:
        """Revoke ``session`` and issue a fresh rotated session for the same user."""
        pool = _resolve_default_db_or_none(db)
        user: User | None = session.user
        if user is None and pool is not None and session.user_id:
            user = await User.objects.filter(id=session.user_id).first(db=pool)
        if user is None:
            raise ValueError("Cannot rotate session without an associated user")

        await self.revoke_session(session, db=pool, redis=redis)
        return await self.create_session(
            user,
            request=request,
            db=pool,
            redis=redis,
            settings=settings,
            ttl_seconds=ttl_seconds,
        )

    async def create_personal_access_token(
        self,
        user: User,
        name: str,
        *,
        scopes: list[str] | None = None,
        expires_at: datetime | None = None,
        db: DatabasePool | None = None,
    ) -> tuple[PersonalAccessToken, str]:
        """Create a new ``pat_...`` personal access token, returning ``(record, plaintext)``."""
        raw_token = f"{PAT_PREFIX}{generate_token(32)}"
        token_hash = sha256_hex(raw_token)
        prefix = raw_token[:8]
        pool = _resolve_default_db_or_none(db)
        if pool is None:
            raise RuntimeError("Database pool is required to create PersonalAccessToken")
        pat = await PersonalAccessToken.objects.create(
            db=pool,
            user=user,
            name=name,
            prefix=prefix,
            token_hash=token_hash,
            scopes=list(scopes or []),
            expires_at=expires_at,
        )
        return pat, raw_token

    async def authenticate_cookie(
        self,
        request: Request,
        db: DatabasePool | None = None,
        redis: RedisClient | None = None,
    ) -> tuple[User, Session] | None:
        """Authenticate ``request`` from the session cookie using Redis cache and/or DB."""
        raw_token = request.get_cookie(self.cookie_name)
        if not raw_token:
            return None

        token_hash = sha256_hex(raw_token)
        resolved_redis = (
            redis if redis is not None else (request.app.redis if request.app else None)
        )
        cached = await self._load_cached_session(token_hash, resolved_redis)
        if cached is not None:
            return cached

        pool = db if db is not None else (request.app.db if request.app else None)
        if pool is None:
            return None

        session = (
            await Session.objects.filter(token_hash=token_hash, revoked_at__isnull=True)
            .select_related("user")
            .first(db=pool)
        )
        if session is None or not session.is_active():
            return None

        user = session.user
        if user is None and session.user_id:
            user = await User.objects.filter(id=session.user_id).first(db=pool)
        if user is None or not user.is_active:
            return None

        await self._load_user_rbac(user, pool)

        now = utc_now()
        if session.last_seen_at is None or (
            now - _ensure_utc(session.last_seen_at) > timedelta(seconds=60)
        ):
            session.last_seen_at = now
            with contextlib.suppress(Exception):
                await Session.objects.filter(id=session.pk).update(db=pool, last_seen_at=now)

        await self._cache_session(session, user, resolved_redis)
        return user, session

    async def authenticate_bearer(
        self,
        request: Request,
        db: DatabasePool | None = None,
        redis: RedisClient | None = None,
    ) -> tuple[User, PersonalAccessToken] | None:
        """Authenticate ``request`` from a ``Bearer pat_...`` Personal Access Token."""
        raw_token = request.bearer_token
        if not raw_token or not raw_token.startswith(PAT_PREFIX):
            return None

        pool = db if db is not None else (request.app.db if request.app else None)
        if pool is None:
            return None

        token_hash = sha256_hex(raw_token)
        pat = (
            await PersonalAccessToken.objects.filter(token_hash=token_hash, revoked_at__isnull=True)
            .select_related("user")
            .first(db=pool)
        )
        if pat is None or not pat.is_active():
            return None

        user = pat.user
        if user is None and pat.user_id:
            user = await User.objects.filter(id=pat.user_id).first(db=pool)
        if user is None or not user.is_active:
            return None

        await self._load_user_rbac(user, pool)

        now = utc_now()
        pat.last_used_at = now
        with contextlib.suppress(Exception):
            await PersonalAccessToken.objects.filter(id=pat.pk).update(db=pool, last_used_at=now)

        return user, pat


class AuthMiddleware:
    """Populate ``request.user`` and ``request.session`` from Bearer PAT or session cookie."""

    def __init__(self, session_manager: SessionManager | None = None) -> None:
        self.session_manager = session_manager or SessionManager()

    async def __call__(self, request: Request, call_next: CallNext) -> Response:
        if request.user is None:
            db = request.app.db if request.app is not None else None
            redis = request.app.redis if request.app is not None else None

            if request.bearer_token is not None:
                bearer_auth = await self.session_manager.authenticate_bearer(
                    request, db=db, redis=redis
                )
                if bearer_auth is not None:
                    user, pat = bearer_auth
                    request.user = user
                    request.state["auth_token"] = pat
                    request.state["auth_method"] = "bearer"
            else:
                cookie_auth = await self.session_manager.authenticate_cookie(
                    request, db=db, redis=redis
                )
                if cookie_auth is not None:
                    user, session = cookie_auth
                    request.user = user
                    request.session = session
                    request.state["auth_method"] = "session"

        return await call_next(request)


__all__ = [
    "AuthMiddleware",
    "PAT_PREFIX",
    "SESSION_COOKIE_NAME",
    "SESSION_REDIS_PREFIX",
    "SessionManager",
    "serialize_user",
]
