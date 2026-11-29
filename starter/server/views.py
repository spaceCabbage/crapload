"""Starter schemas, ResourceViews, and Inertia-style PageView."""

from __future__ import annotations

from typing import Any

from starter.server.models import Note, Project
from starter.server.services import create_note, create_project

from crapload.cbv import AllowAny, IsAuthenticated, ResourceView, Schema
from crapload.inertia import HeadMeta, PageView


class ProjectIn(Schema):
    """Validated input schema for creating or updating a Project."""

    name: str
    slug: str
    summary: str = ""
    status: str = "active"


class ProjectOut(Schema):
    """Serialized Project representation exposed via REST and @backend RPC."""

    id: str
    name: str
    slug: str
    summary: str
    status: str
    owner_id: str
    created_at: str | None = None
    updated_at: str | None = None


class NoteIn(Schema):
    """Validated input schema for creating or updating a Note."""

    project_id: str
    title: str
    body: str = ""
    pinned: bool = False


class NoteOut(Schema):
    """Serialized Note representation exposed via REST and @backend RPC."""

    id: str
    project_id: str
    author_id: str
    title: str
    body: str
    pinned: bool
    created_at: str | None = None
    updated_at: str | None = None


class ProjectResource(ResourceView):
    """CRUD ResourceView for user-owned Projects with live WS cache invalidation."""

    model = Project
    input_schema = ProjectIn
    output_schema = ProjectOut
    permission_classes = (IsAuthenticated,)
    invalidate_channels = ("projects",)

    def get_queryset(self, request: Any) -> Any:
        user_id = getattr(request.user, "pk", None)
        return Project.objects.filter(owner_id=user_id).order_by("-created_at")

    async def perform_create(self, data: dict[str, Any]) -> Project:
        owner_id = getattr(self.request.user, "pk", None) if self.request else None
        return await create_project(owner_id=owner_id, data=data, db=self.get_db())


class NoteResource(ResourceView):
    """CRUD ResourceView for user-authored Notes with live WS cache invalidation."""

    model = Note
    input_schema = NoteIn
    output_schema = NoteOut
    permission_classes = (IsAuthenticated,)
    invalidate_channels = ("notes",)

    def get_queryset(self, request: Any) -> Any:
        user_id = getattr(request.user, "pk", None)
        return Note.objects.filter(author_id=user_id).order_by("-created_at")

    async def perform_create(self, data: dict[str, Any]) -> Note:
        author_id = getattr(self.request.user, "pk", None) if self.request else None
        return await create_note(author_id=author_id, data=data, db=self.get_db())


class HomePage(PageView):
    """SSR-capable starter landing page."""

    component = "HomePage"
    permission_classes = (AllowAny,)

    async def get_props(self, request: Any, **kwargs: Any) -> dict[str, Any]:
        settings = request.app.settings if request.app is not None else None
        return {
            "appName": settings.project_name if settings else "Crapload Starter",
            "environment": settings.environment if settings else "development",
            "version": settings.version if settings else "0.1.0",
            "modules": list(settings.enabled_modules) if settings else [],
            "features": [
                "Typed SoftDeleteModel + SQL Migrations",
                "ResourceView + @backend RPC + WebSockets",
                "Stay-Sane Stripe Billing & Entitlements",
                "LiveView /admin Control Plane & Tailnet Ops",
            ],
        }

    async def get_head(self, request: Any, props: dict[str, Any]) -> HeadMeta:
        return HeadMeta(
            title=f"{props.get('appName', 'Crapload Starter')} — Fullstack App",
            description="Production-ready async Python 3.13+ and Vue 3 fullstack starter.",
        )
