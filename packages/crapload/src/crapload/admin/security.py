"""Admin Control Plane IP/RBAC security guards, audit helper, and impersonation."""

from __future__ import annotations

import contextlib
import importlib
import inspect
import ipaddress
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from crapload.auth.sessions import SessionManager, _resolve_default_db_or_none, serialize_user
from crapload.cbv.permissions import BasePermission
from crapload.config import Settings
from crapload.http.exceptions import (
    BadRequestError,
    ForbiddenError,
    ServiceUnavailableError,
    UnauthorizedError,
)
from crapload.http.response import JSONResponse, Response
from crapload.logging import get_logger
from crapload.orm.fields import utc_now
from crapload.rbac.models import User
from crapload.utils.crypto import SignatureError, sign_value, unsign_value

if TYPE_CHECKING:
    from crapload.auth.models import Session
    from crapload.db.pool import DatabasePool
    from crapload.http.middleware import CallNext
    from crapload.http.request import Request
    from crapload.redis import RedisClient

IMPERSONATOR_COOKIE_NAME = "crapload_impersonator"
_IMPERSONATOR_SALT = "crapload.admin.impersonator"
_DEV_FALLBACK_SECRET = "crapload-insecure-dev-key-change-me"

_logger = get_logger("admin.security")


def _resolve_settings(request: Request | None) -> Settings:
    app = getattr(request, "app", None) if request is not None else None
    settings = getattr(app, "settings", None) if app is not None else None
    return settings if isinstance(settings, Settings) else Settings()


def _resolve_secret(request: Request | None) -> str:
    app = getattr(request, "app", None) if request is not None else None
    settings = getattr(app, "settings", None) if app is not None else None
    if settings is not None and getattr(settings, "secret_key", ""):
        return str(settings.secret_key)
    return _DEV_FALLBACK_SECRET


def _resolve_db(request: Request | None, db: DatabasePool | None = None) -> DatabasePool | None:
    if db is not None:
        return db
    app = getattr(request, "app", None) if request is not None else None
    app_db = getattr(app, "db", None) if app is not None else None
    return _resolve_default_db_or_none(app_db)


def _resolve_redis(request: Request | None, redis: RedisClient | None = None) -> RedisClient | None:
    if redis is not None:
        return redis
    app = getattr(request, "app", None) if request is not None else None
    return getattr(app, "redis", None) if app is not None else None


def get_impersonator_id(
    request: Request,
    *,
    max_age: int | None = None,
) -> str | None:
    """Return the verified original superuser ID if this request is impersonating."""
    cached = request.state.get("impersonator_id")
    if isinstance(cached, str) and cached:
        return cached

    raw = request.get_cookie(IMPERSONATOR_COOKIE_NAME)
    if not raw:
        return None

    settings = _resolve_settings(request)
    ttl = max_age if max_age is not None else int(getattr(settings, "session_ttl_seconds", 604800))
    secret = _resolve_secret(request)
    try:
        admin_id = unsign_value(raw, secret, salt=_IMPERSONATOR_SALT, max_age=ttl)
    except SignatureError:
        return None
    if admin_id:
        request.state["impersonator_id"] = admin_id
        return admin_id
    return None


