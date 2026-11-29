"""Inbound webhook signature verification, deduplication, dispatcher, and CBV."""

from __future__ import annotations

import hashlib
import hmac
import inspect
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from crapload.cbv import AllowAny, APIView
from crapload.http.exceptions import (
    BadRequestError,
    ServiceUnavailableError,
    UnauthorizedError,
)
from crapload.http.response import JSONResponse, Response
from crapload.logging import get_logger
from crapload.orm.fields import utc_now
from crapload.orm.queryset import get_default_db
from crapload.utils.crypto import sha256_hex
from crapload.webhooks.models import InboundWebhookEvent

if TYPE_CHECKING:
    from crapload.db.pool import DatabasePool
    from crapload.http.request import Headers, Request

_logger = get_logger("webhooks.inbound")

type WebhookHandler = Callable[[InboundWebhookEvent], Any]
type RequestVerifier = Callable[["Request", bytes], bool | Awaitable[bool]]
type JobEnqueueFn = Callable[[InboundWebhookEvent], Any]


class WebhookSignatureError(UnauthorizedError):
    """Raised when an inbound webhook fails cryptographic signature verification."""

    def __init__(self, detail: str = "Invalid webhook signature") -> None:
        super().__init__(detail, code="invalid_webhook_signature")


def verify_hmac_sha256_signature(
    payload: bytes,
    signature: str,
    secret: str,
    *,
    prefix: str | None = None,
) -> bool:
    """Verify a hex HMAC-SHA256 signature (supports GitHub ``sha256=...`` prefix)."""
    if not secret or not signature or not isinstance(payload, (bytes, bytearray)):
        return False

    candidate = signature.strip()
    if prefix is not None:
        if not candidate.startswith(prefix):
            return False
        candidate = candidate[len(prefix) :]
    elif candidate.startswith("sha256="):
        candidate = candidate[len("sha256=") :]

    expected = hmac.new(secret.encode("utf-8"), bytes(payload), hashlib.sha256).hexdigest()
    return hmac.compare_digest(candidate.lower(), expected.lower())


def parse_timestamped_signature(sig_header: str) -> tuple[int, list[str]]:
    """Parse ``t=<ts>,v1=<hex>[,v1=<hex2>]`` signature header into ``(ts, v1_sigs)``."""
    timestamp: int | None = None
    signatures: list[str] = []

    for part in sig_header.split(","):
        item = part.strip()
        if "=" not in item:
            continue
        key, val = item.split("=", 1)
        key = key.strip()
        val = val.strip()
        if key == "t":
            try:
                timestamp = int(val)
            except ValueError as exc:
                raise ValueError("Invalid timestamp in webhook signature header") from exc
        elif key == "v1" and val:
            signatures.append(val)

    if timestamp is None or not signatures:
        raise ValueError("Malformed timestamped webhook signature header")
    return timestamp, signatures


def verify_timestamped_signature(
    payload: bytes,
    sig_header: str,
    secret: str,
    *,
    tolerance_seconds: int = 300,
    now: int | None = None,
) -> bool:
    """Verify a ``t=<ts>,v1=<hmac>`` webhook signature with replay tolerance."""
    if not secret or not sig_header or not isinstance(payload, (bytes, bytearray)):
        return False
    try:
        timestamp, signatures = parse_timestamped_signature(sig_header)
    except ValueError:
        return False

    current_ts = int(time.time()) if now is None else int(now)
    if tolerance_seconds >= 0 and abs(current_ts - timestamp) > tolerance_seconds:
        return False

    signed_payload = f"{timestamp}.".encode("ascii") + bytes(payload)
    expected = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(sig.lower(), expected.lower()) for sig in signatures)


@dataclass(slots=True)
class _ProviderConfig:
    secret: str
    mode: str = "timestamped"  # "timestamped" | "hmac_sha256" | "github"
    header_name: str | None = None
    tolerance_seconds: int = 300


@dataclass(slots=True)
class _HandlerEntry:
    handler: WebhookHandler
    enqueue: bool = False


def _resolve_db(request: Request, db: DatabasePool | None) -> DatabasePool:
    if db is not None:
        return db
    if request.app is not None and request.app.db is not None:
        return request.app.db
    try:
        return get_default_db()
    except RuntimeError as exc:
        raise ServiceUnavailableError("Database is not configured") from exc


