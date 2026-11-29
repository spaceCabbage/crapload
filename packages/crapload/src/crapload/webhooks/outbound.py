"""Outbound webhook SSRF protection, HMAC signing, and exponential-backoff delivery."""

from __future__ import annotations

import hashlib
import hmac
import inspect
import ipaddress
import json
import socket
import time
from collections.abc import Awaitable, Callable, Sequence
from datetime import timedelta
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

import httpx

from crapload.http.client import get_shared_http_client
from crapload.logging import get_logger
from crapload.orm.fields import utc_now
from crapload.orm.queryset import get_default_db
from crapload.webhooks.models import WebhookDelivery, WebhookEndpoint

if TYPE_CHECKING:
    from crapload.db.pool import DatabasePool

_logger = get_logger("webhooks.outbound")

DEFAULT_RETRY_BACKOFF: tuple[int, ...] = (10, 60, 300, 1800)

_BLOCKED_HOSTNAMES = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "metadata",
        "metadata.google.internal",
        "metadata.goog",
        "169.254.169.254",
        "100.100.100.200",
    }
)
_BLOCKED_SUFFIXES = (".localhost", ".local", ".internal")

type OutboundTransport = Callable[
    [str, bytes, dict[str, str], float],
    tuple[int, str] | Awaitable[tuple[int, str]],
]


def _check_ip_allowed(raw_ip: str, *, allow_private: bool) -> None:
    if allow_private:
        return
    cleaned = raw_ip.split("%", 1)[0]
    ip = ipaddress.ip_address(cleaned)
    candidates = [ip]
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        candidates.append(mapped)

    for addr in candidates:
        if (
            addr.is_private
            or addr.is_loopback
            or addr.is_link_local
            or addr.is_multicast
            or addr.is_reserved
            or addr.is_unspecified
        ):
            raise ValueError(f"Webhook URL resolves to disallowed IP address: {raw_ip}")


def validate_webhook_url(
    url: str,
    *,
    allow_private: bool = False,
    strict_dns: bool = False,
) -> str:
    """Validate an outbound webhook URL and block SSRF targets unless ``allow_private=True``."""
    if not isinstance(url, str) or not url.strip():
        raise ValueError("Webhook URL must be a non-empty string")

    parsed = urlparse(url.strip())
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        raise ValueError(
            f"Unsupported webhook URL scheme {parsed.scheme!r}; expected http or https"
        )

    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        raise ValueError("Webhook URL must include a hostname")

    if not allow_private:
        if hostname in _BLOCKED_HOSTNAMES or hostname.endswith(_BLOCKED_SUFFIXES):
            raise ValueError(f"Webhook hostname {hostname!r} is disallowed")

        try:
            ipaddress.ip_address(hostname)
        except ValueError:
            try:
                infos = socket.getaddrinfo(
                    hostname, parsed.port or (443 if scheme == "https" else 80)
                )
            except OSError as exc:
                if strict_dns:
                    raise ValueError(f"Unable to resolve webhook hostname {hostname!r}") from exc
                infos = []
            for info in infos:
                sockaddr = info[4]
                if sockaddr:
                    _check_ip_allowed(str(sockaddr[0]), allow_private=False)
        else:
            _check_ip_allowed(hostname, allow_private=False)

    return url.strip()


def sign_webhook_payload(
    payload_bytes: bytes,
    secret: str,
    timestamp: int | None = None,
    *,
    header_name: str = "X-Webhook-Signature",
) -> tuple[str, str]:
    """Sign ``payload_bytes`` and return ``(header_name, 't=<ts>,v1=<hmac>')``."""
    ts = int(time.time()) if timestamp is None else int(timestamp)
    signed = f"{ts}.".encode("ascii") + bytes(payload_bytes)
    digest = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    return header_name, f"t={ts},v1={digest}"


async def _httpx_post(
    url: str,
    body_bytes: bytes,
    headers: dict[str, str],
    timeout: float,
    *,
    client: httpx.AsyncClient | None = None,
) -> tuple[int, str]:
    active_client = client or get_shared_http_client()
    resp = await active_client.post(
        url,
        content=body_bytes,
        headers=headers,
        timeout=timeout,
    )
    return int(resp.status_code), resp.text[:4096]


