"""Authenticated class-based views for listing and marking notifications read."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from crapload.auth.sessions import _resolve_default_db_or_none
from crapload.cbv import APIView, IsAuthenticated
from crapload.http.exceptions import BadRequestError, NotFoundError, ServiceUnavailableError
from crapload.http.response import JSONResponse, Response
from crapload.notifications.models import Notification
from crapload.notifications.service import NotificationService, serialize_notification
from crapload.orm.queryset import DoesNotExist

if TYPE_CHECKING:
    from crapload.db.pool import DatabasePool
    from crapload.http.request import Request


def _require_db(request: Request) -> DatabasePool:
    app = request.app
    db = _resolve_default_db_or_none(app.db if app is not None else None)
    if db is None:
        raise ServiceUnavailableError("Database is not configured")
    return db


class NotificationListView(APIView):
    """List the authenticated user's notifications and unread count."""

    permission_classes = (IsAuthenticated,)

    async def get(self, request: Request, **kwargs: Any) -> Response:
        db = _require_db(request)
        user_id = str(request.user.pk)
        unread_only = request.query_params.get("unread_only", "").lower() in {"1", "true", "yes"}

        qs = Notification.objects.filter(user=user_id)
        if unread_only:
            qs = qs.filter(read_at__isnull=True)
        items = await qs.order_by("-created_at").limit(100).all(db=db)
        unread_count = await Notification.objects.filter(
            user=user_id,
            read_at__isnull=True,
        ).count(db=db)

        return JSONResponse(
            {
                "items": [serialize_notification(n) for n in items],
                "unread_count": unread_count,
            }
        )


class NotificationMarkReadView(APIView):
    """Mark one notification (or all notifications) as read for the authenticated user."""

    permission_classes = (IsAuthenticated,)

    async def _handle_mark_read(self, request: Request, kwargs: dict[str, Any]) -> Response:
        db = _require_db(request)
        user_id = str(request.user.pk)
        app = request.app
        hub = getattr(app, "ws_hub", None) if app is not None else None
        service = NotificationService(db=db, hub=hub)

        target_id = (
            kwargs.get("id") or request.path_params.get("id") or request.query_params.get("id")
        )
        body_data: dict[str, Any] = {}
        raw_body = await request.body()
        if raw_body.strip():
            parsed = await request.json()
            if not isinstance(parsed, dict):
                raise BadRequestError("Request body must be a JSON object")
            body_data = parsed

        if body_data.get("all") is True and not target_id:
            updated_count = await service.mark_all_read(user_id, db=db)
            if hub is not None:
                await hub.broadcast(
                    f"user:{user_id}", "notifications_read_all", {"count": updated_count}
                )
            return JSONResponse({"marked_read": updated_count, "all": True})

        notif_id = str(target_id or body_data.get("id") or "").strip()
        if not notif_id:
            raise BadRequestError("Notification id or {'all': true} is required")

        try:
            notif = await service.mark_read(notif_id, user_id=user_id, db=db)
        except DoesNotExist as exc:
            raise NotFoundError("Notification not found") from exc

        payload = serialize_notification(notif)
        if hub is not None:
            await hub.broadcast(f"user:{user_id}", "notification_read", payload)
        return JSONResponse(payload)

    async def post(self, request: Request, **kwargs: Any) -> Response:
        return await self._handle_mark_read(request, kwargs)

    async def patch(self, request: Request, **kwargs: Any) -> Response:
        return await self._handle_mark_read(request, kwargs)


__all__ = ["NotificationListView", "NotificationMarkReadView"]
