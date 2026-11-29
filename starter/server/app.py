"""Starter ASGI application entrypoint wiring routes, billing, email, and /admin."""

from __future__ import annotations

from starter.server import admin as _starter_admin  # noqa: F401
from starter.server.views import HomePage, NoteResource, ProjectResource

from crapload.admin import admin_router, admin_site
from crapload.auth import (
    APITokenView,
    LoginView,
    LogoutView,
    ProfileView,
    RegisterView,
    SessionsView,
)
from crapload.billing import (
    BillingCheckoutView,
    BillingPlansView,
    BillingPortalView,
    BillingStatusView,
    BillingSuccessSyncView,
    StripeWebhookView,
)
from crapload.config import Settings
from crapload.email import MailboxDevView
from crapload.http import CraploadApp, Router, path


def build_router() -> Router:
    """Construct explicit URL routes for the starter application."""
    router = Router(
        [
            # SSR Inertia-style pages
            path("/", HomePage.as_view(), name="home"),
            # Core authenticated resources
            path("/api/projects", ProjectResource.as_view(), name="projects:list"),
            path("/api/projects/<ulid:id>", ProjectResource.as_view(), name="projects:detail"),
            path("/api/notes", NoteResource.as_view(), name="notes:list"),
            path("/api/notes/<ulid:id>", NoteResource.as_view(), name="notes:detail"),
            # Auth flows (toggled via .env flags)
            path("/api/auth/login", LoginView.as_view(), name="auth:login"),
            path("/api/auth/logout", LogoutView.as_view(), name="auth:logout"),
            path("/api/auth/register", RegisterView.as_view(), name="auth:register"),
            path("/api/auth/me", ProfileView.as_view(), name="auth:me"),
            path("/api/auth/sessions", SessionsView.as_view(), name="auth:sessions"),
            path("/api/auth/tokens", APITokenView.as_view(), name="auth:tokens"),
            # Stripe Billing ("Stay Sane" customer-first sync + allowlisted webhook funnel)
            path("/api/billing/plans", BillingPlansView.as_view(), name="billing:plans"),
            path("/api/billing/checkout", BillingCheckoutView.as_view(), name="billing:checkout"),
            path(
                "/api/billing/success",
                BillingSuccessSyncView.as_view(),
                name="billing:success",
            ),
            path("/api/billing/portal", BillingPortalView.as_view(), name="billing:portal"),
            path("/api/billing/status", BillingStatusView.as_view(), name="billing:status"),
            path("/api/webhooks/stripe", StripeWebhookView.as_view(), name="billing:webhook"),
            # Dev-only mailbox preview (raises 404 when DEBUG=false)
            path("/dev/mailbox", MailboxDevView.as_view(), name="dev:mailbox"),
        ]
    )
    router.include("", admin_router(site=admin_site, prefix="/admin"))
    return router


def create_app(settings: Settings | None = None) -> CraploadApp:
    """Create and configure the starter ``CraploadApp`` ASGI instance."""
    resolved_settings = settings or Settings.from_env()
    return CraploadApp(settings=resolved_settings, router=build_router())


app = create_app()
