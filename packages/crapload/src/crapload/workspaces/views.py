"""Class-based views for listing, creating, switching, and inviting to workspaces."""

from __future__ import annotations

import re
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Literal

from crapload.auth.sessions import _resolve_default_db_or_none
from crapload.cbv import APIView, EmailStr, IsAuthenticated, Schema
from crapload.config import Settings
from crapload.http.exceptions import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ServiceUnavailableError,
    ValidationFailedError,
)
from crapload.http.response import JSONResponse, Response
from crapload.orm.fields import utc_now
from crapload.utils.crypto import generate_token, sha256_hex
from crapload.workspaces.middleware import WORKSPACE_COOKIE_NAME
from crapload.workspaces.models import Workspace, WorkspaceInvite, WorkspaceMember

if TYPE_CHECKING:
    from crapload.db.pool import DatabasePool
    from crapload.http.request import Request

_SLUG_CLEAN_RE = re.compile(r"[^a-z0-9]+")


def _slugify(value: str) -> str:
    cleaned = _SLUG_CLEAN_RE.sub("-", value.strip().lower()).strip("-")
    return cleaned or "workspace"


def _serialize_workspace(ws: Workspace, role: str | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": ws.pk,
        "name": ws.name,
        "slug": ws.slug,
        "owner_id": ws.owner_id,
        "plan_tier": ws.plan_tier,
        "created_at": ws.created_at.isoformat() if ws.created_at else None,
    }
    if role is not None:
        data["role"] = role
    return data


def _require_db(request: Request) -> tuple[Settings, DatabasePool]:
    app = request.app
    settings = app.settings if app is not None else Settings()
    db = _resolve_default_db_or_none(app.db if app is not None else None)
    if db is None:
        raise ServiceUnavailableError("Database is not configured")
    return settings, db


class WorkspaceCreateSchema(Schema):
    name: str
    slug: str | None = None
    plan_tier: str = "free"


class WorkspaceSwitchSchema(Schema):
    workspace_id: str | None = None
    slug: str | None = None


class WorkspaceInviteSchema(Schema):
    email: EmailStr
    role: Literal["admin", "member", "viewer"] = "member"


class WorkspaceAcceptInviteSchema(Schema):
    token: str


class WorkspaceListCreateView(APIView):
    """List workspaces the current user belongs to or create a new workspace."""

    permission_classes = (IsAuthenticated,)
    input_schema = WorkspaceCreateSchema

    async def get(self, request: Request, **kwargs: Any) -> Response:
        _settings, db = _require_db(request)
        memberships = (
            await WorkspaceMember.objects.filter(user=request.user.pk)
            .select_related("workspace")
            .all(db=db)
        )
        items: list[dict[str, Any]] = []
        for member in memberships:
            ws = member.workspace
            if ws is None and member.workspace_id:
                ws = await Workspace.objects.filter(id=member.workspace_id).first(db=db)
            if ws is not None and ws.deleted_at is None:
                items.append(_serialize_workspace(ws, role=member.role))
        return JSONResponse({"items": items})

    async def post(self, request: Request, **kwargs: Any) -> Response:
        settings, db = _require_db(request)
        payload = WorkspaceCreateSchema.validate(await request.json())
        name = payload.name.strip()
        if not name:
            raise ValidationFailedError(
                "Validation failed",
                details={"fields": {"name": ["Workspace name cannot be blank"]}},
            )

        slug = _slugify(payload.slug or name)[:120]
        existing = await Workspace.all_objects.filter(slug=slug).first(db=db)
        if existing is not None:
            raise ConflictError("Workspace slug already exists", code="slug_exists")

        ws = await Workspace.objects.create(
            db=db,
            name=name[:120],
            slug=slug,
            owner=request.user,
            plan_tier=payload.plan_tier.strip()[:32] or "free",
        )
        await WorkspaceMember.objects.create(
            db=db,
            workspace=ws,
            user=request.user,
            role="owner",
        )

        response = JSONResponse(_serialize_workspace(ws, role="owner"), status_code=201)
        response.set_cookie(
            WORKSPACE_COOKIE_NAME,
            str(ws.pk),
            max_age=settings.session_ttl_seconds,
            path="/",
            secure=(settings.environment != "development"),
            httponly=True,
            samesite="lax",
        )
        return response


class WorkspaceSwitchView(APIView):
    """Switch the user's active workspace and persist ``crapload_workspace`` cookie."""

    permission_classes = (IsAuthenticated,)
    input_schema = WorkspaceSwitchSchema

    async def post(self, request: Request, **kwargs: Any) -> Response:
        settings, db = _require_db(request)
        payload = WorkspaceSwitchSchema.validate(await request.json())

        ws: Workspace | None = None
        if payload.workspace_id:
            ws = await Workspace.objects.filter(id=payload.workspace_id.strip()).first(db=db)
        elif payload.slug:
            ws = await Workspace.objects.filter(slug=payload.slug.strip()).first(db=db)
        else:
            raise BadRequestError("workspace_id or slug is required")

        if ws is None or ws.deleted_at is not None:
            raise NotFoundError("Workspace not found")

        member = await WorkspaceMember.objects.filter(
            workspace=ws.pk,
            user=request.user.pk,
        ).first(db=db)
        if member is None:
            raise ForbiddenError("You are not a member of this workspace")

        request.state["workspace"] = ws
        request.state["workspace_role"] = member.role

        response = JSONResponse({"workspace": _serialize_workspace(ws, role=member.role)})
        response.set_cookie(
            WORKSPACE_COOKIE_NAME,
            str(ws.pk),
            max_age=settings.session_ttl_seconds,
            path="/",
            secure=(settings.environment != "development"),
            httponly=True,
            samesite="lax",
        )
        return response


