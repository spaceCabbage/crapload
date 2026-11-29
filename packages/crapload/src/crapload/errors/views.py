"""Rate-limited, size-capped browser error intake CBV for POST /_crapload/errors."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from crapload.auth.sessions import _resolve_default_db_or_none
from crapload.cbv import AllowAny, APIView
from crapload.cbv.throttling import ScopedRateThrottle
from crapload.errors.capture import ErrorInbox
from crapload.http.exceptions import BadRequestError, HTTPException
from crapload.http.metrics import default_registry
from crapload.http.response import JSONResponse, Response

if TYPE_CHECKING:
    from crapload.http.request import Request

MAX_BROWSER_ERROR_BYTES = 16 * 1024  # 16 KiB strict intake cap
_ALLOWED_LEVELS = frozenset({"debug", "info", "warning", "error", "critical"})


class BrowserErrorThrottle(ScopedRateThrottle):
    """Rate throttle capping unauthenticated browser error reports."""

    scope = "browser_errors"
    rate = "30/m"


class BrowserErrorIntakeView(APIView):
    """Public ``POST /_crapload/errors`` intake with strict payload size limit and throttling."""

    permission_classes = (AllowAny,)
    throttle_classes = (BrowserErrorThrottle,)
    max_payload_bytes: int = MAX_BROWSER_ERROR_BYTES
    inbox: ErrorInbox | None = None

    async def post(self, request: Request, **kwargs: Any) -> Response:
        raw = await request.body()
        if not raw.strip():
            raise BadRequestError("Empty error payload")
        if len(raw) > self.max_payload_bytes:
            raise HTTPException(
                413,
                f"Error payload exceeds maximum size of {self.max_payload_bytes} bytes",
                code="payload_too_large",
            )

        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise BadRequestError("Invalid JSON error payload") from exc

        if not isinstance(data, dict):
            raise BadRequestError("Error payload must be a JSON object")

        raw_title = str(data.get("title") or data.get("name") or "").strip()
        raw_message = str(data.get("message") or "").strip()
        title = raw_title or raw_message
        if not title:
            raise BadRequestError("Error 'message' or 'title' is required")

        stack = str(data.get("stack") or "")[:10000]
        url = str(data.get("url") or "")[:1000]
        level = str(data.get("level") or "error").lower()
        if level not in _ALLOWED_LEVELS:
            level = "error"

        raw_context = data.get("context")
        context = dict(raw_context) if isinstance(raw_context, dict) else {}

        app = request.app
        db = _resolve_default_db_or_none(app.db if app is not None else None)
        metrics = getattr(app, "metrics", None) if app is not None else None
        inbox = self.inbox or ErrorInbox(db=db, metrics=metrics or default_registry)

        user_pk = getattr(request.user, "pk", None)
        user_id = str(user_pk) if user_pk is not None else None

        group, event = await inbox.capture_event(
            title=title[:300],
            message=raw_message or title,
            stack=stack,
            source="browser",
            level=level,
            url=url,
            user_id=user_id,
            context=context,
            db=db,
        )

        return JSONResponse(
            {
                "accepted": True,
                "fingerprint": group.fingerprint,
                "group_id": group.pk,
                "event_id": event.pk,
                "count": group.count,
            },
            status_code=202,
        )


__all__ = ["BrowserErrorIntakeView", "BrowserErrorThrottle", "MAX_BROWSER_ERROR_BYTES"]
