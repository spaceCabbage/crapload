"""Composable ASGI HTTP middleware pipeline and built-in security middlewares."""

from __future__ import annotations

import asyncio
import base64
import hmac
import json
import secrets
import time
from collections.abc import Awaitable, Callable, Iterable, Sequence
from typing import Any

from crapload.http.exceptions import BadRequestError, ConflictError, ForbiddenError, HTTPException
from crapload.http.request import Request
from crapload.http.response import HTMLResponse, JSONResponse, Response, StreamingResponse
from crapload.logging import get_logger, request_id_var
from crapload.utils.crypto import (
    SignatureError,
    generate_token,
    sha256_hex,
    sign_value,
    unsign_value,
)
from crapload.utils.ulid import generate_ulid

type CallNext = Callable[[Request], Awaitable[Response]]
type Middleware = Callable[[Request, CallNext], Awaitable[Response]]

_logger = get_logger("http")

_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})
_PING_HEALTH_PATHS = frozenset({"/api/ping", "/api/ping/", "/api/health", "/api/health/"})


def _strip_port(host: str) -> str:
    raw = host.strip()
    if not raw:
        return ""
    if raw.startswith("["):
        end_bracket = raw.find("]")
        if end_bracket != -1:
            return raw[: end_bracket + 1].lower()
    return raw.split(":", 1)[0].lower()


def _host_matches(hostname: str, pattern: str) -> bool:
    pat = _strip_port(pattern)
    if not pat:
        return False
    if pat == "*":
        return True
    if pat.startswith("."):
        base = pat[1:]
        return hostname == base or hostname.endswith(pat)
    return hostname == pat


class ExceptionMiddleware:
    """Catch HTTP and unexpected exceptions and render consistent JSON error envelopes."""

    def __init__(self, *, debug: bool | None = None) -> None:
        self._debug = debug

    def _is_debug(self, request: Request) -> bool:
        if self._debug is not None:
            return self._debug
        if request.app is not None:
            return bool(request.app.settings.debug)
        return False

    async def __call__(self, request: Request, call_next: CallNext) -> Response:
        try:
            return await call_next(request)
        except HTTPException as exc:
            return JSONResponse(
                exc.to_dict(),
                status_code=exc.status_code,
                headers=exc.headers,
            )
        except Exception as exc:
            _logger.exception(
                "Unhandled exception during request",
                extra={"method": request.method, "path": request.path},
            )
            if not self._is_debug(request):
                return JSONResponse(
                    {
                        "error": "Internal server error",
                        "code": "internal_server_error",
                        "details": None,
                    },
                    status_code=500,
                )

            from crapload.http.debug_errors import (
                build_ai_error_payload,
                render_debug_error_html,
            )

            accept = request.headers.get("accept", "").lower()
            wants_ai_json = bool(request.headers.get("x-crapload-ai-trace")) or (
                "application/json" in accept
            )
            if not wants_ai_json and "text/html" in accept:
                return HTMLResponse(render_debug_error_html(request, exc), status_code=500)
            return JSONResponse(build_ai_error_payload(request, exc), status_code=500)


class AllowedHostsMiddleware:
    """Validate ``Host`` header against ``Settings.allowed_hosts``."""

    def __init__(self, allowed_hosts: Sequence[str] | None = None) -> None:
        self._allowed_hosts = list(allowed_hosts) if allowed_hosts is not None else None

    def _get_allowed(self, request: Request) -> list[str]:
        if self._allowed_hosts is not None:
            return self._allowed_hosts
        if request.app is not None:
            return list(request.app.settings.allowed_hosts)
        return ["localhost", "127.0.0.1"]

    async def __call__(self, request: Request, call_next: CallNext) -> Response:
        allowed = self._get_allowed(request)
        hostname = _strip_port(request.host)
        if not hostname:
            raise BadRequestError("Invalid Host header")
        if not any(_host_matches(hostname, pattern) for pattern in allowed):
            raise BadRequestError("Invalid Host header")
        return await call_next(request)