def _extract_event_metadata(
    provider: str,
    payload: dict[str, Any],
    headers: Headers,
    raw_body: bytes,
) -> tuple[str, str]:
    event_id = (
        payload.get("id")
        or payload.get("event_id")
        or headers.get("x-github-delivery")
        or headers.get("x-webhook-id")
        or sha256_hex(raw_body)
    )
    event_type = (
        payload.get("type")
        or payload.get("event_type")
        or payload.get("event")
        or headers.get("x-github-event")
        or headers.get("x-webhook-event")
        or "unknown"
    )
    return str(event_id)[:255], str(event_type)[:128]


class InboundWebhookDispatcher:
    """Verify, deduplicate, persist, and dispatch inbound webhooks to handlers or jobs."""

    def __init__(self, *, enqueue_fn: JobEnqueueFn | None = None) -> None:
        self._providers: dict[str, _ProviderConfig] = {}
        self._verifiers: dict[str, RequestVerifier] = {}
        self._handlers: dict[tuple[str, str], list[_HandlerEntry]] = {}
        self._enqueue_fn = enqueue_fn

    def configure_provider(
        self,
        provider: str,
        secret: str,
        *,
        mode: str = "timestamped",
        header_name: str | None = None,
        tolerance_seconds: int = 300,
    ) -> None:
        """Configure shared-secret signature verification for ``provider``."""
        self._providers[provider] = _ProviderConfig(
            secret=secret,
            mode=mode,
            header_name=header_name,
            tolerance_seconds=tolerance_seconds,
        )

    def register_verifier(self, provider: str, verifier: RequestVerifier) -> None:
        """Register a custom signature verification callable for ``provider``."""
        self._verifiers[provider] = verifier

    def register_handler(
        self,
        provider: str,
        event_type: str,
        handler: WebhookHandler,
        *,
        enqueue: bool = False,
    ) -> WebhookHandler:
        """Register a handler (or queued job handler) for ``(provider, event_type)``."""
        self._handlers.setdefault((provider, event_type), []).append(
            _HandlerEntry(handler=handler, enqueue=enqueue)
        )
        return handler

    def on(
        self,
        provider: str,
        event_type: str = "*",
        *,
        enqueue: bool = False,
    ) -> Callable[[WebhookHandler], WebhookHandler]:
        """Decorator registering a webhook handler for ``(provider, event_type)``."""

        def decorator(fn: WebhookHandler) -> WebhookHandler:
            return self.register_handler(provider, event_type, fn, enqueue=enqueue)

        return decorator

    async def verify_request(self, provider: str, request: Request, raw_body: bytes) -> bool:
        """Verify request authenticity for ``provider``."""
        custom = self._verifiers.get(provider)
        if custom is not None:
            result = custom(request, raw_body)
            if inspect.isawaitable(result):
                result = await result
            return bool(result)

        cfg = self._providers.get(provider)
        if cfg is None or not cfg.secret:
            return False

        if cfg.mode == "github":
            header = request.headers.get(cfg.header_name or "x-hub-signature-256", "")
            return verify_hmac_sha256_signature(raw_body, header, cfg.secret, prefix="sha256=")

        if cfg.mode == "hmac_sha256":
            header = (
                request.headers.get(cfg.header_name, "")
                if cfg.header_name
                else (
                    request.headers.get("x-hub-signature-256", "")
                    or request.headers.get("x-signature-256", "")
                    or request.headers.get("x-webhook-signature", "")
                )
            )
            return verify_hmac_sha256_signature(raw_body, header, cfg.secret)

        header = (
            request.headers.get(cfg.header_name, "")
            if cfg.header_name
            else (
                request.headers.get("x-webhook-signature", "")
                or request.headers.get("stripe-signature", "")
            )
        )
        return verify_timestamped_signature(
            raw_body,
            header,
            cfg.secret,
            tolerance_seconds=cfg.tolerance_seconds,
        )

    async def _enqueue_event(
        self,
        event: InboundWebhookEvent,
        *,
        job_queue: Any = None,
        handler: WebhookHandler | None = None,
    ) -> bool:
        if job_queue is not None and hasattr(job_queue, "enqueue"):
            res = job_queue.enqueue(
                handler or "webhooks.process_inbound",
                event_id=event.pk,
                provider=event.provider,
                event_type=event.event_type,
                payload=event.payload,
            )
            if inspect.isawaitable(res):
                await res
            return True

        if self._enqueue_fn is not None:
            res = self._enqueue_fn(event)
            if inspect.isawaitable(res):
                await res
            return True

        return False

    async def dispatch(
        self,
        provider: str,
        request: Request,
        *,
        db: DatabasePool | None = None,
        job_queue: Any = None,
    ) -> tuple[InboundWebhookEvent, bool]:
        """Verify, deduplicate, persist, and process an inbound webhook request.

        Returns ``(event, is_duplicate)``.
        """
        raw_body = await request.body()
        if not await self.verify_request(provider, request, raw_body):
            raise WebhookSignatureError()

        try:
            parsed = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise BadRequestError("Invalid webhook JSON payload") from exc

        if not isinstance(parsed, dict):
            raise BadRequestError("Webhook payload must be a JSON object")

        resolved_db = _resolve_db(request, db)
        event_id, event_type = _extract_event_metadata(provider, parsed, request.headers, raw_body)

        existing = await InboundWebhookEvent.objects.filter(
            provider=provider,
            event_id=event_id,
        ).first(db=resolved_db)
        if existing is not None:
            return existing, True

        event = await InboundWebhookEvent.objects.create(
            db=resolved_db,
            provider=provider,
            event_id=event_id,
            event_type=event_type,
            payload=parsed,
            signature_valid=True,
            status="received",
        )

        entries = [
            *self._handlers.get((provider, event_type), ()),
            *self._handlers.get((provider, "*"), ()),
        ]

        if not entries:
            if await self._enqueue_event(event, job_queue=job_queue):
                event.status = "queued"
                await event.save(db=resolved_db)
            return event, False

        try:
            any_queued = False
            any_ran = False
            for entry in entries:
                if entry.enqueue:
                    queued = await self._enqueue_event(
                        event, job_queue=job_queue, handler=entry.handler
                    )
                    if queued:
                        any_queued = True
                        continue
                outcome = entry.handler(event)
                if inspect.isawaitable(outcome):
                    await outcome
                any_ran = True

            if any_ran:
                event.status = "processed"
                event.processed_at = utc_now()
            elif any_queued:
                event.status = "queued"
            await event.save(db=resolved_db)
        except Exception:
            event.status = "failed"
            await event.save(db=resolved_db)
            _logger.exception(
                "Inbound webhook handler failed",
                extra={"provider": provider, "event_id": event_id, "event_type": event_type},
            )
            raise

        return event, False


