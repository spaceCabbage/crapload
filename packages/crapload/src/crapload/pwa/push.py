"""Web Push subscriptions, VAPID ES256 JWT generation, and RFC 8291 aes128gcm encryption."""

from __future__ import annotations

import base64
import json
import secrets
import struct
import time
import urllib.parse
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from crapload.auth.passkeys import (
    b64url_decode,
    b64url_encode,
    generate_p256_keypair,
    sign_es256,
)
from crapload.auth.sessions import _resolve_default_db_or_none
from crapload.cbv import APIView, IsAuthenticated
from crapload.config import Settings
from crapload.http.client import get_shared_http_client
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


async def _send_http_post(
    url: str,
    *,
    body: bytes,
    headers: dict[str, str],
    timeout: float = 10.0,
    client: httpx.AsyncClient | None = None,
) -> int:
    active_client = client or get_shared_http_client()
    try:
        resp = await active_client.post(url, content=body, headers=headers, timeout=timeout)
        return int(resp.status_code)
    except httpx.HTTPError as exc:
        raise ServiceUnavailableError(
            "Web Push endpoint unreachable", code="push_delivery_failed"
        ) from exc


def _decode_key_bytes(value: str | bytes) -> bytes:
    if isinstance(value, bytes):
        return value
    return b64url_decode(value)


def encrypt_webpush_payload(
    payload: bytes | str,
    *,
    p256dh: str | bytes,
    auth_secret: str | bytes,
    record_size: int = 4096,
) -> bytes:
    """Encrypt a Web Push payload according to RFC 8291 (``aes128gcm``)."""
    plaintext = payload.encode("utf-8") if isinstance(payload, str) else bytes(payload)
    ua_public = _decode_key_bytes(p256dh)
    auth_bytes = _decode_key_bytes(auth_secret)
    if len(ua_public) != 65 or ua_public[0] != 0x04:
        raise ValueError("Subscriber p256dh key must be a 65-byte uncompressed P-256 point")
    if len(auth_bytes) < 12:
        raise ValueError("Subscriber auth_secret must be at least 12 bytes")

    ua_pub_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public)
    as_priv_key = ec.generate_private_key(ec.SECP256R1())
    as_public = as_priv_key.public_key().public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )
    ecdh_secret = as_priv_key.exchange(ec.ECDH(), ua_pub_key)

    key_info = b"WebPush: info\x00" + ua_public + as_public
    ikm = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=auth_bytes,
        info=key_info,
    ).derive(ecdh_secret)

    salt = secrets.token_bytes(16)
    cek = HKDF(
        algorithm=hashes.SHA256(),
        length=16,
        salt=salt,
        info=b"Content-Encoding: aes128gcm\x00",
    ).derive(ikm)
    nonce = HKDF(
        algorithm=hashes.SHA256(),
        length=12,
        salt=salt,
        info=b"Content-Encoding: nonce\x00",
    ).derive(ikm)

    encrypted = AESGCM(cek).encrypt(nonce, plaintext + b"\x02", None)
    header = salt + struct.pack("!IB", int(record_size), len(as_public)) + as_public
    return header + encrypted


def decrypt_webpush_payload(
    ciphertext: bytes,
    *,
    ua_private_key: str | bytes | int,
    auth_secret: str | bytes,
) -> bytes:
    """Decrypt an RFC 8291 ``aes128gcm`` Web Push payload (used by clients & tests)."""
    if len(ciphertext) < 21:
        raise ValueError("Truncated aes128gcm Web Push payload")
    salt = ciphertext[:16]
    _record_size, keyid_len = struct.unpack("!IB", ciphertext[16:21])
    header_end = 21 + keyid_len
    if header_end > len(ciphertext):
        raise ValueError("Truncated aes128gcm keyid header")
    as_public = ciphertext[21:header_end]
    encrypted_record = ciphertext[header_end:]

    if isinstance(ua_private_key, int):
        scalar = ua_private_key
    else:
        scalar = int.from_bytes(_decode_key_bytes(ua_private_key), "big")
    ua_priv_obj = ec.derive_private_key(scalar, ec.SECP256R1())
    ua_public = ua_priv_obj.public_key().public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )
    as_pub_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_public)
    ecdh_secret = ua_priv_obj.exchange(ec.ECDH(), as_pub_key)

    auth_bytes = _decode_key_bytes(auth_secret)
    key_info = b"WebPush: info\x00" + ua_public + as_public
    ikm = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=auth_bytes,
        info=key_info,
    ).derive(ecdh_secret)
    cek = HKDF(
        algorithm=hashes.SHA256(),
        length=16,
        salt=salt,
        info=b"Content-Encoding: aes128gcm\x00",
    ).derive(ikm)
    nonce = HKDF(
        algorithm=hashes.SHA256(),
        length=12,
        salt=salt,
        info=b"Content-Encoding: nonce\x00",
    ).derive(ikm)
    padded = AESGCM(cek).decrypt(nonce, encrypted_record, None)
    idx = len(padded) - 1
    while idx >= 0 and padded[idx] == 0:
        idx -= 1
    if idx < 0 or padded[idx] != 2:
        raise ValueError("Invalid RFC 8291 padding delimiter")
    return padded[:idx]


class WebPushService:
    """Pure-Python RFC 8292 VAPID ES256 JWT signer and Web Push HTTP helper."""

    def __init__(
        self,
        *,
        public_key: str = "",
        private_key: str = "",
        subject: str = "",
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.public_key = public_key.strip()
        self.private_key = private_key.strip()
        self.subject = subject.strip() or "mailto:noreply@localhost"
        self._http_client = http_client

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
        encrypt: bool = True,
    ) -> int:
        """Deliver an RFC 8291 encrypted Web Push HTTP POST request with VAPID headers."""
        if isinstance(subscription, Mapping):
            endpoint = subscription["endpoint"]
            keys = subscription.get("keys") if isinstance(subscription.get("keys"), Mapping) else {}
            p256dh = subscription.get("p256dh") or keys.get("p256dh") or ""
            auth_secret = subscription.get("auth_secret") or keys.get("auth") or ""
        else:
            endpoint = subscription.endpoint
            p256dh = subscription.p256dh
            auth_secret = subscription.auth_secret

        if isinstance(payload, bytes):
            raw_body = payload
            content_type = "application/octet-stream"
        elif isinstance(payload, str):
            raw_body = payload.encode("utf-8")
            content_type = "text/plain; charset=utf-8"
        else:
            raw_body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
            content_type = "application/json"

        headers = self.build_vapid_headers(str(endpoint))
        headers["TTL"] = str(int(ttl))

        if encrypt and raw_body:
            if not p256dh or not auth_secret:
                raise ValueError(
                    "Encrypted Web Push delivery requires subscriber p256dh and auth_secret"
                )
            body = encrypt_webpush_payload(raw_body, p256dh=p256dh, auth_secret=auth_secret)
            headers["Content-Encoding"] = "aes128gcm"
            headers["Content-Type"] = "application/octet-stream"
        else:
            body = raw_body
            headers["Content-Type"] = content_type

        return await _send_http_post(
            str(endpoint),
            body=body,
            headers=headers,
            timeout=timeout,
            client=self._http_client,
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
    "decrypt_webpush_payload",
    "encrypt_webpush_payload",
    "generate_vapid_keypair",
]
