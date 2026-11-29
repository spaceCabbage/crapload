"""Audit recording helper and auth signal hooks (login, logout, login_failed)."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from crapload.audit.models import AuditLog
from crapload.auth.sessions import _resolve_default_db_or_none
from crapload.logging import get_logger
from crapload.signals import user_logged_in, user_logged_out, user_login_failed

if TYPE_CHECKING:
    from crapload.db.pool import DatabasePool
    from crapload.http.request import Request

_logger = get_logger("audit")

type DbGetter = Callable[[], DatabasePool | None]

_active_receivers: tuple[Callable[..., Any], Callable[..., Any], Callable[..., Any]] | None = None


def _extract_ip(request: Request | None, explicit_ip: str = "") -> str:
    if explicit_ip:
        return explicit_ip[:64]
    if request is None:
        return ""
    app = getattr(request, "app", None)
    num_proxies = app.settings.num_proxies if app is not None else 1
    return str(request.client_ip(num_proxies) or "")[:64]


def _resolve_actor_fields(
    actor: Any = None,
    actor_id: str | None = None,
    actor_email: str = "",
) -> tuple[str | None, str]:
    resolved_id = actor_id
    resolved_email = actor_email
    if actor is not None:
        if resolved_id is None:
            pk = getattr(actor, "pk", None)
            if pk is not None:
                resolved_id = str(pk)
        if not resolved_email:
            resolved_email = str(getattr(actor, "email", "") or "")
    return (resolved_id[:26] if resolved_id else None), resolved_email[:254]


async def record_audit(
    action: str,
    *,
    actor: Any = None,
    actor_id: str | None = None,
    actor_email: str = "",
    target_type: str = "",
    target_id: str = "",
    request: Request | None = None,
    ip_address: str = "",
    metadata: dict[str, Any] | None = None,
    db: DatabasePool | None = None,
) -> AuditLog:
    """Persist an ``AuditLog`` entry to PostgreSQL."""
    app = getattr(request, "app", None) if request is not None else None
    pool = _resolve_default_db_or_none(
        db if db is not None else (app.db if app is not None else None)
    )
    if pool is None:
        raise RuntimeError("No database pool configured for record_audit()")

    resolved_id, resolved_email = _resolve_actor_fields(
        actor=actor,
        actor_id=actor_id,
        actor_email=actor_email,
    )
    resolved_ip = _extract_ip(request, ip_address)

    return await AuditLog.objects.create(
        db=pool,
        actor_id=resolved_id,
        actor_email=resolved_email,
        action=action[:120],
        target_type=target_type[:120],
        target_id=str(target_id)[:120],
        ip_address=resolved_ip,
        metadata=dict(metadata or {}),
    )


def uninstall_audit_hooks() -> None:
    """Disconnect previously installed auth audit signal receivers."""
    global _active_receivers
    if _active_receivers is None:
        return
    on_login, on_logout, on_failed = _active_receivers
    user_logged_in.disconnect(on_login)
    user_logged_out.disconnect(on_logout)
    user_login_failed.disconnect(on_failed)
    _active_receivers = None


def install_audit_hooks(
    db_getter: DbGetter | DatabasePool | None = None,
) -> tuple[Callable[..., Any], Callable[..., Any], Callable[..., Any]]:
    """Connect ``AuditLog`` receivers to ``user_logged_in``, ``user_logged_out``, and ``user_login_failed``."""
    uninstall_audit_hooks()

    def _get_pool(request: Request | None) -> DatabasePool | None:
        if callable(db_getter):
            pool = db_getter()
            if pool is not None:
                return pool
        elif db_getter is not None:
            return db_getter
        app = getattr(request, "app", None) if request is not None else None
        return _resolve_default_db_or_none(app.db if app is not None else None)

    async def _on_user_logged_in(sender: Any, **kwargs: Any) -> None:
        request: Request | None = kwargs.get("request")
        pool = _get_pool(request)
        if pool is None:
            return
        user = kwargs.get("user")
        session = kwargs.get("session")
        session_id = getattr(session, "pk", None)
        await record_audit(
            "auth.login",
            actor=user,
            target_type="session" if session_id else "",
            target_id=str(session_id or ""),
            request=request,
            metadata={"sender": getattr(sender, "__name__", str(sender or ""))},
            db=pool,
        )

    async def _on_user_logged_out(sender: Any, **kwargs: Any) -> None:
        request: Request | None = kwargs.get("request")
        pool = _get_pool(request)
        if pool is None:
            return
        user = kwargs.get("user")
        session = kwargs.get("session")
        session_id = getattr(session, "pk", None)
        await record_audit(
            "auth.logout",
            actor=user,
            target_type="session" if session_id else "",
            target_id=str(session_id or ""),
            request=request,
            metadata={"sender": getattr(sender, "__name__", str(sender or ""))},
            db=pool,
        )

    async def _on_user_login_failed(sender: Any, **kwargs: Any) -> None:
        request: Request | None = kwargs.get("request")
        pool = _get_pool(request)
        if pool is None:
            return
        user = kwargs.get("user")
        email = str(kwargs.get("email") or "")
        reason = str(kwargs.get("reason") or "invalid_credentials")
        await record_audit(
            "auth.login_failed",
            actor=user,
            actor_email=email,
            target_type="user" if user is not None and getattr(user, "pk", None) else "",
            target_id=str(getattr(user, "pk", "") or ""),
            request=request,
            metadata={
                "reason": reason,
                "sender": getattr(sender, "__name__", str(sender or "")),
            },
            db=pool,
        )

    user_logged_in.connect(_on_user_logged_in)
    user_logged_out.connect(_on_user_logged_out)
    user_login_failed.connect(_on_user_login_failed)

    global _active_receivers
    _active_receivers = (_on_user_logged_in, _on_user_logged_out, _on_user_login_failed)
    return _active_receivers


__all__ = ["install_audit_hooks", "record_audit", "uninstall_audit_hooks"]
