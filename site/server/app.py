"""ASGI application entrypoint for the official Crapload showcase & docs site."""

from __future__ import annotations

from crapload.admin import admin_router, admin_site
from crapload.auth.sessions import AuthMiddleware
from crapload.config import Settings
from crapload.email import MailboxDevView
from crapload.http import CraploadApp, Router, path
from crapload.http.metrics import MetricsMiddleware, MetricsRegistry
from crapload.http.middleware import (
    AllowedHostsMiddleware,
    CSRFMiddleware,
    ExceptionMiddleware,
    IdempotencyMiddleware,
    RequestLoggingMiddleware,
    SecurityHeadersMiddleware,
)
from crapload.i18n.catalog import I18nMiddleware

from .views import (
    CounterState,
    DemoCounterView,
    DocsRawMarkdownView,
    DocsView,
    FaviconView,
    HomeView,
    InstallScriptView,
    LlmsFullTxtView,
    LlmsTxtView,
    RobotsTxtView,
    ShowcaseView,
    SitemapXmlView,
)


def create_site_app(settings: Settings | None = None) -> CraploadApp:
    """Create and configure the official Crapload showcase & docs ``CraploadApp``."""
    if settings is None:
        resolved_settings = Settings.from_env()
        resolved_settings.project_name = "crapload"
        resolved_settings.openapi_enabled = True
    else:
        resolved_settings = settings

    counter = CounterState()
    router = Router(
        [
            path("/", HomeView.as_view(counter=counter), name="site:home"),
            path("/docs", DocsView.as_view(), name="site:docs_index"),
            path("/docs/", DocsView.as_view(), name="site:docs_index_slash"),
            path("/docs/<str:slug>.md", DocsRawMarkdownView.as_view(), name="site:docs_raw_md"),
            path("/docs/<str:slug>", DocsView.as_view(), name="site:docs_detail"),
            path("/llms.txt", LlmsTxtView.as_view(), name="site:llms_txt"),
            path("/llms-full.txt", LlmsFullTxtView.as_view(), name="site:llms_full_txt"),
            path("/install.sh", InstallScriptView.as_view(), name="site:install_sh"),
            path("/sitemap.xml", SitemapXmlView.as_view(), name="site:sitemap"),
            path("/robots.txt", RobotsTxtView.as_view(), name="site:robots"),
            path("/favicon.ico", FaviconView.as_view(), name="site:favicon"),
            path(
                "/api/demo/counter",
                DemoCounterView.as_view(counter=counter),
                name="site:demo_counter",
            ),
            path("/dev/mailbox", MailboxDevView.as_view(), name="site:dev_mailbox"),
            path("/dev/showcase", ShowcaseView.as_view(), name="site:dev_showcase"),
        ]
    )
    router.include("", admin_router(site=admin_site, prefix="/admin"))

    metrics = MetricsRegistry()
    middleware = [
        RequestLoggingMiddleware(),
        MetricsMiddleware(metrics),
        ExceptionMiddleware(),
        AllowedHostsMiddleware(),
        SecurityHeadersMiddleware(),
        AuthMiddleware(),
        I18nMiddleware(),
        CSRFMiddleware(exempt_paths=("/api/demo/counter",)),
        IdempotencyMiddleware(),
    ]

    return CraploadApp(
        settings=resolved_settings,
        router=router,
        middleware=middleware,
        metrics=metrics,
    )


app = create_site_app()