class AdminAccessGuard:
    """Enforces ``ADMIN_ALLOWED_IPS`` CIDR allowlist and active staff/superuser RBAC."""

    def __init__(
        self,
        *,
        required_perm: str | None = None,
        allowed_ips: Sequence[str] | None = None,
    ) -> None:
        self.required_perm = required_perm
        self.allowed_ips = list(allowed_ips) if allowed_ips is not None else None

    def check_ip(self, request: Request, *, settings: Settings | None = None) -> None:
        """Verify client IP against ``settings.admin_allowed_ips`` when non-empty."""
        resolved_settings = settings or _resolve_settings(request)
        allowlist = (
            self.allowed_ips
            if self.allowed_ips is not None
            else list(getattr(resolved_settings, "admin_allowed_ips", ()) or ())
        )
        if not allowlist:
            return

        num_proxies = int(getattr(resolved_settings, "num_proxies", 1))
        raw_ip = request.client_ip(num_proxies).strip()
        if not raw_ip:
            raise ForbiddenError("Admin access denied for client IP", code="admin_ip_denied")

        try:
            client_addr = ipaddress.ip_address(raw_ip)
        except ValueError as exc:
            raise ForbiddenError(
                "Admin access denied for client IP", code="admin_ip_denied"
            ) from exc

        for entry in allowlist:
            cleaned = str(entry).strip()
            if not cleaned:
                continue
            try:
                network = ipaddress.ip_network(cleaned, strict=False)
            except ValueError:
                continue
            if client_addr in network:
                return

        raise ForbiddenError("Admin access denied for client IP", code="admin_ip_denied")

    async def check_user(
        self,
        request: Request,
        *,
        required_perm: str | None = None,
    ) -> Any:
        """Require active authenticated superuser or authorized staff member."""
        user = getattr(request, "user", None)
        if user is None:
            raise UnauthorizedError(
                "Authentication required for admin access",
                code="admin_auth_required",
            )

        if not bool(getattr(user, "is_active", True)):
            raise ForbiddenError("Account is inactive", code="admin_inactive_user")

        if bool(getattr(user, "is_superuser", False)):
            return user

        if not bool(getattr(user, "is_staff", False)):
            raise ForbiddenError(
                "Staff privileges required for admin access",
                code="admin_staff_required",
            )

        perm = required_perm if required_perm is not None else self.required_perm
        if perm:
            checker = getattr(user, "has_perm", None)
            if not callable(checker):
                raise ForbiddenError(
                    f"Missing required admin permission: {perm}",
                    code="admin_permission_denied",
                )
            allowed = checker(perm)
            if inspect.isawaitable(allowed):
                allowed = await allowed
            if not allowed:
                raise ForbiddenError(
                    f"Missing required admin permission: {perm}",
                    code="admin_permission_denied",
                )

        return user

    async def authorize(
        self,
        request: Request,
        *,
        required_perm: str | None = None,
    ) -> Any:
        """Run IP allowlist verification followed by staff/superuser RBAC checks."""
        self.check_ip(request)
        return await self.check_user(request, required_perm=required_perm)


class IsAdminControlPlaneAccess(BasePermission):
    """DRF/LiveView-compatible permission enforcing the strict Admin Control Plane guard."""

    def __init__(
        self,
        required_perm: str | None = None,
        *,
        allowed_ips: Sequence[str] | None = None,
    ) -> None:
        self.required_perm = required_perm
        self.guard = AdminAccessGuard(required_perm=required_perm, allowed_ips=allowed_ips)

    async def has_permission(self, request: Request, view: Any) -> bool:
        perm = self.required_perm
        if perm is None and view is not None:
            perm = getattr(view, "required_perm", None)
        await self.guard.authorize(request, required_perm=perm)
        return True


class AdminSecurityMiddleware:
    """ASGI middleware enforcing ``AdminAccessGuard`` across ``/admin`` routes."""

    def __init__(
        self,
        *,
        prefix: str = "/admin",
        required_perm: str | None = None,
        guard: AdminAccessGuard | None = None,
    ) -> None:
        cleaned = prefix.strip("/")
        self.prefix = f"/{cleaned}" if cleaned else ""
        self.required_perm = required_perm
        self.guard = guard or AdminAccessGuard(required_perm=required_perm)

    def _matches_prefix(self, path: str) -> bool:
        if not self.prefix:
            return True
        return path == self.prefix or path.startswith(f"{self.prefix}/")

    async def __call__(self, request: Request, call_next: CallNext) -> Response:
        if self._matches_prefix(request.path):
            await self.guard.authorize(request, required_perm=self.required_perm)
        return await call_next(request)


