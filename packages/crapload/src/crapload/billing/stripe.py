"""Async Stripe REST API client (pooled ``httpx``) and webhook signature verification."""

from __future__ import annotations

import hashlib
import hmac
import inspect
import json
import time
import urllib.parse
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

import httpx

from crapload.http.client import get_shared_http_client
from crapload.webhooks.inbound import parse_timestamped_signature

type StripeTransport = Callable[
    [str, str, dict[str, str], bytes | None, float],
    tuple[int, str] | Awaitable[tuple[int, str]],
]


class StripeError(Exception):
    """Raised when the Stripe REST API returns an error response."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        code: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        self.status_code = status_code
        self.code = code
        self.payload = payload
        super().__init__(message)


class StripeSignatureError(ValueError):
    """Raised when ``Stripe-Signature`` verification or timestamp check fails."""


def _flatten_form_pairs(
    value: Any,
    prefix: str,
    pairs: list[tuple[str, str]],
) -> None:
    if value is None:
        return
    if isinstance(value, bool):
        pairs.append((prefix, "true" if value else "false"))
        return
    if isinstance(value, Mapping):
        for key, item in value.items():
            sub_prefix = f"{prefix}[{key}]" if prefix else str(key)
            _flatten_form_pairs(item, sub_prefix, pairs)
        return
    if isinstance(value, (list, tuple)):
        for idx, item in enumerate(value):
            item_prefix = f"{prefix}[]" if prefix == "expand" else f"{prefix}[{idx}]"
            _flatten_form_pairs(item, item_prefix, pairs)
        return
    pairs.append((prefix, str(value)))


def _form_encode(data: Mapping[str, Any]) -> bytes:
    """Encode nested dicts and lists into Stripe's ``application/x-www-form-urlencoded`` format."""
    pairs: list[tuple[str, str]] = []
    _flatten_form_pairs(data, "", pairs)
    return urllib.parse.urlencode(pairs).encode("utf-8")


