"""Pure-stdlib RFC 6238 TOTP 2FA, recovery codes, device model, and views."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from typing import Any
from urllib.parse import quote

from crapload.auth.sessions import _resolve_default_db_or_none
from crapload.cbv import AllowAny, APIView, IsAuthenticated
from crapload.http.exceptions import (
    BadRequestError,
    ServiceUnavailableError,
    UnauthorizedError,
)
from crapload.http.request import Request
from crapload.http.response import JSONResponse, Response
from crapload.orm import BaseModel, EncryptedField, Field, ForeignKey, JSONField
from crapload.orm.fields import utc_now
from crapload.rbac.models import User
from crapload.utils.crypto import sha256_hex

_RECOVERY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def generate_totp_secret(nbytes: int = 20) -> str:
    """Generate a base32-encoded CSPRNG TOTP shared secret (without padding)."""
    raw = secrets.token_bytes(max(16, int(nbytes)))
    return base64.b32encode(raw).decode("ascii").rstrip("=")


def _decode_b32_secret(secret: str) -> bytes:
    cleaned = "".join(ch for ch in secret.strip().upper() if ch not in {" ", "-", "="})
    if not cleaned:
        raise ValueError("Empty TOTP secret")
    padding = "=" * (-len(cleaned) % 8)
    return base64.b32decode(cleaned + padding, casefold=True)


def generate_totp_code(
    secret: str,
    *,
    timestamp: int | None = None,
    step: int = 30,
    digits: int = 6,
) -> str:
    """Compute an RFC 6238 HMAC-SHA1 TOTP code for ``timestamp``."""
    key = _decode_b32_secret(secret)
    ts = int(time.time()) if timestamp is None else int(timestamp)
    counter = ts // max(1, int(step))
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code_int = (
        ((digest[offset] & 0x7F) << 24)
        | ((digest[offset + 1] & 0xFF) << 16)
        | ((digest[offset + 2] & 0xFF) << 8)
        | (digest[offset + 3] & 0xFF)
    )
    mod = 10**digits
    return f"{code_int % mod:0{digits}d}"


def verify_totp_code(
    secret: str,
    code: str,
    *,
    timestamp: int | None = None,
    step: int = 30,
    digits: int = 6,
    window: int = 1,
) -> bool:
    """Verify a TOTP code using constant-time comparison across ``[-window, +window]`` steps."""
    cleaned = code.strip().replace(" ", "").replace("-", "")
    if len(cleaned) != digits or not cleaned.isdigit():
        return False
    ts = int(time.time()) if timestamp is None else int(timestamp)
    try:
        for delta in range(-window, window + 1):
            expected = generate_totp_code(
                secret,
                timestamp=ts + (delta * step),
                step=step,
                digits=digits,
            )
            if hmac.compare_digest(cleaned, expected):
                return True
    except (ValueError, Exception):
        return False
    return False


def build_otpauth_uri(
    secret: str,
    account_name: str,
    *,
    issuer: str = "Crapload",
    digits: int = 6,
    period: int = 30,
) -> str:
    """Build a standard ``otpauth://totp/...`` URI compatible with authenticator apps."""
    label = f"{quote(issuer)}:{quote(account_name)}"
    params = (
        f"secret={quote(secret.upper())}"
        f"&issuer={quote(issuer)}"
        f"&algorithm=SHA1&digits={digits}&period={period}"
    )
    return f"otpauth://totp/{label}?{params}"


def generate_recovery_codes(count: int = 8) -> list[str]:
    """Generate human-readable single-use ``XXXX-XXXX`` backup recovery codes."""
    codes: list[str] = []
    for _ in range(max(1, int(count))):
        left = "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(4))
        right = "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(4))
        codes.append(f"{left}-{right}")
    return codes


def _normalize_recovery_code(code: str) -> str:
    return "".join(ch for ch in code.strip().upper() if ch.isalnum())


def hash_recovery_code(code: str) -> str:
    """Compute canonical SHA-256 hex digest of a normalized backup recovery code."""
    return sha256_hex(_normalize_recovery_code(code))


def consume_recovery_code(code: str, hashed_codes: list[str]) -> tuple[bool, list[str]]:
    """Consume a single-use backup code in constant time, returning remaining hashes."""
    candidate_hash = hash_recovery_code(code)
    matched_idx = -1
    for idx, stored_hash in enumerate(hashed_codes):
        if hmac.compare_digest(candidate_hash, str(stored_hash)):
            matched_idx = idx
            break
    if matched_idx == -1:
        return False, list(hashed_codes)
    remaining = [h for i, h in enumerate(hashed_codes) if i != matched_idx]
    return True, remaining


class TOTPDevice(BaseModel):
    """Per-user authenticator TOTP device with at-rest encrypted secret."""

    user: User = ForeignKey(User, on_delete="CASCADE", unique=True)
    secret: str = EncryptedField(python_type=str)
    enabled: bool = Field(default=False, python_type=bool)
    recovery_hashes: list[str] = JSONField(default_factory=list, python_type=list)
    confirmed_at: Any = Field(nullable=True, default=None, python_type=str)


