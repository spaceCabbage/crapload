"""Starter schemas, skinny CBVs/PageViews, and service-delegated AI endpoint."""

from __future__ import annotations

from typing import Any

from crapload.cbv import (
    AllowAny,
    APIView,
    IsAuthenticated,
    ResourceView,
    Schema,
    ScopedRateThrottle,
)
from crapload.config import Settings
from crapload.db import DatabasePool
from crapload.http import JSONResponse, Request, Response
from crapload.http.exceptions import BadRequestError
from crapload.inertia import HeadMeta, PageView
from crapload.rbac import User
from crapload.seo import SitemapEntry, SitemapView

from .models import Note, Project
from .services import (
    create_note,
    create_project,
    generate_ai_assist,
    get_bugs_page_data,
    get_dashboard_overview,
    get_features_showcase_data,
    list_team_members,
    summarize_billing_overview,
)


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


class AIAssistIn(Schema):
    """Input schema for ``POST /api/ai/assist``."""

    prompt: str
    context: str = ""
    provider: str = ""
    model: str = ""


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
        db = getattr(getattr(self.request, "app", None), "db", None)
        return await create_project(owner_id=owner_id, data=data, db=db)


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
        db = getattr(getattr(self.request, "app", None), "db", None)
        return await create_note(author_id=author_id, data=data, db=db)


class AIAssistView(APIView):
    """Skinny AI assist endpoint showcasing typed Auto-DI + ``services.generate_ai_assist``."""

    permission_classes = (IsAuthenticated,)
    throttle_classes = (ScopedRateThrottle(scope="ai", rate="20/min"),)
    input_schema = AIAssistIn

    async def post(
        self,
        request: Request,
        payload: AIAssistIn,
        user: User,
        settings: Settings,
        db: DatabasePool | None = None,
    ) -> Response:
        if not payload.prompt.strip():
            raise BadRequestError("prompt cannot be empty", code="invalid_prompt")
        result = await generate_ai_assist(
            prompt=payload.prompt,
            context=payload.context,
            settings=settings,
            provider=payload.provider or None,
            model=payload.model or None,
            user_id=user.pk,
            db=db,
        )
        return JSONResponse(result)


class StarterSitemapView(SitemapView):
    """Built-in starter XML sitemap covering public pages."""

    entries = (
        SitemapEntry(loc="/", changefreq="daily", priority=1.0),
        SitemapEntry(loc="/features", changefreq="weekly", priority=0.9),
        SitemapEntry(loc="/login", changefreq="monthly", priority=0.5),
        SitemapEntry(loc="/register", changefreq="monthly", priority=0.5),
        SitemapEntry(loc="/privacy", changefreq="yearly", priority=0.3),
    )


class HomePage(PageView):
    """SSR-capable starter landing page."""

    component = "HomePage"
    permission_classes = (AllowAny,)

    async def get_props(self, request: Any, **kwargs: Any) -> dict[str, Any]:
        settings = request.app.settings if request.app is not None else None
        return {
            "appName": settings.project_name if settings else "crapload-starter",
            "environment": settings.environment if settings else "development",
            "version": settings.app_version if settings else "0.1.0",
            "multiTenancyEnabled": bool(settings.multi_tenancy_enabled) if settings else True,
            "modules": list(settings.enabled_modules) if settings else [],
            "features": [
                "Opt-Out Fail-Closed Multi-Tenancy + EncryptedField + SQL Profiler",
                "ResourceView + @backend RPC + WebSockets + Valkey Cache",
                "Gemini AI Service Layer (Drop-In Providers + Dev Demo Fallback)",
                "In-App Bug Reporter + Tailscale Dev DX + Single-Node Swarm",
            ],
        }

    async def get_head(self, request: Any, props: dict[str, Any]) -> HeadMeta:
        return HeadMeta(
            title=f"{props.get('appName', 'Crapload Starter')} — Fullstack App",
            description="Production-ready async Python 3.13+ and Vue 3 fullstack starter.",
        )


class FeaturesPage(PageView):
    """Interactive showcase for UI Kit, Gemini AI, Security, and Multi-Tenancy."""

    component = "FeaturesPage"
    permission_classes = (AllowAny,)

    async def get_props(self, request: Any, **kwargs: Any) -> dict[str, Any]:
        settings = request.app.settings if request.app is not None else None
        return get_features_showcase_data(settings)


class LoginPage(PageView):
    """Sign-in page with optional TOTP prompt."""

    component = "LoginPage"
    permission_classes = (AllowAny,)

    async def get_props(self, request: Any, **kwargs: Any) -> dict[str, Any]:
        settings = request.app.settings if request.app is not None else None
        return {
            "appName": settings.project_name if settings else "crapload-starter",
            "allowRegistration": bool(settings.auth_allow_registration) if settings else True,
        }


