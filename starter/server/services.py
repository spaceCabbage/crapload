"""Starter domain & AI service layer keeping all HTTP views skinny and testable."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from crapload.ai import AIService
from crapload.analytics import summarize_analytics
from crapload.billing import Plan, Subscription
from crapload.bugs import list_bug_reports, serialize_bug_report
from crapload.config import Settings
from crapload.rbac import User

from .models import Note, Project

if TYPE_CHECKING:
    from crapload.db.pool import DatabasePool


async def create_project(
    *,
    owner_id: str | None,
    data: dict[str, Any],
    db: DatabasePool | None = None,
) -> Project:
    """Persist a new Project owned by ``owner_id``."""
    return await Project.objects.create(db=db, **data, owner_id=owner_id)


async def archive_project(
    project: Project,
    *,
    db: DatabasePool | None = None,
) -> Project:
    """Mark ``project`` as archived via explicit service mutation."""
    project.status = "archived"
    await project.save(db=db, force_update=True)
    return project


async def create_note(
    *,
    author_id: str | None,
    data: dict[str, Any],
    db: DatabasePool | None = None,
) -> Note:
    """Persist a new Note authored by ``author_id``."""
    return await Note.objects.create(db=db, **data, author_id=author_id)


async def summarize_billing_overview(
    *,
    user_id: str | None,
    db: DatabasePool | None = None,
) -> dict[str, Any]:
    """Return active plans and user subscription status for BillingPage."""
    if db is None:
        return {"plans": [], "subscription": None}
    plans = await Plan.objects.limit(20).all(db=db)
    sub = await Subscription.objects.filter(user_id=user_id).first(db=db) if user_id else None
    return {
        "plans": [
            {
                "id": p.pk,
                "name": getattr(p, "name", ""),
                "price_cents": getattr(p, "unit_amount_cents", getattr(p, "price_cents", 0)),
            }
            for p in plans
        ],
        "subscription": (
            {"id": sub.pk, "status": getattr(sub, "status", "inactive")}
            if sub is not None
            else None
        ),
    }


def _has_provider_key(settings: Settings, provider: str) -> bool:
    prov = provider.strip().lower()
    if prov == "gemini":
        return bool(settings.gemini_api_key.strip())
    if prov == "openai":
        return bool(settings.openai_api_key.strip())
    if prov == "anthropic":
        return bool(settings.anthropic_api_key.strip())
    if prov == "ollama":
        return bool(settings.ollama_base_url.strip())
    return True


async def generate_ai_assist(
    *,
    prompt: str,
    context: str = "",
    settings: Settings,
    provider: str | None = None,
    model: str | None = None,
    user_id: str | None = None,
    db: DatabasePool | None = None,
    service: AIService | None = None,
) -> dict[str, Any]:
    """Run an AI assist completion using Gemini by default (with dev demo fallback)."""
    active_provider = (provider or settings.ai_provider or "gemini").strip().lower()
    active_model = (model or settings.ai_model or "gemini-2.5-flash").strip()

    if (
        service is None
        and settings.environment == "development"
        and active_provider != "ollama"
        and not _has_provider_key(settings, active_provider)
    ):
        return {
            "content": (
                f"[{active_provider} demo mode — set GEMINI_API_KEY in .env for live LLM calls]\n"
                f"Prompt received ({len(prompt.strip())} chars): {prompt.strip()[:160]}\n"
                "Architecture tip: Keep HTTP views skinny and place AI calls inside server/services.py."
            ),
            "provider": f"{active_provider} (demo)",
            "model": active_model,
            "total_tokens": 0,
            "demo_mode": True,
        }

    ai = service or AIService.from_settings(
        settings,
        provider=provider,
        model=model,
        db=db,
    )
    messages: list[dict[str, str]] = []
    if context.strip():
        messages.append({"role": "system", "content": context.strip()})
    messages.append({"role": "user", "content": prompt.strip()})

    resp = await ai.complete(
        messages,
        feature="starter.assist",
        user_id=user_id,
        db=db,
    )
    return {
        "content": resp.content,
        "provider": resp.provider or getattr(ai.client, "provider", settings.ai_provider),
        "model": resp.model or getattr(ai.client, "model", ""),
        "total_tokens": resp.total_tokens,
        "demo_mode": False,
    }


async def get_dashboard_overview(
    *,
    user_id: str | None,
    db: DatabasePool | None = None,
) -> dict[str, Any]:
    """Assemble dashboard metrics and recent projects/notes without fat views."""
    if db is None or not user_id:
        return {"projects": [], "notes": [], "analytics": {"total_events": 0, "unique_visitors": 0}}
    projects = (
        await Project.objects.filter(owner_id=user_id).order_by("-created_at").limit(10).all(db=db)
    )
    notes = (
        await Note.objects.filter(author_id=user_id).order_by("-created_at").limit(10).all(db=db)
    )
    analytics = await summarize_analytics(db=db, days=7)
    return {
        "projects": [
            {"id": p.pk, "name": p.name, "slug": p.slug, "status": p.status} for p in projects
        ],
        "notes": [{"id": n.pk, "title": n.title, "pinned": n.pinned} for n in notes],
        "analytics": analytics,
    }


def get_features_showcase_data(settings: Settings | None) -> dict[str, Any]:
    """Build interactive /features page metadata and capability badges."""
    return {
        "appName": settings.project_name if settings else "crapload-starter",
        "version": settings.app_version if settings else "0.1.0",
        "environment": settings.environment if settings else "development",
        "aiProvider": settings.ai_provider if settings else "gemini",
        "multiTenancyEnabled": bool(settings.multi_tenancy_enabled) if settings else True,
        "modules": list(settings.enabled_modules) if settings else [],
    }


async def list_team_members(*, db: DatabasePool | None = None) -> list[dict[str, Any]]:
    """Return summarized team user rows for UsersPage."""
    if db is None:
        return []
    users = await User.objects.order_by("-created_at").limit(50).all(db=db)
    return [
        {
            "id": str(u.pk),
            "email": u.email,
            "is_staff": bool(u.is_staff),
            "is_active": bool(u.is_active),
        }
        for u in users
    ]


async def get_bugs_page_data(*, db: DatabasePool | None = None) -> list[dict[str, Any]]:
    """Return initial serialized bug reports for BugsPage SSR/hydration."""
    if db is None:
        return []
    bugs = await list_bug_reports(limit=50, db=db)
    return [serialize_bug_report(b) for b in bugs]


__all__ = [
    "archive_project",
    "create_note",
    "create_project",
    "generate_ai_assist",
    "get_bugs_page_data",
    "get_dashboard_overview",
    "get_features_showcase_data",
    "list_team_members",
    "summarize_billing_overview",
]