class RequestLoggingMiddleware:
    """Propagate ``X-Request-ID`` and log structured HTTP request summaries."""

    def __init__(self, *, skip_paths: Iterable[str] = _PING_HEALTH_PATHS) -> None:
        self.skip_paths = frozenset(skip_paths)

    async def __call__(self, request: Request, call_next: CallNext) -> Response:
        incoming_id = request.headers.get("x-request-id", "").strip()
        req_id = incoming_id if incoming_id and len(incoming_id) <= 128 else generate_ulid()
        token = request_id_var.set(req_id)
        start = time.perf_counter()
        try:
            response = await call_next(request)
        finally:
            duration_ms = round((time.perf_counter() - start) * 1000, 2)
            request_id_var.reset(token)

        response.set_header("X-Request-ID", req_id)

        if request.path not in self.skip_paths:
            num_proxies = request.app.settings.num_proxies if request.app is not None else 1
            user_label = getattr(request.user, "pk", None) or getattr(request.user, "email", None)
            _logger.info(
                "%s %s -> %s",
                request.method,
                request.path,
                response.status_code,
                extra={
                    "method": request.method,
                    "path": request.path,
                    "status": response.status_code,
                    "duration_ms": duration_ms,
                    "user": user_label,
                    "ip": request.client_ip(num_proxies),
                },
            )
        return response


