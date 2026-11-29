"""First-party cookie-free product analytics (daily salted visitor hash, zero cookies)."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from crapload.cbv import AllowAny, APIView
from crapload.http.exceptions import BadRequestError
from crapload.http.request import Request
from crapload.http.response import JSONResponse, Response
from crapload.orm import BaseModel, Field, ForeignKey, JSONField
from crapload.orm.fields import utc_now
from crapload.rbac.models import User
from crapload.utils.crypto import sha256_hex

if TYPE_CHECKING:
    from crapload.db.pool import DatabasePool


class AnalyticsEvent(BaseModel):
    """Privacy-preserving cookie-free event or pageview record."""

    event_name: str = Field(max_length=120, index=True, python_type=str)
    path: str = Field(default="/", max_length=512, index=True, python_type=str)
    referrer: str = Field(default="", max_length=512, python_type=str)
    user: User | None = ForeignKey(User, on_delete="SET NULL", nullable=True, default=None)
    workspace_id: str | None = Field(nullable=True, default=None, max_length=64, python_type=str)
    visitor_hash: str = Field(default="", max_length=64, index=True, python_type=str)
    meta: dict[str, Any] = JSONField(default_factory=dict, python_type=dict)


def compute_visitor_hash(
    *,
    ip: str,
    user_agent: str,
    secret_key: str,
    day: datetime | None = None,
) -> str:
    """Compute a non-reversible daily salted visitor digest without cookies."""
    day_str = (day or utc_now()).strftime("%Y-%m-%d")
    return sha256_hex(f"{day_str}|{secret_key}|{ip}|{user_agent}")[:24]


async def track_event(
    *,
    event_name: str,
    path: str = "/",
    referrer: str = "",
    user_id: str | None = None,
    workspace_id: str | None = None,
    visitor_hash: str = "",
    meta: dict[str, Any] | None = None,
    db: DatabasePool | None = None,
) -> AnalyticsEvent:
    """Persist an ``AnalyticsEvent`` cleanly from views or services."""
    return await AnalyticsEvent.objects.create(
        db=db,
        event_name=event_name.strip()[:120],
        path=(path or "/").strip()[:512],
        referrer=referrer.strip()[:512],
        user=user_id,
        workspace_id=workspace_id,
        visitor_hash=visitor_hash,
        meta=dict(meta or {}),
    )


async def summarize_analytics(
    *,
    db: DatabasePool | None = None,
    days: int = 7,
) -> dict[str, Any]:
    """Summarize total events, unique daily visitors, top paths, and top events."""
    if db is None:
        return {
            "days": days,
            "total_events": 0,
            "unique_visitors": 0,
            "top_paths": [],
            "top_events": [],
        }

    cutoff = datetime.now(UTC) - timedelta(days=max(1, int(days)))
    events = await AnalyticsEvent.objects.filter(created_at__gte=cutoff).limit(5000).all(db=db)
    visitors: set[str] = set()
    path_counts: Counter[str] = Counter()
    event_counts: Counter[str] = Counter()
    for ev in events:
        if ev.visitor_hash:
            visitors.add(str(ev.visitor_hash))
        path_counts[str(ev.path or "/")] += 1
        event_counts[str(ev.event_name or "")] += 1

    return {
        "days": days,
        "total_events": len(events),
        "unique_visitors": len(visitors),
        "top_paths": [{"path": p, "count": c} for p, c in path_counts.most_common(10)],
        "top_events": [{"event": e, "count": c} for e, c in event_counts.most_common(10)],
    }


class AnalyticsCollectView(APIView):
    """Cookie-free first-party beacon endpoint ``POST /api/analytics/event``."""

    permission_classes = (AllowAny,)

    async def post(self, request: Request, **kwargs: Any) -> Response:
        data = await request.json()
        if not isinstance(data, dict):
            raise BadRequestError("JSON object expected", code="invalid_payload")
        event_name = str(data.get("event") or data.get("event_name") or "pageview").strip()
        if not event_name:
            raise BadRequestError("event name cannot be empty", code="invalid_event")

        app = request.app
        db = app.db if app is not None else None
        settings = app.settings if app is not None else None
        secret = settings.secret_key if settings is not None else "crapload-analytics"
        num_proxies = settings.num_proxies if settings is not None else 1

        visitor_hash = compute_visitor_hash(
            ip=request.client_ip(num_proxies) or "",
            user_agent=request.headers.get("user-agent", ""),
            secret_key=secret,
        )
        user_id = getattr(request.user, "pk", None) if request.user else None
        path = str(data.get("path") or "/")
        referrer = str(data.get("referrer") or request.headers.get("referer", ""))
        meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}

        if db is None:
            return JSONResponse(
                {"accepted": True, "stored": False, "visitor_hash": visitor_hash},
                status_code=202,
            )

        rec = await track_event(
            event_name=event_name,
            path=path,
            referrer=referrer,
            user_id=user_id,
            workspace_id=getattr(request, "workspace_id", None),
            visitor_hash=visitor_hash,
            meta=meta,
            db=db,
        )
        return JSONResponse(
            {"accepted": True, "stored": True, "id": rec.pk, "visitor_hash": visitor_hash},
            status_code=201,
        )


__all__ = [
    "AnalyticsCollectView",
    "AnalyticsEvent",
    "compute_visitor_hash",
    "summarize_analytics",
    "track_event",
]
