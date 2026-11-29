"""Crapload ASGI HTTP layer."""

from __future__ import annotations

from crapload.http.app import CraploadApp
from crapload.http.client import (
    close_shared_http_client,
    create_http_client,
    get_shared_http_client,
    post_with_ssrf_guard,
)
from crapload.http.exceptions import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    HTTPException,
    MethodNotAllowedError,
    NotFoundError,
    ServiceUnavailableError,
    TooManyRequestsError,
    UnauthorizedError,
    ValidationFailedError,
)
from crapload.http.metrics import (
    DEFAULT_HISTOGRAM_BUCKETS,
    MetricsMiddleware,
    MetricsRegistry,
    default_registry,
    render_prometheus,
)
from crapload.http.middleware import (
    AllowedHostsMiddleware,
    BodySizeLimitMiddleware,
    CallNext,
    CORSMiddleware,
    CSRFMiddleware,
    ExceptionMiddleware,
    IdempotencyMiddleware,
    IdempotencyStore,
    MaintenanceMiddleware,
    Middleware,
    QueryProfilerMiddleware,
    RequestLoggingMiddleware,
    SecurityHeadersMiddleware,
)
from crapload.http.request import Headers, Request
from crapload.http.response import (
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
    ResponseHeaders,
    StreamingResponse,
)
from crapload.http.router import Route, Router, include, path

__all__ = [
    "AllowedHostsMiddleware",
    "BadRequestError",
    "BodySizeLimitMiddleware",
    "CORSMiddleware",
    "CSRFMiddleware",
    "CallNext",
    "ConflictError",
    "CraploadApp",
    "DEFAULT_HISTOGRAM_BUCKETS",
    "ExceptionMiddleware",
    "ForbiddenError",
    "HTMLResponse",
    "HTTPException",
    "Headers",
    "IdempotencyMiddleware",
    "IdempotencyStore",
    "JSONResponse",
    "MaintenanceMiddleware",
    "MethodNotAllowedError",
    "MetricsMiddleware",
    "MetricsRegistry",
    "Middleware",
    "NotFoundError",
    "QueryProfilerMiddleware",
    "RedirectResponse",
    "Request",
    "RequestLoggingMiddleware",
    "Response",
    "ResponseHeaders",
    "Route",
    "Router",
    "SecurityHeadersMiddleware",
    "ServiceUnavailableError",
    "StreamingResponse",
    "TooManyRequestsError",
    "UnauthorizedError",
    "ValidationFailedError",
    "close_shared_http_client",
    "create_http_client",
    "default_registry",
    "get_shared_http_client",
    "include",
    "path",
    "post_with_ssrf_guard",
    "render_prometheus",
]