def _db_from_request(request: Request) -> Any:
    db = request.app.db if request.app is not None else None
    if db is None:
        db = _resolve_default_db_or_none()
    if db is None:
        raise ServiceUnavailableError("Database connection pool is not configured")
    return db


class TOTPSetupView(APIView):
    """Begin TOTP enrollment and issue an ``otpauth://`` URI + recovery codes."""

    permission_classes = (IsAuthenticated,)

    async def post(self, request: Request, **kwargs: Any) -> Response:
        db = _db_from_request(request)
        user = request.user
        settings = request.app.settings if request.app is not None else None
        issuer = (settings.project_name if settings else "Crapload") or "Crapload"

        secret = generate_totp_secret()
        recovery_codes = generate_recovery_codes()
        recovery_hashes = [hash_recovery_code(c) for c in recovery_codes]

        existing = await TOTPDevice.objects.filter(user_id=user.pk).first(db=db)
        if existing is not None:
            existing.secret = secret
            existing.enabled = False
            existing.recovery_hashes = recovery_hashes
            existing.confirmed_at = None
            await existing.save(db=db, force_update=True)
        else:
            await TOTPDevice.objects.create(
                db=db,
                user=user.pk,
                secret=secret,
                enabled=False,
                recovery_hashes=recovery_hashes,
            )

        uri = build_otpauth_uri(secret, str(user.email), issuer=issuer)
        return JSONResponse(
            {
                "secret": secret,
                "otpauth_uri": uri,
                "recovery_codes": recovery_codes,
                "enabled": False,
            }
        )


class TOTPConfirmView(APIView):
    """Verify the first authenticator code and activate TOTP 2FA on the account."""

    permission_classes = (IsAuthenticated,)

    async def post(self, request: Request, **kwargs: Any) -> Response:
        db = _db_from_request(request)
        data = await request.json()
        code = str((data or {}).get("code", "")).strip()
        device = await TOTPDevice.objects.filter(user_id=request.user.pk).first(db=db)
        if device is None:
            raise BadRequestError("TOTP setup has not been started", code="totp_not_configured")
        if not verify_totp_code(str(device.secret), code):
            raise UnauthorizedError("Invalid authenticator code", code="invalid_totp")
        device.enabled = True
        device.confirmed_at = utc_now().isoformat()
        await device.save(db=db, force_update=True)
        return JSONResponse({"enabled": True, "confirmed_at": device.confirmed_at})


class TOTPVerifyView(APIView):
    """Verify a TOTP code or single-use recovery code for the active user."""

    permission_classes = (AllowAny,)

    async def post(self, request: Request, **kwargs: Any) -> Response:
        db = _db_from_request(request)
        data = await request.json()
        user_id = str((data or {}).get("user_id") or getattr(request.user, "pk", "") or "").strip()
        code = str((data or {}).get("code", "")).strip()
        if not user_id or not code:
            raise BadRequestError("user_id and code are required", code="invalid_request")

        device = await TOTPDevice.objects.filter(user_id=user_id).first(db=db)
        if device is None or not device.enabled:
            raise BadRequestError("TOTP 2FA is not enabled for this user", code="totp_not_enabled")

        if verify_totp_code(str(device.secret), code):
            return JSONResponse({"verified": True, "method": "totp"})

        consumed, remaining = consume_recovery_code(code, list(device.recovery_hashes or []))
        if consumed:
            device.recovery_hashes = remaining
            await device.save(db=db, force_update=True)
            return JSONResponse(
                {
                    "verified": True,
                    "method": "recovery_code",
                    "remaining_recovery_codes": len(remaining),
                }
            )

        raise UnauthorizedError("Invalid TOTP or recovery code", code="invalid_totp")


class TOTPDisableView(APIView):
    """Disable TOTP 2FA after confirming with a valid TOTP or recovery code."""

    permission_classes = (IsAuthenticated,)

    async def post(self, request: Request, **kwargs: Any) -> Response:
        db = _db_from_request(request)
        data = await request.json()
        code = str((data or {}).get("code", "")).strip()
        device = await TOTPDevice.objects.filter(user_id=request.user.pk).first(db=db)
        if device is None or not device.enabled:
            return JSONResponse({"enabled": False})

        ok = verify_totp_code(str(device.secret), code)
        if not ok:
            ok, _ = consume_recovery_code(code, list(device.recovery_hashes or []))
        if not ok:
            raise UnauthorizedError("Valid TOTP or recovery code required", code="invalid_totp")

        device.enabled = False
        device.recovery_hashes = []
        await device.save(db=db, force_update=True)
        return JSONResponse({"enabled": False})


__all__ = [
    "TOTPConfirmView",
    "TOTPDevice",
    "TOTPDisableView",
    "TOTPSetupView",
    "TOTPVerifyView",
    "build_otpauth_uri",
    "consume_recovery_code",
    "generate_recovery_codes",
    "generate_totp_code",
    "generate_totp_secret",
    "hash_recovery_code",
    "verify_totp_code",
]
