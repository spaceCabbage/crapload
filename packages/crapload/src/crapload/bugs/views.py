"""Skinny HTTP views and router for Crapload in-app bug reporter."""

from __future__ import annotations

from typing import Any

from crapload.bugs.services import (
    create_bug_report,
    get_bug_report,
    list_bug_reports,
    serialize_bug_report,
    update_bug_report,
)
from crapload.cbv import AllowAny, APIView, Schema
from crapload.http import JSONResponse, Request, Response, Router


class BugReportIn(Schema):
    """Input payload for submitting an in-app bug report."""

    title: str
    description: str = ""
    severity: str = "medium"
    page_url: str = ""
    console_errors: list[dict[str, Any]] = []
    network_errors: list[dict[str, Any]] = []
    attachment_base64: str = ""
    attachment_filename: str = "screenshot.png"


class BugReportPatchIn(Schema):
    """Input payload for triaging/updating an existing bug report."""

    status: str | None = None
    severity: str | None = None


def _resolve_db(request: Request) -> Any:
    return getattr(getattr(request, "app", None), "db", None)


class BugReportListCreateView(APIView):
    """List submitted bug reports (`GET`) and create new bug reports (`POST`)."""

    permission_classes = (AllowAny,)
    input_schema = BugReportIn

    async def get(self, request: Request, **kwargs: Any) -> Response:
        """List bug reports ordered newest-first."""
        status = request.query_params.get("status", "").strip()
        try:
            limit = int(request.query_params.get("limit", "50"))
        except ValueError:
            limit = 50
        ws = request.state.get("workspace")
        ws_id = str(getattr(ws, "pk", "") or "")
        rows = await list_bug_reports(
            status=status,
            limit=limit,
            workspace_id=ws_id,
            db=_resolve_db(request),
        )
        return JSONResponse({"items": [serialize_bug_report(item) for item in rows]})

    async def post(self, request: Request, **kwargs: Any) -> Response:
        """Capture a bug report with browser context and correlated server logs."""
        payload = BugReportIn.validate(await request.json())
        settings = getattr(getattr(request, "app", None), "settings", None)
        user = getattr(request, "user", None)
        ws = request.state.get("workspace")
        bug = await create_bug_report(
            payload.to_dict(),
            reporter_id=str(getattr(user, "pk", "") or ""),
            workspace_id=str(getattr(ws, "pk", "") or ""),
            app_version=str(getattr(settings, "app_version", "0.1.0") or "0.1.0"),
            user_agent=request.headers.get("User-Agent", ""),
            data_dir=settings.data_dir if settings is not None else "data",  # type: ignore[arg-type]
            db=_resolve_db(request),
        )
        return JSONResponse(serialize_bug_report(bug), status_code=201)


class BugReportDetailView(APIView):
    """Retrieve (`GET`) or triage-update (`PATCH`) a single bug report."""

    permission_classes = (AllowAny,)
    input_schema = BugReportPatchIn

    async def get(self, request: Request, bug_id: str = "", **kwargs: Any) -> Response:
        """Return a single bug report by ID."""
        target_id = bug_id or request.path_params.get("bug_id", "")
        bug = await get_bug_report(target_id, db=_resolve_db(request))
        return JSONResponse(serialize_bug_report(bug))

    async def patch(self, request: Request, bug_id: str = "", **kwargs: Any) -> Response:
        """Update bug status or severity."""
        target_id = bug_id or request.path_params.get("bug_id", "")
        payload = BugReportPatchIn.validate(await request.json(), partial=True)
        bug = await update_bug_report(
            target_id,
            status=payload.status,
            severity=payload.severity,
            db=_resolve_db(request),
        )
        return JSONResponse(serialize_bug_report(bug))


def bugs_router(prefix: str = "/api/bugs") -> Router:
    """Mount bug report list/create and detail/triage routes."""
    cleaned = "/" + prefix.strip("/")
    router = Router()
    router.path(
        cleaned, BugReportListCreateView.as_view(), name="bug_list", methods=["GET", "POST"]
    )
    router.path(
        f"{cleaned}/<bug_id>",
        BugReportDetailView.as_view(),
        name="bug_detail",
        methods=["GET", "PATCH"],
    )
    return router


__all__ = [
    "BugReportDetailView",
    "BugReportIn",
    "BugReportListCreateView",
    "BugReportPatchIn",
    "bugs_router",
]