class OutboundWebhookService:
    """Deliver outbound webhooks with SSRF protection, HMAC signatures, and backoff retries."""

    def __init__(
        self,
        *,
        retry_delays: Sequence[int] = DEFAULT_RETRY_BACKOFF,
        allow_private: bool = False,
        timeout_seconds: float = 10.0,
        header_name: str = "X-Webhook-Signature",
        transport: OutboundTransport | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.retry_delays = tuple(int(d) for d in retry_delays)
        self.allow_private = allow_private
        self.timeout_seconds = float(timeout_seconds)
        self.header_name = header_name
        self._transport = transport
        self._http_client = http_client

    def next_retry_delay(self, attempts: int) -> int | None:
        """Return backoff delay in seconds for ``attempts`` (>= 1), or None when exhausted."""
        idx = attempts - 1
        if 0 <= idx < len(self.retry_delays):
            return self.retry_delays[idx]
        return None

    async def _send(
        self,
        url: str,
        body_bytes: bytes,
        headers: dict[str, str],
    ) -> tuple[int | None, str]:
        if self._transport is not None:
            result = self._transport(url, body_bytes, headers, self.timeout_seconds)
            if inspect.isawaitable(result):
                result = await result
            status_code, body = result
            return int(status_code), str(body)
        return await _httpx_post(
            url,
            body_bytes,
            headers,
            self.timeout_seconds,
            client=self._http_client,
        )

    async def deliver_to_endpoint(
        self,
        endpoint: WebhookEndpoint,
        event_type: str,
        payload: dict[str, Any],
        *,
        db: DatabasePool | None = None,
        delivery: WebhookDelivery | None = None,
    ) -> WebhookDelivery:
        """Attempt delivery of ``event_type`` to ``endpoint`` and persist ``WebhookDelivery``."""
        pool = db
        if pool is None:
            try:
                pool = get_default_db()
            except RuntimeError:
                pool = None

        if delivery is None:
            delivery = WebhookDelivery(
                endpoint=endpoint,
                event_type=event_type,
                payload=dict(payload),
                attempts=0,
                success=False,
            )

        validate_webhook_url(endpoint.url, allow_private=self.allow_private)

        body_bytes = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        sig_header_name, sig_header_val = sign_webhook_payload(
            body_bytes,
            endpoint.secret,
            header_name=self.header_name,
        )
        headers = {
            "Content-Type": "application/json",
            "User-Agent": "crapload-webhooks/1.0",
            "X-Webhook-Event": event_type,
            "X-Webhook-Delivery": str(delivery.pk or ""),
            sig_header_name: sig_header_val,
        }

        delivery.attempts = int(delivery.attempts) + 1
        status_code: int | None = None
        response_body = ""
        try:
            status_code, response_body = await self._send(endpoint.url, body_bytes, headers)
            succeeded = status_code is not None and 200 <= status_code < 300
        except Exception as exc:
            succeeded = False
            response_body = str(exc)[:4096]

        delivery.status_code = status_code
        delivery.response_body = response_body[:4096]
        delivery.success = succeeded
        if succeeded:
            delivery.next_retry_at = None
        else:
            delay = self.next_retry_delay(delivery.attempts)
            delivery.next_retry_at = (
                utc_now() + timedelta(seconds=delay) if delay is not None else None
            )

        if pool is not None:
            await delivery.save(db=pool)
        return delivery

    async def deliver_event(
        self,
        event_type: str,
        payload: dict[str, Any],
        *,
        workspace_id: str | None = None,
        owner_id: str | None = None,
        db: DatabasePool | None = None,
    ) -> list[WebhookDelivery]:
        """Deliver ``event_type`` to all matching active ``WebhookEndpoint`` records."""
        pool = db or get_default_db()
        qs = WebhookEndpoint.objects.filter(is_active=True)
        if workspace_id is not None:
            qs = qs.filter(workspace_id=workspace_id)
        if owner_id is not None:
            qs = qs.filter(owner_id=owner_id)

        endpoints = await qs.all(db=pool)
        deliveries: list[WebhookDelivery] = []
        for endpoint in endpoints:
            if not endpoint.subscribes_to(event_type):
                continue
            try:
                delivery = await self.deliver_to_endpoint(
                    endpoint,
                    event_type,
                    payload,
                    db=pool,
                )
                deliveries.append(delivery)
            except Exception as exc:
                _logger.warning(
                    "Outbound webhook delivery rejected",
                    extra={"endpoint_id": endpoint.pk, "error": str(exc)},
                )
        return deliveries

    async def retry_due_deliveries(
        self, *, db: DatabasePool | None = None
    ) -> list[WebhookDelivery]:
        """Re-attempt all failed ``WebhookDelivery`` records whose ``next_retry_at`` is due."""
        pool = db or get_default_db()
        now = utc_now()
        due = (
            await WebhookDelivery.objects.filter(success=False, next_retry_at__lte=now)
            .select_related("endpoint")
            .all(db=pool)
        )
        results: list[WebhookDelivery] = []
        for delivery in due:
            endpoint = delivery.endpoint
            if endpoint is None and delivery.endpoint_id:
                endpoint = await WebhookEndpoint.objects.filter(id=delivery.endpoint_id).first(
                    db=pool
                )
            if endpoint is None or not endpoint.is_active:
                delivery.next_retry_at = None
                await delivery.save(db=pool)
                continue
            results.append(
                await self.deliver_to_endpoint(
                    endpoint,
                    delivery.event_type,
                    delivery.payload,
                    db=pool,
                    delivery=delivery,
                )
            )
        return results


__all__ = [
    "DEFAULT_RETRY_BACKOFF",
    "OutboundWebhookService",
    "sign_webhook_payload",
    "validate_webhook_url",
]