async def record_admin_audit(
    request: Request | None,
    action: str,
    target_type: str = "",
    target_id: str = "",
    metadata: dict[str, Any] | None = None,
) -> Any:
    """Write an ``AuditLog`` entry safely when ``crapload.audit`` + DB are available."""
    user = getattr(request, "user", None) if request is not None else None
    actor_id = str(getattr(user, "pk", "") or "")
    actor_email = str(getattr(user, "email", "") or "")
    settings = _resolve_settings(request)
    ip_address = request.client_ip(settings.num_proxies) if request is not None else ""
    user_agent = request.headers.get("user-agent", "")[:512] if request is not None else ""
    request_id = request.request_id if request is not None else "-"
    impersonator_id = get_impersonator_id(request) if request is not None else None

    merged_meta: dict[str, Any] = dict(metadata or {})
    if impersonator_id:
        merged_meta.setdefault("impersonator_id", impersonator_id)
    if actor_email:
        merged_meta.setdefault("actor_email", actor_email)
    if request_id and request_id != "-":
        merged_meta.setdefault("request_id", request_id)

    severity = str(merged_meta.get("severity", "info")).lower()
    log_extra = {
        "action": action,
        "actor_id": actor_id,
        "target_type": target_type,
        "target_id": target_id,
        "ip": ip_address,
        "impersonator_id": impersonator_id,
    }
    if severity in {"high", "critical", "warning"}:
        _logger.warning("Admin audit event: %s", action, extra=log_extra)
    else:
        _logger.info("Admin audit event: %s", action, extra=log_extra)

    db = _resolve_db(request)
    if db is None:
        return None

    audit_mod = None
    audit_models = None
    with contextlib.suppress(ImportError):
        audit_mod = importlib.import_module("crapload.audit")
    with contextlib.suppress(ImportError):
        audit_models = importlib.import_module("crapload.audit.models")

    if audit_mod is None and audit_models is None:
        return None

    try:
        for fn_name in ("record_audit", "log_audit"):
            helper = getattr(audit_mod, fn_name, None) if audit_mod is not None else None
            if callable(helper):
                res = helper(
                    action=action,
                    actor=user,
                    target_type=target_type,
                    target_id=target_id,
                    metadata=merged_meta,
                    request=request,
                    db=db,
                )
                if inspect.isawaitable(res):
                    return await res
                return res

        audit_cls = getattr(audit_models, "AuditLog", None) or getattr(audit_mod, "AuditLog", None)
        if audit_cls is None or not hasattr(audit_cls, "_meta"):
            return None

        fields = audit_cls._meta.fields
        kwargs: dict[str, Any] = {}
        if "actor" in fields and user is not None and getattr(user, "pk", None):
            kwargs["actor"] = user
        elif "actor_id" in fields and actor_id:
            kwargs["actor_id"] = actor_id
        if "user" in fields and user is not None and getattr(user, "pk", None):
            kwargs["user"] = user
        if "actor_email" in fields:
            kwargs["actor_email"] = actor_email
        if "action" in fields:
            kwargs["action"] = action
        if "target_type" in fields:
            kwargs["target_type"] = target_type
        if "target_id" in fields:
            kwargs["target_id"] = str(target_id)
        if "resource_type" in fields:
            kwargs["resource_type"] = target_type
        if "resource_id" in fields:
            kwargs["resource_id"] = str(target_id)
        if "ip_address" in fields:
            kwargs["ip_address"] = ip_address[:64]
        if "user_agent" in fields:
            kwargs["user_agent"] = user_agent
        if "request_id" in fields:
            kwargs["request_id"] = request_id
        if "severity" in fields:
            kwargs["severity"] = severity
        if "metadata" in fields:
            kwargs["metadata"] = merged_meta
        elif "details" in fields:
            kwargs["details"] = merged_meta
        if "impersonator_id" in fields and impersonator_id:
            kwargs["impersonator_id"] = impersonator_id

        return await audit_cls.objects.create(db=db, **kwargs)
    except Exception as exc:
        _logger.debug("Skipping AuditLog DB write for %s: %s", action, exc)
        return None


async def start_impersonation(
    request: Request,
    target_user: User,
    response: Response | None = None,
    *,
    db: DatabasePool | None = None,
    redis: RedisClient | None = None,
    session_manager: SessionManager | None = None,
) -> tuple[Session, Response]:
    """Allow an active ``is_superuser`` to impersonate a non-superuser account."""
    actor = getattr(request, "user", None)
    if actor is None:
        raise UnauthorizedError("Authentication required", code="admin_auth_required")

    if not (
        bool(getattr(actor, "is_active", True)) and bool(getattr(actor, "is_superuser", False))
    ):
        await record_admin_audit(
            request,
            "admin.impersonate.denied",
            target_type="User",
            target_id=str(getattr(target_user, "pk", "") or ""),
            metadata={"severity": "high", "reason": "caller_not_superuser"},
        )
        raise ForbiddenError(
            "Only active superusers may impersonate user accounts",
            code="impersonation_forbidden",
        )

    if get_impersonator_id(request) is not None:
        raise BadRequestError(
            "Already impersonating a user; stop current impersonation first",
            code="already_impersonating",
        )

    if bool(getattr(target_user, "is_superuser", False)):
        await record_admin_audit(
            request,
            "admin.impersonate.blocked_superuser",
            target_type="User",
            target_id=str(getattr(target_user, "pk", "") or ""),
            metadata={
                "severity": "high",
                "reason": "cannot_impersonate_superuser",
                "target_email": getattr(target_user, "email", ""),
            },
        )
        raise ForbiddenError(
            "Cannot impersonate a superuser account",
            code="cannot_impersonate_superuser",
        )

    if not bool(getattr(target_user, "is_active", True)):
        raise BadRequestError("Cannot impersonate an inactive user", code="inactive_target_user")

    if actor.pk is not None and target_user.pk is not None and str(actor.pk) == str(target_user.pk):
        raise BadRequestError("Cannot impersonate yourself", code="self_impersonation")

    settings = _resolve_settings(request)
    pool = _resolve_db(request, db)
    resolved_redis = _resolve_redis(request, redis)
    mgr = session_manager or SessionManager()

    session, raw_token = await mgr.create_session(
        target_user,
        request=request,
        db=pool,
        redis=resolved_redis,
        settings=settings,
    )

    signed_impersonator = sign_value(
        str(actor.pk),
        _resolve_secret(request),
        salt=_IMPERSONATOR_SALT,
    )

    out_response = response or JSONResponse(
        {
            "impersonating": True,
            "impersonator": serialize_user(actor),
            "user": serialize_user(target_user),
            "session_id": session.pk,
        }
    )
    mgr.set_session_cookie(out_response, raw_token, settings=settings)
    out_response.set_cookie(
        IMPERSONATOR_COOKIE_NAME,
        signed_impersonator,
        max_age=int(settings.session_ttl_seconds),
        path="/",
        secure=(settings.environment != "development"),
        httponly=True,
        samesite="lax",
    )

    request.state["impersonator_id"] = str(actor.pk)
    await record_admin_audit(
        request,
        "admin.impersonate.start",
        target_type="User",
        target_id=str(target_user.pk),
        metadata={
            "severity": "high",
            "impersonator_id": str(actor.pk),
            "impersonator_email": getattr(actor, "email", ""),
            "impersonated_user_id": str(target_user.pk),
            "impersonated_email": getattr(target_user, "email", ""),
            "started_at": utc_now().isoformat(),
        },
    )
    return session, out_response