default_webhook_dispatcher = InboundWebhookDispatcher()


class InboundWebhookView(APIView):
    """Public CBV accepting signed inbound webhooks with Postgres deduplication."""

    permission_classes = (AllowAny,)
    dispatcher: InboundWebhookDispatcher | None = None
    provider: str | None = None
    job_queue: Any = None

    def get_dispatcher(self, request: Request) -> InboundWebhookDispatcher:
        """Resolve the active ``InboundWebhookDispatcher``."""
        if self.dispatcher is not None:
            return self.dispatcher
        app_dispatcher = (
            getattr(request.app, "webhook_dispatcher", None) if request.app is not None else None
        )
        if app_dispatcher is not None:
            return app_dispatcher
        return default_webhook_dispatcher

    async def post(self, request: Request, **kwargs: Any) -> Response:
        """Verify signature, dedupe, record, and dispatch an inbound webhook."""
        provider = str(
            kwargs.get("provider")
            or request.path_params.get("provider")
            or self.provider
            or "default"
        )
        dispatcher = self.get_dispatcher(request)
        job_queue = self.job_queue or (
            getattr(request.app, "jobs", None) if request.app is not None else None
        )
        event, duplicate = await dispatcher.dispatch(
            provider,
            request,
            job_queue=job_queue,
        )
        return JSONResponse(
            {
                "received": True,
                "duplicate": duplicate,
                "event_id": event.event_id,
                "event_type": event.event_type,
                "status": event.status,
            },
            status_code=200,
        )


__all__ = [
    "InboundWebhookDispatcher",
    "InboundWebhookView",
    "WebhookSignatureError",
    "default_webhook_dispatcher",
    "parse_timestamped_signature",
    "verify_hmac_sha256_signature",
    "verify_timestamped_signature",
]
