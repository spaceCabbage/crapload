"""In-app notification persistence and realtime ChannelHub push service."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from crapload.auth.sessions import _resolve_default_db_or_none
from crapload.logging import get_logger
from crapload.notifications.models import Notification
from crapload.orm.fields import utc_now
from crapload.orm.queryset import DoesNotExist

if TYPE_CHECKING:
    from crapload.db.pool import DatabasePool
    from crapload.rbac.models import User
    from crapload.ws.hub import ChannelHub

_logger = get_logger("notifications")


def serialize_notification(notif: Notification) -> dict[str, Any]:
    """Serialize a ``Notification`` model into a JSON-safe dictionary."""
    return {
        "id": notif.pk,
        "user_id": notif.user_id,
        "title": notif.title,
        "body": notif.body,
        "kind": notif.kind,
        "action_url": notif.action_url,
        "read_at": notif.read_at.isoformat() if notif.read_at else None,
        "is_read": notif.read_at is not None,
        "data": dict(notif.data or {}),
        "created_at": notif.created_at.isoformat() if notif.created_at else None,
    }


def _resolve_user_id(user_or_id: User | str) -> str:
    if hasattr(user_or_id, "pk") and getattr(user_or_id, "pk", None) is not None:
        return str(user_or_id.pk)
    uid = str(user_or_id).strip()
    if not uid:
        raise ValueError("user_or_id must be a non-empty user ID or User instance")
    return uid


class NotificationService:
    """Persists notifications to PostgreSQL and broadcasts live events over ``ChannelHub``."""

    def __init__(
        self,
        *,
        db: DatabasePool | None = None,
        hub: ChannelHub | None = None,
    ) -> None:
        self.db = db
        self.hub = hub

    async def notify(
        self,
        user_or_id: User | str,
        title: str,
        *,
        body: str = "",
        kind: str = "info",
        action_url: str = "",
        data: dict[str, Any] | None = None,
        db: DatabasePool | None = None,
        hub: ChannelHub | None = None,
    ) -> Notification:
        """Persist a notification and broadcast a live ``notification`` event to ``user:{id}``."""
        pool = _resolve_default_db_or_none(db if db is not None else self.db)
        if pool is None:
            raise RuntimeError("No database pool configured for NotificationService.notify()")

        user_id = _resolve_user_id(user_or_id)
        notif = await Notification.objects.create(
            db=pool,
            user=user_id,
            title=title[:200],
            body=body,
            kind=kind[:32] or "info",
            action_url=action_url[:500],
            data=dict(data or {}),
        )

        active_hub = hub if hub is not None else self.hub
        if active_hub is not None:
            try:
                await active_hub.broadcast(
                    f"user:{user_id}",
                    "notification",
                    serialize_notification(notif),
                )
            except Exception as exc:
                _logger.warning("Failed to broadcast realtime notification: %s", exc)

        return notif

    async def mark_read(
        self,
        notification_id: str,
        *,
        user_id: str | None = None,
        db: DatabasePool | None = None,
    ) -> Notification:
        """Mark a single notification as read and return the updated model."""
        pool = _resolve_default_db_or_none(db if db is not None else self.db)
        if pool is None:
            raise RuntimeError("No database pool configured for NotificationService.mark_read()")

        qs = Notification.objects.filter(id=notification_id)
        if user_id is not None:
            qs = qs.filter(user=user_id)
        notif = await qs.first(db=pool)
        if notif is None:
            raise DoesNotExist(f"Notification {notification_id!r} not found")

        if notif.read_at is None:
            notif.read_at = utc_now()
            await notif.save(db=pool, force_update=True)
        return notif

    async def mark_all_read(
        self,
        user_id: str,
        *,
        db: DatabasePool | None = None,
    ) -> int:
        """Mark all unread notifications for ``user_id`` as read."""
        pool = _resolve_default_db_or_none(db if db is not None else self.db)
        if pool is None:
            raise RuntimeError(
                "No database pool configured for NotificationService.mark_all_read()"
            )
        return await Notification.objects.filter(
            user=user_id,
            read_at__isnull=True,
        ).update(db=pool, read_at=utc_now())


__all__ = ["NotificationService", "serialize_notification"]
