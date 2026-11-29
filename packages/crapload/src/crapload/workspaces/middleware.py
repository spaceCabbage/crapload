"""Workspace resolution middleware and tenant-scoping CBV mixin."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from crapload.auth.sessions import _resolve_default_db_or_none
from crapload.http.exceptions import ForbiddenError
from crapload.orm.tenancy import is_multi_tenancy_enabled, tenant_context
from crapload.workspaces.models import Workspace, WorkspaceMember

if TYPE_CHECKING:
    from crapload.http.middleware import CallNext
    from crapload.http.request import Request
    from crapload.http.response import Response
    from crapload.orm.queryset import QuerySet

WORKSPACE_COOKIE_NAME = "crapload_workspace"
WORKSPACE_HEADER_NAME = "X-Workspace-ID"


class WorkspaceMiddleware:
    """Resolve active workspace from ``X-Workspace-ID`` or ``crapload_workspace`` cookie."""

    def __init__(
        self,
        *,
        header_name: str = WORKSPACE_HEADER_NAME,
        cookie_name: str = WORKSPACE_COOKIE_NAME,
    ) -> None:
        self.header_name = header_name
        self.cookie_name = cookie_name

    async def __call__(self, request: Request, call_next: CallNext) -> Response:
        request.state.setdefault("workspace", None)
        request.state.setdefault("workspace_role", None)
        if not is_multi_tenancy_enabled():
            return await call_next(request)

        workspace_id = (
            request.headers.get(self.header_name, "").strip()
            or (request.get_cookie(self.cookie_name, "") or "").strip()
        )
        user = request.user
        db = _resolve_default_db_or_none(request.app.db if request.app is not None else None)
        active_ws: Workspace | None = None

        if workspace_id and user is not None and getattr(user, "pk", None) and db is not None:
            member = (
                await WorkspaceMember.objects.filter(
                    workspace=workspace_id,
                    user=user.pk,
                )
                .select_related("workspace")
                .first(db=db)
            )
            if member is not None:
                ws = member.workspace
                if ws is None and member.workspace_id:
                    ws = await Workspace.objects.filter(id=member.workspace_id).first(db=db)
                if ws is not None and ws.deleted_at is None:
                    request.state["workspace"] = ws
                    request.state["workspace_role"] = member.role
                    active_ws = ws

        if active_ws is not None:
            with tenant_context(active_ws):
                return await call_next(request)
        return await call_next(request)


class TenantMixin:
    """CBV mixin scoping ``get_queryset`` and ``perform_create`` to the active workspace."""

    def get_active_workspace(self, request: Request) -> Workspace:
        """Return the active ``Workspace`` from ``request.state`` or raise 403."""
        ws = request.state.get("workspace")
        if ws is None:
            raise ForbiddenError(
                "Active workspace membership is required", code="workspace_required"
            )
        return ws

    def get_queryset(self, request: Request) -> QuerySet[Any]:
        """Scope the view queryset to ``workspace_id=request.state['workspace'].id``."""
        qs: QuerySet[Any] = super().get_queryset(request)  # type: ignore[misc]
        if not is_multi_tenancy_enabled():
            return qs
        ws = self.get_active_workspace(request)
        return qs.filter(workspace_id=ws.id)

    async def perform_create(self, data: dict[str, Any]) -> Any:
        """Automatically assign ``workspace`` from ``request.state['workspace']``."""
        request: Request | None = getattr(self, "request", None)
        payload = dict(data)
        if is_multi_tenancy_enabled() and request is not None:
            payload["workspace"] = self.get_active_workspace(request)
        return await super().perform_create(payload)  # type: ignore[misc]


__all__ = [
    "TenantMixin",
    "WORKSPACE_COOKIE_NAME",
    "WORKSPACE_HEADER_NAME",
    "WorkspaceMiddleware",
]
