"""Starter ASGI application entrypoint wiring routes, TOTP, billing, AI, bugs & /admin."""

from __future__ import annotations

import os

import crapload.bugs.models  # noqa: F401
from crapload.admin import admin_router, admin_site
from crapload.analytics import AnalyticsCollectView
from crapload.auth import (
    APITokenView,
    LoginView,
    LogoutView,
    ProfileView,
    RegisterView,
    SessionsView,
    TOTPConfirmView,
    TOTPDisableView,
    TOTPSetupView,
    TOTPVerifyView,
)
from crapload.billing import (
    BillingCheckoutView,
    BillingPlansView,
    BillingPortalView,
    BillingStatusView,
    BillingSuccessSyncView,
    StripeWebhookView,
)
from crapload.bugs import bugs_router
from crapload.config import Settings
from crapload.email import MailboxDevView
from crapload.http import CraploadApp, Router, path
from crapload.seo import RobotsView
from crapload.workspaces import (
    WorkspaceAcceptInviteView,
    WorkspaceInviteView,
    WorkspaceListCreateView,
    WorkspaceSwitchView,
)

from . import admin as _starter_admin  # noqa: F401
from .views import (
    AccountPage,
    AIAssistView,
    BillingPage,
    BugsPage,
    DashboardPage,
    FeaturesPage,
    HomePage,
    InvitePage,
    LoginPage,
    NoteResource,
    PrivacyPage,
    ProjectResource,
    RegisterPage,
    ResetPasswordPage,
    SettingsPage,
    StarterSitemapView,
    UsersPage,
)


def build_router() -> Router:
    """Construct explicit URL routes for the starter application."""
    router = Router(
        [
            # Turnkey SSR Inertia-style pages (13 routes)
            path("/", HomePage.as_view(), name="home"),
            path("/features", FeaturesPage.as_view(), name="page:features"),
            path("/login", LoginPage.as_view(), name="page:login"),
            path("/register", RegisterPage.as_view(), name="page:register"),
            path("/reset-password", ResetPasswordPage.as_view(), name="page:reset_password"),
            path("/invite", InvitePage.as_view(), name="page:invite"),
            path("/account", AccountPage.as_view(), name="page:account"),
            path("/dashboard", DashboardPage.as_view(), name="page:dashboard"),
            path("/billing", BillingPage.as_view(), name="page:billing"),
            path("/settings", SettingsPage.as_view(), name="page:settings"),
            path("/users", UsersPage.as_view(), name="page:users"),
            path("/bugs", BugsPage.as_view(), name="page:bugs"),
            path("/privacy", PrivacyPage.as_view(), name="page:privacy"),
            # SEO
            path("/sitemap.xml", StarterSitemapView.as_view(), name="seo:sitemap", methods=["GET"]),
            path("/robots.txt", RobotsView.as_view(), name="seo:robots", methods=["GET"]),
            # Core authenticated resources + Gemini-default AI assist
            path("/api/projects", ProjectResource.as_view(), name="projects:list"),
            path("/api/projects/<ulid:id>", ProjectResource.as_view(), name="projects:detail"),
            path("/api/notes", NoteResource.as_view(), name="notes:list"),
            path("/api/notes/<ulid:id>", NoteResource.as_view(), name="notes:detail"),
            path("/api/ai/assist", AIAssistView.as_view(), name="ai:assist", methods=["POST"]),
            # Cookie-free first-party analytics beacon
            path(
                "/api/analytics/event",
                AnalyticsCollectView.as_view(),
                name="analytics:collect",
                methods=["POST"],
            ),
            # Workspaces & invitations
            path("/api/workspaces", WorkspaceListCreateView.as_view(), name="workspaces:list"),
            path(
                "/api/workspaces/switch",
                WorkspaceSwitchView.as_view(),
                name="workspaces:switch",
            ),
            path(
                "/api/workspaces/invite",
                WorkspaceInviteView.as_view(),
                name="workspaces:invite",
            ),
            path(
                "/api/workspaces/invites/accept",
                WorkspaceAcceptInviteView.as_view(),
                name="workspaces:accept_invite",
            ),
            # Auth flows + TOTP 2FA
            path("/api/auth/login", LoginView.as_view(), name="auth:login"),
            path("/api/auth/logout", LogoutView.as_view(), name="auth:logout"),
            path("/api/auth/register", RegisterView.as_view(), name="auth:register"),
            path("/api/auth/me", ProfileView.as_view(), name="auth:me"),
            path("/api/auth/sessions", SessionsView.as_view(), name="auth:sessions"),
            path("/api/auth/tokens", APITokenView.as_view(), name="auth:tokens"),
            path(
                "/api/auth/totp/setup",
                TOTPSetupView.as_view(),
                name="auth:totp_setup",
                methods=["POST"],
            ),
            path(
                "/api/auth/totp/confirm",
                TOTPConfirmView.as_view(),
                name="auth:totp_confirm",
                methods=["POST"],
            ),
            path(
                "/api/auth/totp/verify",
                TOTPVerifyView.as_view(),
                name="auth:totp_verify",
                methods=["POST"],
            ),
            path(
                "/api/auth/totp/disable",
                TOTPDisableView.as_view(),
                name="auth:totp_disable",
                methods=["POST"],
            ),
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
    router.include("", bugs_router(prefix="/api/bugs"))
    router.include("", admin_router(site=admin_site, prefix="/admin"))
    return router


def create_app(
    settings: Settings | None = None,
    *,
    auto_connect: bool = False,
) -> CraploadApp:
    """Create and configure the starter ``CraploadApp`` ASGI instance."""
    resolved_settings = settings or Settings.from_env()
    return CraploadApp(
        settings=resolved_settings,
        router=build_router(),
        auto_connect=auto_connect,
    )


app = create_app(auto_connect=os.environ.get("CRAPLOAD_AUTO_CONNECT", "1") == "1")
