"""Web Push subscriptions, pure-Python VAPID ES256 JWT generation, and push delivery."""

from __future__ import annotations

import asyncio
import base64
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from crapload.auth.passkeys import (
    b64url_decode,
    b64url_encode,
    generate_p256_keypair,
    sign_es256,
)
from crapload.auth.sessions import _resolve_default_db_or_none
from crapload.cbv import APIView, IsAuthenticated
from crapload.config import Settings
from crapload.http.exceptions import BadRequestError, ServiceUnavailableError, ValidationFailedError
from crapload.http.response import JSONResponse, Response
from crapload.orm import BaseModel, Field, ForeignKey
from crapload.rbac.models import User

if TYPE_CHECKING:
    from crapload.http.request import Request


class PushSubscription(BaseModel):
    """Stored browser Web Push subscription tied to a ``User``."""

    user: User = ForeignKey(User, on_delete="CASCADE")
    endpoint: str = Field(unique=True, max_length=1024, python_type=str)
    p256dh: str = Field(max_length=255, python_type=str)
    auth_secret: str = Field(max_length=255, python_type=str)


def generate_vapid_keypair() -> tuple[str, str]:
    """Generate a P-256 VAPID keypair returning ``(public_key_b64url, private_key_b64url)``."""
    pub_raw, priv_raw = generate_p256_keypair()
    return b64url_encode(pub_raw), b64url_encode(priv_raw)


def _parse_vapid_private_scalar(private_key: str) -> int:
    """Parse a 32-byte base64url VAPID scalar or PEM/DER EC private key into an integer."""
    cleaned = private_key.strip()
    if not cleaned:
        raise ValueError("VAPID private key is empty")

    if "BEGIN" in cleaned and "PRIVATE KEY" in cleaned:
        lines = [line.strip() for line in cleaned.splitlines() if not line.startswith("-----")]
        der = base64.b64decode("".join(lines))
        # SEC1 ECPrivateKey contains 0x04 0x20 <32-byte scalar>
        marker = b"\x04\x20"
        idx = der.find(marker)
        if idx == -1 or idx + 34 > len(der):
            raise ValueError("Unable to extract P-256 private scalar from PEM key")
        return int.from_bytes(der[idx + 2 : idx + 34], "big")

    raw = b64url_decode(cleaned)
    if len(raw) == 32:
        return int.from_bytes(raw, "big")
    if len(raw) > 32:
        idx = raw.find(b"\x04\x20")
        if idx != -1 and idx + 34 <= len(raw):
            return int.from_bytes(raw[idx + 2 : idx + 34], "big")
    raise ValueError("VAPID private key must be a 32-byte base64url scalar or EC PEM")


def _send_http_post(
    url: str,
    *,
    body: bytes,
    headers: dict[str, str],
    timeout: float = 10.0,
) -> int:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(resp.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)
    except (urllib.error.URLError, TimeoutError) as exc:
        raise ServiceUnavailableError(
            "Web Push endpoint unreachable", code="push_delivery_failed"
        ) from exc