class WorkspaceInviteView(APIView):
    """Create a workspace invitation (requires ``owner`` or ``admin`` role)."""

    permission_classes = (IsAuthenticated,)
    input_schema = WorkspaceInviteSchema

    async def post(self, request: Request, **kwargs: Any) -> Response:
        _settings, db = _require_db(request)

        ws: Workspace | None = request.state.get("workspace")
        role: str | None = request.state.get("workspace_role")
        target_ws_id = (
            kwargs.get("workspace_id")
            or request.path_params.get("workspace_id")
            or request.headers.get("x-workspace-id", "").strip()
        )

        if ws is None and target_ws_id:
            member = (
                await WorkspaceMember.objects.filter(
                    workspace=str(target_ws_id),
                    user=request.user.pk,
                )
                .select_related("workspace")
                .first(db=db)
            )
            if member is not None:
                ws = member.workspace or await Workspace.objects.filter(
                    id=member.workspace_id
                ).first(db=db)
                role = member.role

        if ws is None or ws.deleted_at is not None:
            raise ForbiddenError(
                "Active workspace membership is required", code="workspace_required"
            )
        if role not in {"owner", "admin"}:
            raise ForbiddenError("Only workspace owners or admins can send invites")

        payload = WorkspaceInviteSchema.validate(await request.json())
        email = str(payload.email).strip().lower()
        raw_token = generate_token(32)
        invite = await WorkspaceInvite.objects.create(
            db=db,
            workspace=ws,
            email=email,
            role=payload.role,
            token_hash=sha256_hex(raw_token),
            expires_at=utc_now() + timedelta(days=7),
        )
        return JSONResponse(
            {
                "id": invite.pk,
                "workspace_id": ws.pk,
                "email": invite.email,
                "role": invite.role,
                "expires_at": invite.expires_at.isoformat(),
                "token": raw_token,
            },
            status_code=201,
        )


class WorkspaceAcceptInviteView(APIView):
    """Accept a single-use workspace invitation token for the authenticated user."""

    permission_classes = (IsAuthenticated,)
    input_schema = WorkspaceAcceptInviteSchema

    async def post(self, request: Request, **kwargs: Any) -> Response:
        settings, db = _require_db(request)
        payload = WorkspaceAcceptInviteSchema.validate(await request.json())
        token_hash = sha256_hex(payload.token.strip())

        invite = (
            await WorkspaceInvite.objects.filter(
                token_hash=token_hash,
                accepted_at__isnull=True,
            )
            .select_related("workspace")
            .first(db=db)
        )
        if invite is None or not invite.is_valid():
            raise BadRequestError("Invalid or expired workspace invite", code="invalid_invite")

        if invite.email.strip().lower() != str(request.user.email).strip().lower():
            raise ForbiddenError(
                "Invitation email does not match authenticated user",
                code="invite_email_mismatch",
            )

        ws = invite.workspace
        if ws is None and invite.workspace_id:
            ws = await Workspace.objects.filter(id=invite.workspace_id).first(db=db)
        if ws is None or ws.deleted_at is not None:
            raise NotFoundError("Workspace not found")

        now = utc_now()
        updated = await WorkspaceInvite.objects.filter(
            id=invite.pk,
            accepted_at__isnull=True,
        ).update(db=db, accepted_at=now)
        if updated == 0:
            raise BadRequestError("Workspace invite already accepted", code="invalid_invite")

        existing_member = await WorkspaceMember.objects.filter(
            workspace=ws.pk,
            user=request.user.pk,
        ).first(db=db)
        if existing_member is None:
            member = await WorkspaceMember.objects.create(
                db=db,
                workspace=ws,
                user=request.user,
                role=invite.role,
            )
        else:
            member = existing_member

        response = JSONResponse({"workspace": _serialize_workspace(ws, role=member.role)})
        response.set_cookie(
            WORKSPACE_COOKIE_NAME,
            str(ws.pk),
            max_age=settings.session_ttl_seconds,
            path="/",
            secure=(settings.environment != "development"),
            httponly=True,
            samesite="lax",
        )
        return response


__all__ = [
    "WorkspaceAcceptInviteSchema",
    "WorkspaceAcceptInviteView",
    "WorkspaceCreateSchema",
    "WorkspaceInviteSchema",
    "WorkspaceInviteView",
    "WorkspaceListCreateView",
    "WorkspaceSwitchSchema",
    "WorkspaceSwitchView",
]
