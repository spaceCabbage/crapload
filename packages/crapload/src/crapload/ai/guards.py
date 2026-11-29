"""CBV permission guards for AI token and microcent spend budgets."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from crapload.ai.models import AIUsageRecord
from crapload.cbv import BasePermission
from crapload.orm.fields import utc_now
from crapload.orm.queryset import get_default_db

if TYPE_CHECKING:
    from crapload.db.pool import DatabasePool
    from crapload.http.request import Request


def _resolve_db(request: Request) -> DatabasePool | None:
    if request.app is not None and request.app.db is not None:
        return request.app.db
    try:
        return get_default_db()
    except RuntimeError:
        return None


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class WithinAIBudget(BasePermission):
    """CBV permission enforcing daily token and/or monthly microcent spend caps."""

    def __init__(
        self,
        *,
        max_daily_tokens: int | None = None,
        max_monthly_microcents: int | None = None,
    ) -> None:
        self.max_daily_tokens = max_daily_tokens
        self.max_monthly_microcents = max_monthly_microcents

    async def has_permission(self, request: Request, view: Any) -> bool:
        ws = request.state.get("workspace")
        ws_id = str(ws.pk) if ws is not None and getattr(ws, "pk", None) else None
        user_id = (
            str(request.user.pk)
            if request.user is not None and getattr(request.user, "pk", None)
            else None
        )
        if ws_id is None and user_id is None:
            return False

        db = _resolve_db(request)
        if db is None:
            return False

        now = utc_now()
        base_qs = (
            AIUsageRecord.objects.filter(workspace_id=ws_id)
            if ws_id is not None
            else AIUsageRecord.objects.filter(user_id=user_id)
        )

        if self.max_daily_tokens is not None:
            day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
            daily_records = await base_qs.filter(created_at__gte=day_start).all(db=db)
            daily_tokens = sum(
                int(r.total_tokens or (int(r.prompt_tokens) + int(r.completion_tokens)))
                for r in daily_records
                if r.created_at is None or _ensure_utc(r.created_at) >= day_start
            )
            if daily_tokens >= self.max_daily_tokens:
                return False

        if self.max_monthly_microcents is not None:
            month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            monthly_records = await base_qs.filter(created_at__gte=month_start).all(db=db)
            monthly_cost = sum(
                int(r.cost_microcents)
                for r in monthly_records
                if r.created_at is None or _ensure_utc(r.created_at) >= month_start
            )
            if monthly_cost >= self.max_monthly_microcents:
                return False

        return True


__all__ = ["WithinAIBudget"]