class WebPushService:
    """Pure-Python RFC 8292 VAPID ES256 JWT signer and Web Push HTTP helper."""

    def __init__(
        self,
        *,
        public_key: str = "",
        private_key: str = "",
        subject: str = "",
    ) -> None:
        self.public_key = public_key.strip()
        self.private_key = private_key.strip()
        self.subject = subject.strip() or "mailto:noreply@localhost"

    @classmethod
    def from_settings(cls, settings: Settings) -> WebPushService:
        """Construct ``WebPushService`` from ``Settings``."""
        return cls(
            public_key=settings.vapid_public_key,
            private_key=settings.vapid_private_key,
            subject=settings.vapid_subject or f"mailto:{settings.default_from_email}",
        )

    def generate_vapid_jwt(
        self,
        audience: str,
        subject: str | None = None,
        *,
        expiration_seconds: int = 43200,
    ) -> str:
        """Generate a signed ES256 VAPID JWT for ``audience`` (origin URL)."""
        if not self.private_key:
            raise ValueError("VAPID private key is not configured")
        scalar = _parse_vapid_private_scalar(self.private_key)
        header = {"typ": "JWT", "alg": "ES256"}
        claims = {
            "aud": audience,
            "exp": int(time.time()) + int(expiration_seconds),
            "sub": (subject or self.subject).strip(),
        }
        header_b64 = b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
        claims_b64 = b64url_encode(json.dumps(claims, separators=(",", ":")).encode("utf-8"))
        signing_input = f"{header_b64}.{claims_b64}".encode("ascii")
        sig = sign_es256(signing_input, scalar)
        return f"{header_b64}.{claims_b64}.{b64url_encode(sig)}"

    def build_vapid_headers(
        self,
        endpoint: str,
        *,
        expiration_seconds: int = 43200,
    ) -> dict[str, str]:
        """Build RFC 8292 ``Authorization`` VAPID headers for a push ``endpoint`` URL."""
        if not self.public_key:
            raise ValueError("VAPID public key is not configured")
        parsed = urllib.parse.urlsplit(endpoint)
        if not parsed.scheme or not parsed.netloc:
            raise ValueError(f"Invalid push endpoint URL: {endpoint!r}")
        audience = f"{parsed.scheme}://{parsed.netloc}"
        token = self.generate_vapid_jwt(audience, expiration_seconds=expiration_seconds)
        return {
            "Authorization": f"vapid t={token}, k={self.public_key}",
        }

    async def send_push(
        self,
        subscription: PushSubscription | Mapping[str, Any],
        payload: dict[str, Any] | str | bytes,
        *,
        ttl: int = 86400,
        timeout: float = 10.0,
    ) -> int:
        """Deliver a Web Push HTTP POST request with VAPID headers."""
        endpoint = (
            subscription["endpoint"] if isinstance(subscription, Mapping) else subscription.endpoint
        )
        if isinstance(payload, bytes):
            body = payload
            content_type = "application/octet-stream"
        elif isinstance(payload, str):
            body = payload.encode("utf-8")
            content_type = "text/plain; charset=utf-8"
        else:
            body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
            content_type = "application/json"

        headers = self.build_vapid_headers(str(endpoint))
        headers["TTL"] = str(int(ttl))
        headers["Content-Type"] = content_type
        return await asyncio.to_thread(
            _send_http_post,
            str(endpoint),
            body=body,
            headers=headers,
            timeout=timeout,
        )


class PushSubscribeView(APIView):
    """Register or remove Web Push browser subscriptions for the authenticated user."""

    permission_classes = (IsAuthenticated,)

    async def post(self, request: Request, **kwargs: Any) -> Response:
        app = request.app
        db = _resolve_default_db_or_none(app.db if app is not None else None)
        if db is None:
            raise ServiceUnavailableError("Database is not configured")

        data = await request.json()
        if not isinstance(data, dict):
            raise BadRequestError("Request body must be a JSON object")

        endpoint = str(data.get("endpoint") or "").strip()
        keys = data.get("keys") if isinstance(data.get("keys"), dict) else {}
        p256dh = str(data.get("p256dh") or keys.get("p256dh") or "").strip()
        auth_secret = str(data.get("auth_secret") or keys.get("auth") or "").strip()

        errors: dict[str, list[str]] = {}
        if not endpoint or not endpoint.startswith(("https://", "http://")):
            errors["endpoint"] = ["Valid push subscription endpoint URL is required"]
        if not p256dh:
            errors["p256dh"] = ["p256dh key is required"]
        if not auth_secret:
            errors["auth_secret"] = ["auth_secret key is required"]
        if errors:
            raise ValidationFailedError("Validation failed", details={"fields": errors})

        existing = await PushSubscription.objects.filter(endpoint=endpoint).first(db=db)
        if existing is not None:
            await PushSubscription.objects.filter(id=existing.pk).update(
                db=db,
                user=request.user,
                p256dh=p256dh[:255],
                auth_secret=auth_secret[:255],
            )
            return JSONResponse(
                {"ok": True, "id": existing.pk, "endpoint": endpoint},
                status_code=200,
            )

        sub = await PushSubscription.objects.create(
            db=db,
            user=request.user,
            endpoint=endpoint[:1024],
            p256dh=p256dh[:255],
            auth_secret=auth_secret[:255],
        )
        return JSONResponse(
            {"ok": True, "id": sub.pk, "endpoint": sub.endpoint},
            status_code=201,
        )

    async def delete(self, request: Request, **kwargs: Any) -> Response:
        app = request.app
        db = _resolve_default_db_or_none(app.db if app is not None else None)
        if db is None:
            raise ServiceUnavailableError("Database is not configured")

        endpoint = request.query_params.get("endpoint", "").strip()
        if not endpoint:
            raw = await request.body()
            if raw.strip():
                body = await request.json()
                if isinstance(body, dict) and body.get("endpoint"):
                    endpoint = str(body["endpoint"]).strip()
        if not endpoint:
            raise BadRequestError("endpoint is required")

        await PushSubscription.objects.filter(
            user=request.user.pk,
            endpoint=endpoint,
        ).delete(db=db)
        return Response(status_code=204)


__all__ = [
    "PushSubscribeView",
    "PushSubscription",
    "WebPushService",
    "generate_vapid_keypair",
]