class RegisterPage(PageView):
    """Account registration page."""

    component = "RegisterPage"
    permission_classes = (AllowAny,)

    async def get_props(self, request: Any, **kwargs: Any) -> dict[str, Any]:
        settings = request.app.settings if request.app is not None else None
        return {
            "appName": settings.project_name if settings else "crapload-starter",
            "allowRegistration": bool(settings.auth_allow_registration) if settings else True,
        }


class ResetPasswordPage(PageView):
    """Password reset request and confirmation page."""

    component = "ResetPasswordPage"
    permission_classes = (AllowAny,)

    async def get_props(self, request: Any, **kwargs: Any) -> dict[str, Any]:
        settings = request.app.settings if request.app is not None else None
        return {"appName": settings.project_name if settings else "crapload-starter"}


class InvitePage(PageView):
    """Workspace invitation acceptance page (gracefully notes opt-out when disabled)."""

    component = "InvitePage"
    permission_classes = (AllowAny,)

    async def get_props(self, request: Any, **kwargs: Any) -> dict[str, Any]:
        settings = request.app.settings if request.app is not None else None
        return {
            "appName": settings.project_name if settings else "crapload-starter",
            "multiTenancyEnabled": bool(settings.multi_tenancy_enabled) if settings else True,
            "token": request.query_params.get("token", ""),
        }


class AccountPage(PageView):
    """Account settings, active sessions, and TOTP 2FA page."""

    component = "AccountPage"
    permission_classes = (AllowAny,)

    async def get_props(self, request: Any, **kwargs: Any) -> dict[str, Any]:
        user = getattr(request, "user", None)
        return {
            "user": {
                "id": getattr(user, "pk", None),
                "email": getattr(user, "email", None),
                "is_staff": bool(getattr(user, "is_staff", False)),
            }
            if user
            else None,
        }


class DashboardPage(PageView):
    """Workspace dashboard delegating data loading to ``services.py``."""

    component = "DashboardPage"
    permission_classes = (AllowAny,)

    async def get_props(self, request: Any, **kwargs: Any) -> dict[str, Any]:
        app = getattr(request, "app", None)
        user_id = getattr(getattr(request, "user", None), "pk", None)
        overview = await get_dashboard_overview(
            user_id=user_id,
            db=getattr(app, "db", None),
        )
        return {
            "appName": app.settings.project_name if app else "crapload-starter",
            "aiProvider": app.settings.ai_provider if app else "gemini",
            "isAuthenticated": bool(user_id),
            **overview,
        }


class BillingPage(PageView):
    """Plans and Stripe subscription billing page."""

    component = "BillingPage"
    permission_classes = (AllowAny,)

    async def get_props(self, request: Any, **kwargs: Any) -> dict[str, Any]:
        app = getattr(request, "app", None)
        user_id = getattr(getattr(request, "user", None), "pk", None)
        return await summarize_billing_overview(
            user_id=user_id,
            db=getattr(app, "db", None),
        )


class SettingsPage(PageView):
    """Application and workspace configuration settings page."""

    component = "SettingsPage"
    permission_classes = (AllowAny,)

    async def get_props(self, request: Any, **kwargs: Any) -> dict[str, Any]:
        settings = request.app.settings if request.app is not None else None
        return get_features_showcase_data(settings)


class UsersPage(PageView):
    """Team directory and invitation overview page."""

    component = "UsersPage"
    permission_classes = (AllowAny,)

    async def get_props(self, request: Any, **kwargs: Any) -> dict[str, Any]:
        app = getattr(request, "app", None)
        settings = app.settings if app is not None else None
        user = getattr(request, "user", None)
        is_auth = bool(user is not None and getattr(user, "pk", None))
        users = await list_team_members(db=getattr(app, "db", None)) if is_auth else []
        return {
            "appName": settings.project_name if settings else "crapload-starter",
            "multiTenancyEnabled": bool(settings.multi_tenancy_enabled) if settings else True,
            "isAuthenticated": is_auth,
            "users": users,
        }


class BugsPage(PageView):
    """In-app bug reports triage page."""

    component = "BugsPage"
    permission_classes = (AllowAny,)

    async def get_props(self, request: Any, **kwargs: Any) -> dict[str, Any]:
        app = getattr(request, "app", None)
        bugs = await get_bugs_page_data(db=getattr(app, "db", None))
        return {"bugs": bugs}


class PrivacyPage(PageView):
    """Privacy policy & security posture overview page."""

    component = "PrivacyPage"
    permission_classes = (AllowAny,)

    async def get_props(self, request: Any, **kwargs: Any) -> dict[str, Any]:
        settings = request.app.settings if request.app is not None else None
        return {
            "appName": settings.project_name if settings else "crapload-starter",
            "version": settings.app_version if settings else "0.1.0",
        }