def verify_stripe_signature(
    payload: bytes,
    sig_header: str,
    secret: str,
    *,
    tolerance_seconds: int = 300,
    now: int | None = None,
) -> dict[str, Any]:
    """Verify ``Stripe-Signature`` HMAC-SHA256 + timestamp tolerance and return parsed JSON."""
    if not secret:
        raise StripeSignatureError("Stripe webhook secret is not configured")
    if not sig_header:
        raise StripeSignatureError("Missing Stripe-Signature header")
    if not isinstance(payload, (bytes, bytearray)):
        raise StripeSignatureError("Stripe webhook payload must be bytes")

    try:
        timestamp, signatures = parse_timestamped_signature(sig_header)
    except ValueError as exc:
        raise StripeSignatureError(str(exc)) from exc

    current_ts = int(time.time()) if now is None else int(now)
    if tolerance_seconds >= 0 and abs(current_ts - timestamp) > tolerance_seconds:
        raise StripeSignatureError("Stripe webhook signature timestamp outside tolerance")

    signed_payload = f"{timestamp}.".encode("ascii") + bytes(payload)
    expected = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(sig.lower(), expected.lower()) for sig in signatures):
        raise StripeSignatureError("Stripe webhook signature mismatch")

    try:
        parsed = json.loads(bytes(payload).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise StripeSignatureError("Invalid Stripe webhook JSON payload") from exc
    if not isinstance(parsed, dict):
        raise StripeSignatureError("Stripe webhook payload must be a JSON object")
    return parsed


async def _httpx_request(
    method: str,
    url: str,
    headers: dict[str, str],
    body: bytes | None,
    timeout: float,
    *,
    client: httpx.AsyncClient | None = None,
) -> tuple[int, str]:
    active_client = client or get_shared_http_client()
    resp = await active_client.request(
        method,
        url,
        headers=headers,
        content=body,
        timeout=timeout,
    )
    return int(resp.status_code), resp.text


class StripeClient:
    """Async pooled ``httpx`` client for the Stripe REST API."""

    def __init__(
        self,
        api_key: str,
        webhook_secret: str = "",
        api_base: str = "https://api.stripe.com/v1",
        *,
        timeout: float = 15.0,
        transport: StripeTransport | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.api_key = api_key
        self.webhook_secret = webhook_secret
        self.api_base = api_base.rstrip("/")
        self.timeout = float(timeout)
        self._transport = transport
        self._http_client = http_client

    async def _request(
        self,
        method: str,
        endpoint: str,
        data: Mapping[str, Any] | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        if not self.api_key:
            raise StripeError("Stripe API key is not configured")

        url = f"{self.api_base}/{endpoint.lstrip('/')}"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "application/json",
            "User-Agent": "crapload-stripe/1.0",
        }
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key

        body: bytes | None = None
        if data is not None:
            encoded = _form_encode(data)
            if method.upper() == "GET":
                if encoded:
                    url = f"{url}?{encoded.decode('utf-8')}"
            else:
                headers["Content-Type"] = "application/x-www-form-urlencoded"
                body = encoded

        if self._transport is not None:
            res = self._transport(method.upper(), url, headers, body, self.timeout)
            if inspect.isawaitable(res):
                res = await res
            status_code, raw_body = res
        else:
            status_code, raw_body = await _httpx_request(
                method.upper(),
                url,
                headers,
                body,
                self.timeout,
                client=self._http_client,
            )

        parsed: dict[str, Any] = {}
        if raw_body.strip():
            try:
                loaded = json.loads(raw_body)
                if isinstance(loaded, dict):
                    parsed = loaded
            except json.JSONDecodeError:
                parsed = {}

        if status_code >= 400:
            err = parsed.get("error") if isinstance(parsed.get("error"), dict) else {}
            message = str(err.get("message") or raw_body or f"Stripe HTTP {status_code}")
            raise StripeError(
                message,
                status_code=status_code,
                code=err.get("code"),
                payload=parsed or None,
            )
        return parsed

    def verify_webhook(
        self,
        payload: bytes,
        sig_header: str,
        *,
        tolerance_seconds: int = 300,
    ) -> dict[str, Any]:
        """Verify an incoming Stripe webhook using this client's ``webhook_secret``."""
        return verify_stripe_signature(
            payload,
            sig_header,
            self.webhook_secret,
            tolerance_seconds=tolerance_seconds,
        )

    async def create_customer(
        self,
        *,
        email: str = "",
        name: str = "",
        metadata: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        **extra: Any,
    ) -> dict[str, Any]:
        """Create a Stripe Customer object."""
        payload: dict[str, Any] = dict(extra)
        if email:
            payload["email"] = email
        if name:
            payload["name"] = name
        if metadata:
            payload["metadata"] = metadata
        return await self._request("POST", "/customers", payload, idempotency_key=idempotency_key)

    async def create_checkout_session(
        self,
        *,
        mode: str = "subscription",
        success_url: str,
        cancel_url: str,
        customer: str,
        line_items: list[dict[str, Any]] | None = None,
        price_id: str | None = None,
        quantity: int = 1,
        trial_period_days: int | None = None,
        allow_promotion_codes: bool | None = None,
        metadata: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        **extra: Any,
    ) -> dict[str, Any]:
        """Create a Stripe Checkout Session bound to an existing ``customer``."""
        if not customer or not str(customer).strip():
            raise ValueError(
                "create_checkout_session requires a bound stripe_customer_id; "
                "call get_or_create_stripe_customer first"
            )

        payload: dict[str, Any] = {
            "mode": mode,
            "customer": str(customer).strip(),
            "success_url": success_url,
            "cancel_url": cancel_url,
            **extra,
        }

        if line_items is not None:
            payload["line_items"] = line_items
        elif price_id:
            payload["line_items"] = [{"price": price_id, "quantity": quantity}]

        if mode == "subscription" and trial_period_days is not None and trial_period_days > 0:
            sub_data = dict(payload.get("subscription_data") or {})
            sub_data.setdefault("trial_period_days", int(trial_period_days))
            payload["subscription_data"] = sub_data

        if allow_promotion_codes is not None:
            payload["allow_promotion_codes"] = allow_promotion_codes
        if metadata:
            payload["metadata"] = metadata

        return await self._request(
            "POST",
            "/checkout/sessions",
            payload,
            idempotency_key=idempotency_key,
        )

    async def create_payment_intent(
        self,
        *,
        amount: int,
        currency: str = "usd",
        customer: str | None = None,
        metadata: dict[str, Any] | None = None,
        automatic_payment_methods: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        **extra: Any,
    ) -> dict[str, Any]:
        """Create a Stripe PaymentIntent for custom one-time payments."""
        payload: dict[str, Any] = {
            "amount": int(amount),
            "currency": currency.lower(),
            **extra,
        }
        if customer:
            payload["customer"] = customer
        if metadata:
            payload["metadata"] = metadata
        if automatic_payment_methods is not None:
            payload["automatic_payment_methods"] = automatic_payment_methods
        return await self._request(
            "POST",
            "/payment_intents",
            payload,
            idempotency_key=idempotency_key,
        )

    async def create_portal_session(
        self,
        *,
        customer: str,
        return_url: str,
        idempotency_key: str | None = None,
        **extra: Any,
    ) -> dict[str, Any]:
        """Create a Stripe Billing Portal session for self-service management."""
        payload: dict[str, Any] = {
            "customer": customer,
            "return_url": return_url,
            **extra,
        }
        return await self._request(
            "POST",
            "/billing_portal/sessions",
            payload,
            idempotency_key=idempotency_key,
        )

    async def get_subscription(self, subscription_id: str) -> dict[str, Any]:
        """Retrieve a Stripe Subscription by ID."""
        return await self._request("GET", f"/subscriptions/{subscription_id}")

    async def list_subscriptions(
        self,
        customer: str,
        *,
        limit: int = 1,
        status: str = "all",
        expand: Sequence[str] | None = ("data.default_payment_method",),
    ) -> dict[str, Any]:
        """List Stripe Subscriptions for ``customer`` (used by authoritative state sync)."""
        query: dict[str, Any] = {
            "customer": customer,
            "limit": int(limit),
            "status": status,
        }
        if expand:
            query["expand"] = list(expand)
        return await self._request("GET", "/subscriptions", query)

    async def update_subscription(
        self,
        subscription_id: str,
        *,
        price_id: str | None = None,
        item_id: str | None = None,
        quantity: int | None = None,
        proration_behavior: str | None = None,
        cancel_at_period_end: bool | None = None,
        metadata: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        **extra: Any,
    ) -> dict[str, Any]:
        """Update plan, seat quantity, proration, or renewal state on a Stripe Subscription."""
        payload: dict[str, Any] = dict(extra)
        if "items" not in payload and (price_id is not None or quantity is not None):
            item: dict[str, Any] = {}
            if item_id is not None:
                item["id"] = item_id
            if price_id is not None:
                item["price"] = price_id
            if quantity is not None:
                item["quantity"] = int(quantity)
            payload["items"] = [item]

        if proration_behavior is not None:
            payload["proration_behavior"] = proration_behavior
        if cancel_at_period_end is not None:
            payload["cancel_at_period_end"] = cancel_at_period_end
        if metadata is not None:
            payload["metadata"] = metadata

        return await self._request(
            "POST",
            f"/subscriptions/{subscription_id}",
            payload,
            idempotency_key=idempotency_key,
        )

    async def cancel_subscription(
        self,
        subscription_id: str,
        *,
        at_period_end: bool = False,
        idempotency_key: str | None = None,
        **extra: Any,
    ) -> dict[str, Any]:
        """Cancel a Stripe Subscription immediately or at period end."""
        if at_period_end:
            return await self.update_subscription(
                subscription_id,
                cancel_at_period_end=True,
                idempotency_key=idempotency_key,
                **extra,
            )
        return await self._request(
            "DELETE",
            f"/subscriptions/{subscription_id}",
            extra or None,
            idempotency_key=idempotency_key,
        )

    async def create_meter_event(
        self,
        *,
        event_name: str,
        stripe_customer_id: str | None = None,
        customer_id: str | None = None,
        value: int | float | str = 1,
        identifier: str | None = None,
        timestamp: int | None = None,
        idempotency_key: str | None = None,
        **extra: Any,
    ) -> dict[str, Any]:
        """Record a Stripe Billing Meter Event for usage-based billing."""
        cust = stripe_customer_id or customer_id
        meter_payload = dict(extra.pop("payload", {}) or {})
        if cust:
            meter_payload.setdefault("stripe_customer_id", cust)
        meter_payload.setdefault("value", str(value))

        payload: dict[str, Any] = {
            "event_name": event_name,
            "payload": meter_payload,
            **extra,
        }
        if identifier:
            payload["identifier"] = identifier
        if timestamp is not None:
            payload["timestamp"] = int(timestamp)
        return await self._request(
            "POST",
            "/billing/meter_events",
            payload,
            idempotency_key=idempotency_key or identifier,
        )

    async def refund_payment_intent(
        self,
        payment_intent_id: str,
        *,
        amount: int | None = None,
        reason: str | None = None,
        metadata: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        **extra: Any,
    ) -> dict[str, Any]:
        """Issue a full or partial refund for a Stripe PaymentIntent."""
        payload: dict[str, Any] = {
            "payment_intent": payment_intent_id,
            **extra,
        }
        if amount is not None:
            payload["amount"] = int(amount)
        if reason is not None:
            payload["reason"] = reason
        if metadata is not None:
            payload["metadata"] = metadata
        return await self._request("POST", "/refunds", payload, idempotency_key=idempotency_key)


__all__ = [
    "StripeClient",
    "StripeError",
    "StripeSignatureError",
    "_form_encode",
    "verify_stripe_signature",
]