class SecurityHeadersMiddleware:
    """Attach standard security headers and per-request CSP nonce."""

    def __init__(
        self, *, permissions_policy: str = "camera=(), microphone=(), geolocation=()"
    ) -> None:
        self.permissions_policy = permissions_policy

    async def __call__(self, request: Request, call_next: CallNext) -> Response:
        nonce = secrets.token_urlsafe(16)
        request.state["csp_nonce"] = nonce
        response = await call_next(request)

        csp = (
            f"default-src 'self'; "
            f"script-src 'self' 'nonce-{nonce}'; "
            f"style-src 'self' 'unsafe-inline'; "
            f"img-src 'self' data: blob: https:; "
            f"font-src 'self' data:; "
            f"connect-src 'self' wss: ws:; "
            f"frame-ancestors 'none'"
        )
        defaults: dict[str, str] = {
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "strict-origin-when-cross-origin",
            "Permissions-Policy": self.permissions_policy,
            "Content-Security-Policy": csp,
        }
        env = request.app.settings.environment if request.app is not None else "development"
        if env != "development":
            defaults["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"

        for header, value in defaults.items():
            if header.lower() not in response.headers:
                response.set_header(header, value)

        return response


class CSRFMiddleware:
    """Protect cookie/session mutations with ``Sec-Fetch-Site`` and signed CSRF tokens."""

    def __init__(
        self,
        *,
        exempt_paths: Iterable[str] = (),
        cookie_name: str = "csrftoken",
        header_name: str = "X-CSRF-Token",
        form_field: str = "_csrf",
        max_age: int | None = None,
    ) -> None:
        self.exempt_paths = frozenset(exempt_paths)
        self.cookie_name = cookie_name
        self.header_name = header_name
        self.form_field = form_field
        self.max_age = max_age

    def _secret(self, request: Request) -> str:
        if request.app is not None:
            return request.app.settings.secret_key
        return "crapload-insecure-dev-key-change-me"

    def _is_exempt(self, request: Request) -> bool:
        if request.method in _SAFE_METHODS:
            return True
        if request.bearer_token is not None:
            return True
        for pattern in self.exempt_paths:
            if pattern.endswith("*"):
                if request.path.startswith(pattern[:-1]):
                    return True
            elif request.path == pattern:
                return True
        return False

    async def _extract_submitted_token(self, request: Request) -> str:
        header_val = request.headers.get(self.header_name, "").strip()
        if header_val:
            return header_val
        content_type = request.headers.get("content-type", "").lower()
        if "application/x-www-form-urlencoded" in content_type:
            form_data = await request.form()
            return str(form_data.get(self.form_field, "")).strip()
        return ""

    async def __call__(self, request: Request, call_next: CallNext) -> Response:
        secret = self._secret(request)

        if not self._is_exempt(request):
            sec_fetch_site = request.headers.get("sec-fetch-site", "").strip().lower()
            if sec_fetch_site and sec_fetch_site not in {"same-origin", "same-site", "none"}:
                raise ForbiddenError(
                    "Cross-site request blocked by Sec-Fetch-Site policy",
                    code="csrf_failed",
                )

            cookie_val = request.get_cookie(self.cookie_name, "") or ""
            submitted_val = await self._extract_submitted_token(request)
            if not cookie_val or not submitted_val:
                raise ForbiddenError("CSRF token missing", code="csrf_failed")

            try:
                cookie_raw = unsign_value(cookie_val, secret, salt="csrf", max_age=self.max_age)
                submitted_raw = unsign_value(
                    submitted_val, secret, salt="csrf", max_age=self.max_age
                )
            except SignatureError as exc:
                raise ForbiddenError("Invalid or expired CSRF token", code="csrf_failed") from exc

            if not hmac.compare_digest(cookie_raw, submitted_raw):
                raise ForbiddenError("CSRF token mismatch", code="csrf_failed")

        response = await call_next(request)

        if request.method in _SAFE_METHODS and request.get_cookie(self.cookie_name) is None:
            content_type = response.headers.get("content-type", "").lower()
            if "text/html" in content_type or request.session is not None:
                signed_token = sign_value(generate_token(24), secret, salt="csrf")
                env = request.app.settings.environment if request.app is not None else "development"
                response.set_cookie(
                    self.cookie_name,
                    signed_token,
                    path="/",
                    secure=(env != "development"),
                    httponly=False,
                    samesite="lax",
                )

        return response


class IdempotencyStore:
    """Process-local TTL store backing ``IdempotencyMiddleware`` when Redis is unavailable."""

    def __init__(self) -> None:
        self._entries: dict[str, tuple[float, dict[str, Any]]] = {}
        self._lock = asyncio.Lock()

    async def get(self, key: str) -> dict[str, Any] | None:
        """Return cached idempotency record for ``key`` if present and unexpired."""
        now = time.monotonic()
        async with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            expires_at, payload = entry
            if expires_at <= now:
                self._entries.pop(key, None)
                return None
            return payload

    async def set(self, key: str, value: dict[str, Any], ttl_seconds: int) -> None:
        """Store an idempotency record for ``ttl_seconds``."""
        now = time.monotonic()
        expires_at = now + max(1, ttl_seconds)
        async with self._lock:
            expired_keys = [k for k, (exp, _v) in self._entries.items() if exp <= now]
            for exp_key in expired_keys:
                self._entries.pop(exp_key, None)
            self._entries[key] = (expires_at, value)

    async def delete(self, key: str) -> None:
        """Remove a stored idempotency record."""
        async with self._lock:
            self._entries.pop(key, None)

    async def clear(self) -> None:
        """Clear all cached idempotency records."""
        async with self._lock:
            self._entries.clear()


class IdempotencyMiddleware:
    """Cache and replay mutating responses keyed by ``Idempotency-Key``."""

    def __init__(
        self,
        store: IdempotencyStore | None = None,
        ttl_seconds: int = 86400,
        methods: Iterable[str] = ("POST", "PUT", "PATCH"),
    ) -> None:
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be > 0")
        self.store = store or IdempotencyStore()
        self.ttl_seconds = int(ttl_seconds)
        self.methods = frozenset(m.upper() for m in methods)

    def _cache_key(self, request: Request, key: str) -> str:
        user_pk = getattr(request.user, "pk", None)
        if user_pk is not None:
            scope = f"user:{user_pk}"
        else:
            num_proxies = request.app.settings.num_proxies if request.app is not None else 1
            ip = request.client_ip(num_proxies)
            scope = f"ip:{ip}" if ip else "anon"
        return f"crapload:idemp:{scope}:{key}"

    async def _load_record(self, request: Request, cache_key: str) -> dict[str, Any] | None:
        redis_client = request.app.redis if request.app is not None else None
        if redis_client is not None:
            try:
                raw = await redis_client.get(cache_key)
                if raw is None:
                    return None
                text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    return parsed
                return None
            except Exception:
                pass
        return await self.store.get(cache_key)

    async def _save_record(self, request: Request, cache_key: str, record: dict[str, Any]) -> None:
        redis_client = request.app.redis if request.app is not None else None
        if redis_client is not None:
            try:
                serialized = json.dumps(record, separators=(",", ":"))
                await redis_client.set(cache_key, serialized, ex=self.ttl_seconds)
                return
            except Exception:
                pass
        await self.store.set(cache_key, record, self.ttl_seconds)

    async def __call__(self, request: Request, call_next: CallNext) -> Response:
        if request.method not in self.methods:
            return await call_next(request)

        key = request.headers.get("idempotency-key", "").strip()
        if not key:
            return await call_next(request)

        raw_body = await request.body()
        fingerprint = sha256_hex(f"{request.method}\n{request.path}\n".encode() + raw_body)
        cache_key = self._cache_key(request, key)

        cached = await self._load_record(request, cache_key)
        if cached is not None:
            if cached.get("fingerprint") != fingerprint:
                raise ConflictError("Idempotency-Key reused with different request payload")
            body_bytes = base64.b64decode(cached.get("body", ""))
            headers = [(str(k), str(v)) for k, v in cached.get("headers", ())]
            replayed = Response(
                content=body_bytes,
                status_code=int(cached["status_code"]),
                headers=headers,
            )
            replayed.set_header("X-Idempotent-Replayed", "true")
            return replayed

        response = await call_next(request)
        if response.status_code < 500 and not isinstance(response, StreamingResponse):
            record = {
                "fingerprint": fingerprint,
                "status_code": response.status_code,
                "headers": list(response.headers._items),
                "body": base64.b64encode(response.body).decode("ascii"),
            }
            await self._save_record(request, cache_key, record)
        return response


class BodySizeLimitMiddleware:
    """Reject oversized HTTP request bodies with ``413 Payload Too Large``."""

    def __init__(self, *, max_bytes: int | None = None) -> None:
        self._max_bytes = int(max_bytes) if max_bytes is not None else None

    def _limit(self, request: Request) -> int:
        if self._max_bytes is not None:
            return self._max_bytes
        if request.app is not None:
            return max(1, int(request.app.settings.max_request_body_bytes))
        return 10 * 1024 * 1024

    async def __call__(self, request: Request, call_next: CallNext) -> Response:
        if request.method in _SAFE_METHODS:
            return await call_next(request)

        limit = self._limit(request)
        raw_len = request.headers.get("content-length", "").strip()
        if raw_len:
            try:
                content_len = int(raw_len)
            except ValueError as exc:
                raise BadRequestError("Invalid Content-Length header") from exc
            if content_len > limit:
                return JSONResponse(
                    {
                        "error": f"Request body exceeds maximum size of {limit} bytes",
                        "code": "payload_too_large",
                        "details": {"max_bytes": limit},
                    },
                    status_code=413,
                )

        body = await request.body()
        if len(body) > limit:
            return JSONResponse(
                {
                    "error": f"Request body exceeds maximum size of {limit} bytes",
                    "code": "payload_too_large",
                    "details": {"max_bytes": limit},
                },
                status_code=413,
            )
        return await call_next(request)


class CORSMiddleware:
    """Strict allowlist CORS policy failing closed on ``*`` + credentials."""

    def __init__(
        self,
        *,
        allowed_origins: Sequence[str] | None = None,
        allow_credentials: bool | None = None,
        allow_methods: Sequence[str] = ("GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"),
        allow_headers: Sequence[str] = (
            "Authorization",
            "Content-Type",
            "X-CSRF-Token",
            "Idempotency-Key",
            "X-Workspace-Id",
        ),
        max_age: int = 600,
    ) -> None:
        self._allowed_origins = list(allowed_origins) if allowed_origins is not None else None
        self._allow_credentials = allow_credentials
        self.allow_methods = ", ".join(m.upper() for m in allow_methods)
        self.allow_headers = ", ".join(allow_headers)
        self.max_age = max(0, int(max_age))

    def _config(self, request: Request) -> tuple[list[str], bool]:
        origins = (
            self._allowed_origins
            if self._allowed_origins is not None
            else (
                list(request.app.settings.cors_allowed_origins) if request.app is not None else []
            )
        )
        creds = (
            self._allow_credentials
            if self._allow_credentials is not None
            else (
                bool(request.app.settings.cors_allow_credentials)
                if request.app is not None
                else True
            )
        )
        return origins, creds

    async def __call__(self, request: Request, call_next: CallNext) -> Response:
        origin = request.headers.get("origin", "").strip()
        origins, allow_creds = self._config(request)
        if not origin or not origins:
            return await call_next(request)

        if "*" in origins and allow_creds:
            raise ForbiddenError(
                "Wildcard CORS origin '*' is forbidden when credentials are enabled",
                code="insecure_cors_config",
            )

        is_allowed = "*" in origins or origin in origins
        if request.method == "OPTIONS" and request.headers.get("access-control-request-method"):
            resp = Response(status_code=204 if is_allowed else 403)
        else:
            resp = await call_next(request)

        resp.set_header("Vary", "Origin")
        if is_allowed:
            resp.set_header("Access-Control-Allow-Origin", "*" if "*" in origins else origin)
            if allow_creds:
                resp.set_header("Access-Control-Allow-Credentials", "true")
            if request.method == "OPTIONS":
                resp.set_header("Access-Control-Allow-Methods", self.allow_methods)
                resp.set_header("Access-Control-Allow-Headers", self.allow_headers)
                resp.set_header("Access-Control-Max-Age", str(self.max_age))
        return resp


class MaintenanceMiddleware:
    """Return ``503 Service Unavailable`` while maintenance mode is active."""

    def __init__(
        self,
        *,
        exempt_prefixes: Sequence[str] = ("/api/health", "/api/ping", "/admin"),
        redis_key: str = "crapload:maintenance",
    ) -> None:
        self.exempt_prefixes = tuple(exempt_prefixes)
        self.redis_key = redis_key

    async def _is_maintenance(self, request: Request) -> bool:
        app = request.app
        if app is not None and bool(app.settings.maintenance_mode):
            return True
        redis = app.redis if app is not None else None
        if redis is not None:
            try:
                val = await redis.get(self.redis_key)
                text = val.decode("utf-8") if isinstance(val, bytes) else str(val or "")
                return text.strip().lower() in {"1", "true", "on", "yes"}
            except Exception:
                return False
        return False

    async def __call__(self, request: Request, call_next: CallNext) -> Response:
        if any(request.path.startswith(prefix) for prefix in self.exempt_prefixes):
            return await call_next(request)
        if not await self._is_maintenance(request):
            return await call_next(request)

        accept = request.headers.get("accept", "").lower()
        headers = {"Retry-After": "60"}
        if "text/html" in accept and "application/json" not in accept:
            html = (
                "<!doctype html><html><head><title>Scheduled Maintenance</title>"
                "<style>body{font-family:system-ui,sans-serif;background:#0b1020;color:#e5e7eb;"
                "display:grid;place-items:center;min-height:100vh;margin:0;padding:24px}"
                ".box{max-width:460px;background:#111827;border:1px solid #1f2937;"
                "border-radius:16px;padding:28px;text-align:center}</style></head>"
                "<body><div class='box'><h1>Back Shortly</h1>"
                "<p>Scheduled maintenance is in progress. Please retry in a moment.</p>"
                "</div></body></html>"
            )
            return HTMLResponse(html, status_code=503, headers=headers)
        return JSONResponse(
            {
                "error": "Service temporarily unavailable for maintenance",
                "code": "maintenance_mode",
                "details": {"retry_after": 60},
            },
            status_code=503,
            headers=headers,
        )


class QueryProfilerMiddleware:
    """Profile per-request SQL counts, detect N+1 loops, and set dev trace headers."""

    def __init__(self, *, n1_threshold: int = 3) -> None:
        self.n1_threshold = max(2, int(n1_threshold))

    async def __call__(self, request: Request, call_next: CallNext) -> Response:
        app = request.app
        debug = bool(app.settings.debug) if app is not None else False
        strict = bool(app.settings.strict_n1_check) if app is not None else False
        if not debug and not strict:
            return await call_next(request)

        from crapload.db.profiler import start_request_profiler, stop_request_profiler

        profiler, token = start_request_profiler()
        try:
            response = await call_next(request)
            warnings = profiler.n1_warnings(threshold=self.n1_threshold)
            if warnings:
                summary = "; ".join(f"{w['count']}x {w['normalized_sql']}" for w in warnings)
                _logger.warning(
                    "Detected N+1 SQL query pattern on %s %s: %s",
                    request.method,
                    request.path,
                    summary,
                )
                if strict:
                    raise RuntimeError(f"STRICT_N1_CHECK failed: {summary}")
            if debug:
                response.set_header("X-Crapload-Queries", str(profiler.count))
                response.set_header("X-Crapload-N1-Warnings", str(len(warnings)))
            return response
        finally:
            stop_request_profiler(token)


__all__ = [
    "AllowedHostsMiddleware",
    "BodySizeLimitMiddleware",
    "CORSMiddleware",
    "CSRFMiddleware",
    "CallNext",
    "ExceptionMiddleware",
    "IdempotencyMiddleware",
    "IdempotencyStore",
    "MaintenanceMiddleware",
    "Middleware",
    "QueryProfilerMiddleware",
    "RequestLoggingMiddleware",
    "SecurityHeadersMiddleware",
]