async def stop_impersonation(
    request: Request,
    response: Response | None = None,
    *,
    admin_user: User | None = None,
    db: DatabasePool | None = None,
    redis: RedisClient | None = None,
    session_manager: SessionManager | None = None,
) -> tuple[User, Session, Response]:
    """End active impersonation, restore the original superuser session, and audit log."""
    raw_cookie = request.get_cookie(IMPERSONATOR_COOKIE_NAME)
    if not raw_cookie:
        raise BadRequestError("No active impersonation session", code="not_impersonating")

    settings = _resolve_settings(request)
    secret = _resolve_secret(request)
    try:
        admin_id = unsign_value(
            raw_cookie,
            secret,
            salt=_IMPERSONATOR_SALT,
            max_age=int(settings.session_ttl_seconds),
        )
    except SignatureError as exc:
        raise ForbiddenError(
            "Invalid or expired impersonation token",
            code="invalid_impersonation_token",
        ) from exc

    pool = _resolve_db(request, db)
    resolved_redis = _resolve_redis(request, redis)
    mgr = session_manager or SessionManager()

    restored_admin = admin_user
    if restored_admin is None:
        if pool is None:
            raise ServiceUnavailableError("Database is required to restore impersonator session")
        restored_admin = await User.objects.filter(id=admin_id).first(db=pool)

    if (
        restored_admin is None
        or not bool(getattr(restored_admin, "is_active", False))
        or not bool(getattr(restored_admin, "is_superuser", False))
    ):
        raise ForbiddenError(
            "Original superuser account is unavailable or no longer privileged",
            code="impersonator_invalid",
        )

    impersonated_user = getattr(request, "user", None)
    if getattr(request, "session", None) is not None:
        await mgr.revoke_session(request.session, db=pool, redis=resolved_redis)

    session, raw_token = await mgr.create_session(
        restored_admin,
        request=request,
        db=pool,
        redis=resolved_redis,
        settings=settings,
    )

    out_response = response or JSONResponse(
        {
            "impersonating": False,
            "user": serialize_user(restored_admin),
            "session_id": session.pk,
        }
    )
    mgr.set_session_cookie(out_response, raw_token, settings=settings)
    out_response.delete_cookie(
        IMPERSONATOR_COOKIE_NAME,
        path="/",
        secure=(settings.environment != "development"),
        httponly=True,
        samesite="lax",
    )

    request.state.pop("impersonator_id", None)
    await record_admin_audit(
        request,
        "admin.impersonate.stop",
        target_type="User",
        target_id=str(getattr(impersonated_user, "pk", "") or ""),
        metadata={
            "severity": "high",
            "impersonator_id": str(restored_admin.pk),
            "impersonator_email": getattr(restored_admin, "email", ""),
            "impersonated_user_id": str(getattr(impersonated_user, "pk", "") or ""),
            "impersonated_email": getattr(impersonated_user, "email", "")
            if impersonated_user
            else "",
            "stopped_at": utc_now().isoformat(),
        },
    )
    return restored_admin, session, out_response


__all__ = [
    "IMPERSONATOR_COOKIE_NAME",
    "AdminAccessGuard",
    "AdminSecurityMiddleware",
    "IsAdminControlPlaneAccess",
    "get_impersonator_id",
    "record_admin_audit",
    "start_impersonation",
    "stop_impersonation",
]
