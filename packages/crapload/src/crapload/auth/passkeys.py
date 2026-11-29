"""Pure-Python CBOR decoder, COSE parser, P-256 ECDSA, and WebAuthn passkey support."""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import hashlib
import hmac
import json
import secrets
import struct
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from crapload.auth.models import WebAuthnCredential
from crapload.auth.sessions import SessionManager, _resolve_default_db_or_none, serialize_user
from crapload.cbv import AllowAny, APIView, IsAuthenticated
from crapload.config import Settings
from crapload.http.exceptions import (
    BadRequestError,
    ForbiddenError,
    NotFoundError,
    ServiceUnavailableError,
)
from crapload.http.response import JSONResponse, Response
from crapload.orm.fields import utc_now
from crapload.rbac.models import User
from crapload.signals import user_logged_in

if TYPE_CHECKING:
    from crapload.db.pool import DatabasePool
    from crapload.http.request import Request
    from crapload.redis import RedisClient

# NIST P-256 (secp256r1) curve constants
_P256_P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
_P256_A = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFC
_P256_B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
_P256_GX = 0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296
_P256_GY = 0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5
_P256_N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551

# ASN.1 DigestInfo prefix for SHA-256 in RSA PKCS#1 v1.5
_SHA256_DIGEST_INFO_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")

_BREAK = object()


class PasskeyError(BadRequestError):
    """Raised when CBOR/COSE decoding or WebAuthn verification fails."""

    def __init__(self, detail: str = "WebAuthn verification failed") -> None:
        super().__init__(detail, code="passkey_error")


def b64url_encode(data: bytes) -> str:
    """Encode ``bytes`` as unpadded URL-safe Base64."""
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def b64url_decode(data: str | bytes) -> bytes:
    """Decode unpadded or padded URL-safe Base64 to ``bytes``."""
    raw = data.decode("ascii") if isinstance(data, bytes) else data
    cleaned = raw.strip()
    padding = "=" * (-len(cleaned) % 4)
    try:
        return base64.urlsafe_b64decode(cleaned + padding)
    except (ValueError, binascii.Error) as exc:
        raise PasskeyError("Invalid base64url encoding") from exc


def _coerce_bytes(value: bytes | str) -> bytes:
    if isinstance(value, bytes):
        return value
    if isinstance(value, str):
        return b64url_decode(value)
    raise PasskeyError("Expected bytes or base64url string")


# ---------------------------------------------------------------------------
# Pure-Python CBOR Decoder (RFC 8949)
# ---------------------------------------------------------------------------


def _read_cbor_uint(data: bytes, offset: int, ai: int) -> tuple[int, int]:
    if ai < 24:
        return ai, offset
    if ai == 24:
        if offset + 1 > len(data):
            raise ValueError("Truncated CBOR 1-byte uint")
        return data[offset], offset + 1
    if ai == 25:
        if offset + 2 > len(data):
            raise ValueError("Truncated CBOR 2-byte uint")
        return int.from_bytes(data[offset : offset + 2], "big"), offset + 2
    if ai == 26:
        if offset + 4 > len(data):
            raise ValueError("Truncated CBOR 4-byte uint")
        return int.from_bytes(data[offset : offset + 4], "big"), offset + 4
    if ai == 27:
        if offset + 8 > len(data):
            raise ValueError("Truncated CBOR 8-byte uint")
        return int.from_bytes(data[offset : offset + 8], "big"), offset + 8
    raise ValueError(f"Unsupported CBOR additional info {ai}")


def _decode_cbor_item(data: bytes, offset: int) -> tuple[Any, int]:
    if offset >= len(data):
        raise ValueError("Unexpected end of CBOR data")
    initial = data[offset]
    offset += 1
    major = initial >> 5
    ai = initial & 0x1F

    if major == 0:  # unsigned int
        val, offset = _read_cbor_uint(data, offset, ai)
        return val, offset

    if major == 1:  # negative int
        val, offset = _read_cbor_uint(data, offset, ai)
        return -1 - val, offset

    if major == 2:  # byte string
        if ai == 31:
            chunks: list[bytes] = []
            while True:
                item, offset = _decode_cbor_item(data, offset)
                if item is _BREAK:
                    break
                if not isinstance(item, bytes):
                    raise ValueError("Non-bytes chunk in indefinite CBOR byte string")
                chunks.append(item)
            return b"".join(chunks), offset
        length, offset = _read_cbor_uint(data, offset, ai)
        if offset + length > len(data):
            raise ValueError("Truncated CBOR byte string")
        return data[offset : offset + length], offset + length

    if major == 3:  # text string
        if ai == 31:
            text_chunks: list[str] = []
            while True:
                item, offset = _decode_cbor_item(data, offset)
                if item is _BREAK:
                    break
                if not isinstance(item, str):
                    raise ValueError("Non-text chunk in indefinite CBOR text string")
                text_chunks.append(item)
            return "".join(text_chunks), offset
        length, offset = _read_cbor_uint(data, offset, ai)
        if offset + length > len(data):
            raise ValueError("Truncated CBOR text string")
        try:
            return data[offset : offset + length].decode("utf-8"), offset + length
        except UnicodeDecodeError as exc:
            raise ValueError("Invalid UTF-8 in CBOR text string") from exc

    if major == 4:  # array
        if ai == 31:
            arr: list[Any] = []
            while True:
                item, offset = _decode_cbor_item(data, offset)
                if item is _BREAK:
                    break
                arr.append(item)
            return arr, offset
        count, offset = _read_cbor_uint(data, offset, ai)
        items: list[Any] = []
        for _ in range(count):
            item, offset = _decode_cbor_item(data, offset)
            items.append(item)
        return items, offset

    if major == 5:  # map
        mapping: dict[Any, Any] = {}
        if ai == 31:
            while True:
                key, offset = _decode_cbor_item(data, offset)
                if key is _BREAK:
                    break
                val, offset = _decode_cbor_item(data, offset)
                if val is _BREAK:
                    raise ValueError("Unexpected CBOR break inside map value")
                mapping[key] = val
            return mapping, offset
        count, offset = _read_cbor_uint(data, offset, ai)
        for _ in range(count):
            key, offset = _decode_cbor_item(data, offset)
            val, offset = _decode_cbor_item(data, offset)
            mapping[key] = val
        return mapping, offset

    if major == 6:  # semantic tag
        _tag, offset = _read_cbor_uint(data, offset, ai)
        return _decode_cbor_item(data, offset)

    if major == 7:  # simple & floats
        if ai == 20:
            return False, offset
        if ai == 21:
            return True, offset
        if ai in (22, 23):
            return None, offset
        if ai == 24:
            if offset + 1 > len(data):
                raise ValueError("Truncated CBOR simple value")
            return data[offset], offset + 1
        if ai == 25:
            if offset + 2 > len(data):
                raise ValueError("Truncated CBOR float16")
            return struct.unpack("!e", data[offset : offset + 2])[0], offset + 2
        if ai == 26:
            if offset + 4 > len(data):
                raise ValueError("Truncated CBOR float32")
            return struct.unpack("!f", data[offset : offset + 4])[0], offset + 4
        if ai == 27:
            if offset + 8 > len(data):
                raise ValueError("Truncated CBOR float64")
            return struct.unpack("!d", data[offset : offset + 8])[0], offset + 8
        if ai == 31:
            return _BREAK, offset
        if ai < 20:
            return ai, offset
        raise ValueError(f"Unsupported CBOR major 7 additional info {ai}")

    raise ValueError(f"Unsupported CBOR major type {major}")


def decode_cbor_with_offset(data: bytes, offset: int = 0) -> tuple[Any, int]:
    """Decode one CBOR value starting at ``offset``, returning ``(value, next_offset)``."""
    val, next_offset = _decode_cbor_item(data, offset)
    if val is _BREAK:
        raise ValueError("Unexpected CBOR break sentinel")
    return val, next_offset


def decode_cbor(data: bytes) -> Any:
    """Decode a CBOR-encoded byte sequence into Python objects."""
    val, next_offset = decode_cbor_with_offset(data, 0)
    if next_offset != len(data):
        raise ValueError("Trailing bytes after CBOR value")
    return val


# ---------------------------------------------------------------------------
# Pure-Python COSE Key Parser & P-256 / RS256 Crypto
# ---------------------------------------------------------------------------


def parse_cose_key(cose_data: bytes | dict[Any, Any]) -> dict[str, Any]:
    """Parse a COSE_Key CBOR blob or dict into normalized key parameters."""
    raw = decode_cbor(cose_data) if isinstance(cose_data, bytes) else cose_data
    if not isinstance(raw, dict):
        raise PasskeyError("COSE key must be a CBOR map")

    kty = raw.get(1)
    alg = raw.get(3)
    if kty == 2:  # EC2
        crv = raw.get(-1)
        x = raw.get(-2)
        y = raw.get(-3)
        if not isinstance(x, bytes) or not isinstance(y, bytes):
            raise PasskeyError("EC2 COSE key missing x/y coordinates")
        return {"kty": "EC2", "alg": alg, "crv": crv, "x": x, "y": y}

    if kty == 3:  # RSA
        n = raw.get(-1)
        e = raw.get(-2)
        if not isinstance(n, bytes) or not isinstance(e, bytes):
            raise PasskeyError("RSA COSE key missing modulus/exponent")
        return {"kty": "RSA", "alg": alg, "n": n, "e": e}

    if kty == 1:  # OKP
        crv = raw.get(-1)
        x = raw.get(-2)
        if not isinstance(x, bytes):
            raise PasskeyError("OKP COSE key missing public key bytes")
        return {"kty": "OKP", "alg": alg, "crv": crv, "x": x}

    raise PasskeyError(f"Unsupported COSE key type: {kty!r}")


def _p256_is_on_curve(pt: tuple[int, int] | None) -> bool:
    if pt is None:
        return False
    x, y = pt
    if not (0 <= x < _P256_P and 0 <= y < _P256_P):
        return False
    return (y * y - (x * x * x + _P256_A * x + _P256_B)) % _P256_P == 0


def _p256_add(p1: tuple[int, int] | None, p2: tuple[int, int] | None) -> tuple[int, int] | None:
    if p1 is None:
        return p2
    if p2 is None:
        return p1
    x1, y1 = p1
    x2, y2 = p2
    if x1 == x2:
        if (y1 + y2) % _P256_P == 0:
            return None
        lam = ((3 * x1 * x1 + _P256_A) * pow((2 * y1) % _P256_P, -1, _P256_P)) % _P256_P
    else:
        lam = ((y2 - y1) * pow((x2 - x1) % _P256_P, -1, _P256_P)) % _P256_P
    x3 = (lam * lam - x1 - x2) % _P256_P
    y3 = (lam * (x1 - x3) - y1) % _P256_P
    return x3, y3


def _p256_mul(k: int, pt: tuple[int, int] | None) -> tuple[int, int] | None:
    k = k % _P256_N
    if k == 0 or pt is None:
        return None
    result: tuple[int, int] | None = None
    addend: tuple[int, int] | None = pt
    while k > 0:
        if k & 1:
            result = _p256_add(result, addend)
        addend = _p256_add(addend, addend)
        k >>= 1
    return result


def p256_public_key_from_private(private_scalar: int) -> bytes:
    """Compute uncompressed 65-byte P-256 public point ``0x04 || x || y``."""
    if not (1 <= private_scalar < _P256_N):
        raise ValueError("Private scalar out of P-256 range")
    pt = _p256_mul(private_scalar, (_P256_GX, _P256_GY))
    assert pt is not None
    return b"\x04" + pt[0].to_bytes(32, "big") + pt[1].to_bytes(32, "big")


def generate_p256_keypair() -> tuple[bytes, bytes]:
    """Generate a P-256 keypair returning ``(uncompressed_pub_65b, priv_32b)``."""
    d = secrets.randbelow(_P256_N - 1) + 1
    pub = p256_public_key_from_private(d)
    return pub, d.to_bytes(32, "big")


def _rfc6979_k(private_scalar: int, digest: bytes) -> int:
    """Deterministic RFC 6979 nonce generation for P-256 / SHA-256."""
    x_bytes = private_scalar.to_bytes(32, "big")
    h1 = digest
    v = b"\x01" * 32
    k = b"\x00" * 32
    k = hmac.new(k, v + b"\x00" + x_bytes + h1, hashlib.sha256).digest()
    v = hmac.new(k, v, hashlib.sha256).digest()
    k = hmac.new(k, v + b"\x01" + x_bytes + h1, hashlib.sha256).digest()
    v = hmac.new(k, v, hashlib.sha256).digest()
    while True:
        v = hmac.new(k, v, hashlib.sha256).digest()
        candidate = int.from_bytes(v, "big")
        if 1 <= candidate < _P256_N:
            return candidate
        k = hmac.new(k, v + b"\x00", hashlib.sha256).digest()
        v = hmac.new(k, v, hashlib.sha256).digest()


def sign_es256(message: bytes, private_scalar: int) -> bytes:
    """Sign ``message`` with ECDSA P-256 / SHA-256, returning raw 64-byte ``r || s``."""
    if not (1 <= private_scalar < _P256_N):
        raise ValueError("Invalid P-256 private scalar")
    digest = hashlib.sha256(message).digest()
    z = int.from_bytes(digest, "big")
    k = _rfc6979_k(private_scalar, digest)
    while True:
        pt = _p256_mul(k, (_P256_GX, _P256_GY))
        if pt is not None:
            r = pt[0] % _P256_N
            if r != 0:
                s = (pow(k, -1, _P256_N) * (z + r * private_scalar)) % _P256_N
                if s != 0:
                    return r.to_bytes(32, "big") + s.to_bytes(32, "big")
        k = ((k + 1) % (_P256_N - 1)) + 1


def _parse_ecdsa_signature(signature: bytes) -> tuple[int, int] | None:
    if len(signature) == 64 and signature[0] != 0x30:
        r = int.from_bytes(signature[:32], "big")
        s = int.from_bytes(signature[32:], "big")
        return r, s

    if len(signature) < 8 or signature[0] != 0x30:
        return None
    total_len = signature[1]
    idx = 2
    if total_len & 0x80:
        len_bytes = total_len & 0x7F
        if len_bytes == 0 or idx + len_bytes > len(signature):
            return None
        total_len = int.from_bytes(signature[idx : idx + len_bytes], "big")
        idx += len_bytes
    if idx + total_len != len(signature):
        return None

    if idx >= len(signature) or signature[idx] != 0x02:
        return None
    r_len = signature[idx + 1]
    idx += 2
    if idx + r_len >= len(signature):
        return None
    r = int.from_bytes(signature[idx : idx + r_len], "big")
    idx += r_len

    if idx + 2 > len(signature) or signature[idx] != 0x02:
        return None
    s_len = signature[idx + 1]
    idx += 2
    if idx + s_len != len(signature):
        return None
    s = int.from_bytes(signature[idx : idx + s_len], "big")
    return r, s


def verify_es256(message: bytes, signature: bytes, x: int, y: int) -> bool:
    """Verify an ECDSA P-256 / SHA-256 signature (DER or raw 64-byte) against ``(x, y)``."""
    parsed = _parse_ecdsa_signature(signature)
    if parsed is None:
        return False
    r, s = parsed
    if not (1 <= r < _P256_N and 1 <= s < _P256_N):
        return False
    pub = (x, y)
    if not _p256_is_on_curve(pub):
        return False
    z = int.from_bytes(hashlib.sha256(message).digest(), "big")
    w = pow(s, -1, _P256_N)
    u1 = (z * w) % _P256_N
    u2 = (r * w) % _P256_N
    pt = _p256_add(_p256_mul(u1, (_P256_GX, _P256_GY)), _p256_mul(u2, pub))
    if pt is None:
        return False
    return (pt[0] % _P256_N) == r


def verify_rs256(message: bytes, signature: bytes, n: int, e: int) -> bool:
    """Verify an RSASSA-PKCS1-v1_5 SHA-256 signature."""
    k_len = (n.bit_length() + 7) // 8
    if k_len < len(_SHA256_DIGEST_INFO_PREFIX) + 32 + 11 or len(signature) != k_len:
        return False
    s_int = int.from_bytes(signature, "big")
    if s_int >= n:
        return False
    em = pow(s_int, e, n).to_bytes(k_len, "big")
    digest = hashlib.sha256(message).digest()
    t = _SHA256_DIGEST_INFO_PREFIX + digest
    ps_len = k_len - len(t) - 3
    if ps_len < 8:
        return False
    expected = b"\x00\x01" + (b"\xff" * ps_len) + b"\x00" + t
    return hmac.compare_digest(em, expected)


# ---------------------------------------------------------------------------
# WebAuthn AuthenticatorData & Verification Service
# ---------------------------------------------------------------------------


@dataclass(slots=True, frozen=True)
class AuthenticatorData:
    """Parsed WebAuthn ``authenticatorData`` structure."""

    rp_id_hash: bytes
    flags: int
    up: bool
    uv: bool
    at: bool
    ed: bool
    sign_count: int
    aaguid: bytes | None
    credential_id: bytes | None
    credential_public_key_cbor: bytes | None
    raw: bytes


def parse_authenticator_data(auth_data: bytes) -> AuthenticatorData:
    """Parse raw WebAuthn ``authenticatorData`` bytes."""
    if len(auth_data) < 37:
        raise PasskeyError("authenticatorData must be at least 37 bytes")
    rp_id_hash = auth_data[:32]
    flags = auth_data[32]
    up = bool(flags & 0x01)
    uv = bool(flags & 0x04)
    at = bool(flags & 0x40)
    ed = bool(flags & 0x80)
    sign_count = int.from_bytes(auth_data[33:37], "big")

    aaguid: bytes | None = None
    credential_id: bytes | None = None
    credential_public_key_cbor: bytes | None = None

    if at:
        if len(auth_data) < 55:
            raise PasskeyError("Truncated attested credential data")
        aaguid = auth_data[37:53]
        cred_id_len = int.from_bytes(auth_data[53:55], "big")
        cred_end = 55 + cred_id_len
        if cred_end >= len(auth_data):
            raise PasskeyError("Truncated credential ID in authenticatorData")
        credential_id = auth_data[55:cred_end]
        try:
            _key_obj, key_end = decode_cbor_with_offset(auth_data, cred_end)
        except ValueError as exc:
            raise PasskeyError(f"Invalid COSE public key CBOR: {exc}") from exc
        credential_public_key_cbor = auth_data[cred_end:key_end]

    return AuthenticatorData(
        rp_id_hash=rp_id_hash,
        flags=flags,
        up=up,
        uv=uv,
        at=at,
        ed=ed,
        sign_count=sign_count,
        aaguid=aaguid,
        credential_id=credential_id,
        credential_public_key_cbor=credential_public_key_cbor,
        raw=auth_data,
    )


class _ChallengeStore:
    """In-memory fallback store for single-use WebAuthn challenges."""

    def __init__(self) -> None:
        self._items: dict[str, tuple[float, dict[str, Any]]] = {}
        self._lock = asyncio.Lock()

    async def put(self, challenge: str, payload: dict[str, Any], ttl: int = 300) -> None:
        now = time.monotonic()
        async with self._lock:
            expired = [k for k, (exp, _) in self._items.items() if exp <= now]
            for k in expired:
                self._items.pop(k, None)
            self._items[challenge] = (now + ttl, payload)

    async def pop(self, challenge: str) -> dict[str, Any] | None:
        now = time.monotonic()
        async with self._lock:
            entry = self._items.pop(challenge, None)
        if entry is None:
            return None
        exp, payload = entry
        return payload if exp > now else None


_default_challenge_store = _ChallengeStore()


class PasskeyService:
    """WebAuthn registration and assertion challenge/verification service."""

    def __init__(
        self,
        *,
        challenge_ttl: int = 300,
        redis_prefix: str = "crapload:webauthn:",
    ) -> None:
        self.challenge_ttl = int(challenge_ttl)
        self.redis_prefix = redis_prefix

    def resolve_rp(
        self, settings: Settings | None, request: Request | None = None
    ) -> tuple[str, str]:
        """Resolve ``(rp_id, rp_name)`` from settings or request host."""
        rp_id = (settings.passkey_rp_id if settings else "").strip()
        if not rp_id and request is not None and request.host:
            rp_id = request.host.split(":", 1)[0].strip()
        if not rp_id and settings is not None and settings.domain:
            rp_id = settings.domain.strip()
        rp_id = rp_id or "localhost"
        rp_name = (
            (settings.passkey_rp_name if settings else "").strip()
            or (settings.project_name if settings else "")
            or "crapload"
        )
        return rp_id, rp_name

    def resolve_allowed_origins(
        self,
        settings: Settings | None,
        rp_id: str,
        request: Request | None = None,
    ) -> list[str]:
        """Return acceptable WebAuthn ``clientDataJSON.origin`` values."""
        origins: list[str] = []
        if settings is not None:
            origins.extend(settings.trusted_origins)
        if rp_id:
            origins.append(f"https://{rp_id}")
            if settings is None or settings.environment == "development":
                origins.append(f"http://{rp_id}")
        if request is not None and request.host:
            origins.append(f"{request.scheme}://{request.host}")
        return list(dict.fromkeys(o.rstrip("/") for o in origins if o))

    async def _store_challenge(
        self,
        challenge: str,
        payload: dict[str, Any],
        redis: RedisClient | None = None,
    ) -> None:
        if redis is not None:
            try:
                await redis.set(
                    f"{self.redis_prefix}{challenge}",
                    json.dumps(payload, separators=(",", ":")),
                    ex=self.challenge_ttl,
                )
                return
            except Exception:
                pass
        await _default_challenge_store.put(challenge, payload, ttl=self.challenge_ttl)

    async def _consume_challenge(
        self,
        challenge: str,
        redis: RedisClient | None = None,
    ) -> dict[str, Any] | None:
        if redis is not None:
            key = f"{self.redis_prefix}{challenge}"
            try:
                raw = await redis.get(key)
                if raw is not None:
                    await redis.delete(key)
                    text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
                    parsed = json.loads(text)
                    if isinstance(parsed, dict):
                        return parsed
            except Exception:
                pass
        return await _default_challenge_store.pop(challenge)

    @staticmethod
    def verify_client_data(
        client_data_json: bytes | str,
        *,
        expected_type: str,
        expected_challenge: str,
        expected_origin: str | Sequence[str],
    ) -> dict[str, Any]:
        """Decode and verify WebAuthn ``clientDataJSON``."""
        raw_bytes = _coerce_bytes(client_data_json)
        try:
            client_data = json.loads(raw_bytes.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise PasskeyError("Invalid clientDataJSON") from exc
        if not isinstance(client_data, dict):
            raise PasskeyError("clientDataJSON must decode to a JSON object")

        if client_data.get("type") != expected_type:
            raise PasskeyError(f"Unexpected WebAuthn ceremony type: {client_data.get('type')!r}")

        provided_challenge = str(client_data.get("challenge") or "")
        if not provided_challenge or not hmac.compare_digest(
            provided_challenge, expected_challenge
        ):
            raise PasskeyError("WebAuthn challenge mismatch")

        allowed = (
            [expected_origin.rstrip("/")]
            if isinstance(expected_origin, str)
            else [str(o).rstrip("/") for o in expected_origin]
        )
        origin = str(client_data.get("origin") or "").rstrip("/")
        if not origin or origin not in allowed:
            raise PasskeyError(f"WebAuthn origin {origin!r} not allowed")

        return client_data

    def verify_registration(
        self,
        *,
        client_data_json: bytes | str,
        attestation_object: bytes | str,
        expected_challenge: str,
        expected_origin: str | Sequence[str],
        rp_id: str,
        require_uv: bool = False,
    ) -> dict[str, Any]:
        """Verify WebAuthn registration attestation and extract credential material."""
        self.verify_client_data(
            client_data_json,
            expected_type="webauthn.create",
            expected_challenge=expected_challenge,
            expected_origin=expected_origin,
        )

        att_bytes = _coerce_bytes(attestation_object)
        try:
            att_obj = decode_cbor(att_bytes)
        except ValueError as exc:
            raise PasskeyError(f"Invalid CBOR attestationObject: {exc}") from exc
        if not isinstance(att_obj, dict):
            raise PasskeyError("attestationObject must be a CBOR map")

        auth_raw = att_obj.get("authData")
        if not isinstance(auth_raw, bytes):
            raise PasskeyError("attestationObject missing authData bytes")

        auth = parse_authenticator_data(auth_raw)
        expected_rp_hash = hashlib.sha256(rp_id.encode("utf-8")).digest()
        if not hmac.compare_digest(auth.rp_id_hash, expected_rp_hash):
            raise PasskeyError("RP ID hash mismatch")
        if not auth.up:
            raise PasskeyError("User Present (UP) flag must be set")
        if require_uv and not auth.uv:
            raise PasskeyError("User Verified (UV) flag must be set")
        if not auth.at or not auth.credential_id or not auth.credential_public_key_cbor:
            raise PasskeyError("Attested credential data missing")

        cose_key = parse_cose_key(auth.credential_public_key_cbor)
        return {
            "credential_id": b64url_encode(auth.credential_id),
            "public_key_cbor": b64url_encode(auth.credential_public_key_cbor),
            "sign_count": auth.sign_count,
            "cose_key": cose_key,
        }

    def verify_authentication(
        self,
        *,
        client_data_json: bytes | str,
        authenticator_data: bytes | str,
        signature: bytes | str,
        public_key_cbor: bytes | str,
        stored_sign_count: int,
        expected_challenge: str,
        expected_origin: str | Sequence[str],
        rp_id: str,
        require_uv: bool = False,
    ) -> int:
        """Verify a WebAuthn assertion signature and return the new ``sign_count``."""
        self.verify_client_data(
            client_data_json,
            expected_type="webauthn.get",
            expected_challenge=expected_challenge,
            expected_origin=expected_origin,
        )

        auth_bytes = _coerce_bytes(authenticator_data)
        auth = parse_authenticator_data(auth_bytes)
        expected_rp_hash = hashlib.sha256(rp_id.encode("utf-8")).digest()
        if not hmac.compare_digest(auth.rp_id_hash, expected_rp_hash):
            raise PasskeyError("RP ID hash mismatch")
        if not auth.up:
            raise PasskeyError("User Present (UP) flag must be set")
        if require_uv and not auth.uv:
            raise PasskeyError("User Verified (UV) flag must be set")

        if (stored_sign_count > 0 or auth.sign_count > 0) and auth.sign_count <= stored_sign_count:
            raise PasskeyError("Authenticator sign count did not increase")

        client_data_bytes = _coerce_bytes(client_data_json)
        signed_data = auth_bytes + hashlib.sha256(client_data_bytes).digest()
        sig_bytes = _coerce_bytes(signature)

        cose_bytes = _coerce_bytes(public_key_cbor)
        cose_key = parse_cose_key(cose_bytes)
        kty = cose_key["kty"]

        valid = False
        if kty == "EC2":
            if cose_key.get("crv") != 1:
                raise PasskeyError("Only P-256 EC2 keys are supported")
            x = int.from_bytes(cose_key["x"], "big")
            y = int.from_bytes(cose_key["y"], "big")
            valid = verify_es256(signed_data, sig_bytes, x, y)
        elif kty == "RSA":
            n = int.from_bytes(cose_key["n"], "big")
            e = int.from_bytes(cose_key["e"], "big")
            valid = verify_rs256(signed_data, sig_bytes, n, e)
        else:
            raise PasskeyError(f"Unsupported passkey key type: {kty!r}")

        if not valid:
            raise PasskeyError("Invalid WebAuthn assertion signature")

        return auth.sign_count

    async def begin_registration(
        self,
        user: User,
        *,
        settings: Settings | None = None,
        request: Request | None = None,
        db: DatabasePool | None = None,
        redis: RedisClient | None = None,
    ) -> dict[str, Any]:
        """Generate WebAuthn registration options and store single-use challenge."""
        rp_id, rp_name = self.resolve_rp(settings, request)
        challenge = b64url_encode(secrets.token_bytes(32))
        await self._store_challenge(
            challenge,
            {"ceremony": "register", "user_id": user.pk, "rp_id": rp_id},
            redis=redis,
        )

        exclude: list[dict[str, Any]] = []
        pool = _resolve_default_db_or_none(db)
        if pool is not None and user.pk:
            existing = await WebAuthnCredential.objects.filter(user=user.pk).all(db=pool)
            exclude = [
                {
                    "type": "public-key",
                    "id": cred.credential_id,
                    "transports": list(cred.transports or []),
                }
                for cred in existing
            ]

        return {
            "challenge": challenge,
            "rp": {"id": rp_id, "name": rp_name},
            "user": {
                "id": b64url_encode(str(user.pk).encode("utf-8")),
                "name": user.email,
                "displayName": user.full_name or user.email,
            },
            "pubKeyCredParams": [
                {"type": "public-key", "alg": -7},
                {"type": "public-key", "alg": -257},
            ],
            "timeout": self.challenge_ttl * 1000,
            "attestation": "none",
            "authenticatorSelection": {
                "residentKey": "preferred",
                "userVerification": "preferred",
            },
            "excludeCredentials": exclude,
        }

    async def begin_login(
        self,
        *,
        email: str | None = None,
        settings: Settings | None = None,
        request: Request | None = None,
        db: DatabasePool | None = None,
        redis: RedisClient | None = None,
    ) -> dict[str, Any]:
        """Generate WebAuthn authentication options and store single-use challenge."""
        rp_id, _rp_name = self.resolve_rp(settings, request)
        challenge = b64url_encode(secrets.token_bytes(32))
        await self._store_challenge(
            challenge,
            {"ceremony": "login", "rp_id": rp_id},
            redis=redis,
        )

        allow_credentials: list[dict[str, Any]] = []
        pool = _resolve_default_db_or_none(db)
        if email and pool is not None:
            user = await User.objects.filter(email__iexact=email.strip()).first(db=pool)
            if user is not None:
                creds = await WebAuthnCredential.objects.filter(user=user.pk).all(db=pool)
                allow_credentials = [
                    {
                        "type": "public-key",
                        "id": cred.credential_id,
                        "transports": list(cred.transports or []),
                    }
                    for cred in creds
                ]

        return {
            "challenge": challenge,
            "rpId": rp_id,
            "timeout": self.challenge_ttl * 1000,
            "userVerification": "preferred",
            "allowCredentials": allow_credentials,
        }


def _extract_client_challenge(client_data_json: bytes | str) -> str:
    raw = _coerce_bytes(client_data_json)
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise PasskeyError("Invalid clientDataJSON") from exc
    if not isinstance(parsed, dict) or not parsed.get("challenge"):
        raise PasskeyError("clientDataJSON missing challenge")
    return str(parsed["challenge"])


class WebAuthnBeginRegisterView(APIView):
    """Begin WebAuthn passkey registration for the authenticated user."""

    permission_classes = (IsAuthenticated,)
    service = PasskeyService()

    async def post(self, request: Request, **kwargs: Any) -> Response:
        app = request.app
        settings = app.settings if app is not None else Settings()
        db = _resolve_default_db_or_none(app.db if app is not None else None)
        redis = app.redis if app is not None else None
        options = await self.service.begin_registration(
            request.user,
            settings=settings,
            request=request,
            db=db,
            redis=redis,
        )
        return JSONResponse(options)


class WebAuthnFinishRegisterView(APIView):
    """Verify WebAuthn attestation and persist a new ``WebAuthnCredential``."""

    permission_classes = (IsAuthenticated,)
    service = PasskeyService()

    async def post(self, request: Request, **kwargs: Any) -> Response:
        app = request.app
        settings = app.settings if app is not None else Settings()
        db = _resolve_default_db_or_none(app.db if app is not None else None)
        if db is None:
            raise ServiceUnavailableError("Database is not configured")
        redis = app.redis if app is not None else None

        body = await request.json()
        if not isinstance(body, dict):
            raise BadRequestError("Request body must be a JSON object")

        response_obj = body.get("response") if isinstance(body.get("response"), dict) else body
        client_data_json = response_obj.get("clientDataJSON") or body.get("clientDataJSON")
        attestation_object = response_obj.get("attestationObject") or body.get("attestationObject")
        if not client_data_json or not attestation_object:
            raise BadRequestError("Missing clientDataJSON or attestationObject")

        challenge = _extract_client_challenge(client_data_json)
        stored = await self.service._consume_challenge(challenge, redis=redis)
        if (
            stored is None
            or stored.get("ceremony") != "register"
            or stored.get("user_id") != request.user.pk
        ):
            raise PasskeyError("Invalid or expired registration challenge")

        rp_id = str(stored.get("rp_id") or self.service.resolve_rp(settings, request)[0])
        allowed_origins = self.service.resolve_allowed_origins(settings, rp_id, request)
        verified = self.service.verify_registration(
            client_data_json=client_data_json,
            attestation_object=attestation_object,
            expected_challenge=challenge,
            expected_origin=allowed_origins,
            rp_id=rp_id,
            require_uv=bool(body.get("require_uv", False)),
        )

        transports = body.get("transports") or response_obj.get("transports") or []
        if not isinstance(transports, list):
            transports = []
        name = str(body.get("name") or "Passkey").strip()[:100] or "Passkey"

        cred = await WebAuthnCredential.objects.create(
            db=db,
            user=request.user,
            credential_id=verified["credential_id"],
            public_key_cbor=verified["public_key_cbor"],
            sign_count=verified["sign_count"],
            name=name,
            transports=[str(t) for t in transports],
        )
        return JSONResponse(
            {
                "id": cred.pk,
                "credential_id": cred.credential_id,
                "name": cred.name,
                "sign_count": cred.sign_count,
            },
            status_code=201,
        )


class WebAuthnBeginLoginView(APIView):
    """Begin passwordless WebAuthn passkey authentication."""

    permission_classes = (AllowAny,)
    service = PasskeyService()

    async def post(self, request: Request, **kwargs: Any) -> Response:
        app = request.app
        settings = app.settings if app is not None else Settings()
        db = _resolve_default_db_or_none(app.db if app is not None else None)
        redis = app.redis if app is not None else None

        email: str | None = None
        raw = await request.body()
        if raw.strip():
            body = await request.json()
            if isinstance(body, dict) and body.get("email"):
                email = str(body["email"])

        options = await self.service.begin_login(
            email=email,
            settings=settings,
            request=request,
            db=db,
            redis=redis,
        )
        return JSONResponse(options)


class WebAuthnFinishLoginView(APIView):
    """Verify WebAuthn assertion signature and issue a rotated session cookie."""

    permission_classes = (AllowAny,)
    service = PasskeyService()
    session_manager = SessionManager()

    async def post(self, request: Request, **kwargs: Any) -> Response:
        app = request.app
        settings = app.settings if app is not None else Settings()
        db = _resolve_default_db_or_none(app.db if app is not None else None)
        if db is None:
            raise ServiceUnavailableError("Database is not configured")
        redis = app.redis if app is not None else None

        body = await request.json()
        if not isinstance(body, dict):
            raise BadRequestError("Request body must be a JSON object")

        response_obj = body.get("response") if isinstance(body.get("response"), dict) else body
        credential_id = body.get("id") or body.get("rawId") or body.get("credential_id")
        client_data_json = response_obj.get("clientDataJSON") or body.get("clientDataJSON")
        authenticator_data = response_obj.get("authenticatorData") or body.get("authenticatorData")
        signature = response_obj.get("signature") or body.get("signature")
        if not credential_id or not client_data_json or not authenticator_data or not signature:
            raise BadRequestError("Missing WebAuthn assertion fields")

        challenge = _extract_client_challenge(client_data_json)
        stored = await self.service._consume_challenge(challenge, redis=redis)
        if stored is None or stored.get("ceremony") != "login":
            raise PasskeyError("Invalid or expired authentication challenge")

        cred = (
            await WebAuthnCredential.objects.filter(credential_id=str(credential_id))
            .select_related("user")
            .first(db=db)
        )
        if cred is None:
            raise NotFoundError("Passkey credential not found")

        user = cred.user
        if user is None and cred.user_id:
            user = await User.objects.filter(id=cred.user_id).first(db=db)
        if user is None or not user.is_active:
            raise ForbiddenError("Account is disabled", code="account_disabled")

        rp_id = str(stored.get("rp_id") or self.service.resolve_rp(settings, request)[0])
        allowed_origins = self.service.resolve_allowed_origins(settings, rp_id, request)
        new_sign_count = self.service.verify_authentication(
            client_data_json=client_data_json,
            authenticator_data=authenticator_data,
            signature=signature,
            public_key_cbor=cred.public_key_cbor,
            stored_sign_count=cred.sign_count,
            expected_challenge=challenge,
            expected_origin=allowed_origins,
            rp_id=rp_id,
            require_uv=bool(body.get("require_uv", False)),
        )

        now = utc_now()
        with contextlib.suppress(Exception):
            await WebAuthnCredential.objects.filter(id=cred.pk).update(
                db=db,
                sign_count=new_sign_count,
                last_used_at=now,
            )

        user.last_login = now
        await User.objects.filter(id=user.pk).update(db=db, last_login=now)

        if request.session is not None:
            await self.session_manager.revoke_session(request.session, db=db, redis=redis)

        session, raw_token = await self.session_manager.create_session(
            user,
            request=request,
            db=db,
            redis=redis,
            settings=settings,
        )
        request.user = user
        request.session = session

        await user_logged_in.send_robust(
            WebAuthnFinishLoginView,
            request=request,
            user=user,
            session=session,
        )

        response = JSONResponse({"user": serialize_user(user)})
        self.session_manager.set_session_cookie(response, raw_token, settings=settings)
        return response


__all__ = [
    "AuthenticatorData",
    "PasskeyError",
    "PasskeyService",
    "WebAuthnBeginLoginView",
    "WebAuthnBeginRegisterView",
    "WebAuthnFinishLoginView",
    "WebAuthnFinishRegisterView",
    "b64url_decode",
    "b64url_encode",
    "decode_cbor",
    "decode_cbor_with_offset",
    "generate_p256_keypair",
    "p256_public_key_from_private",
    "parse_authenticator_data",
    "parse_cose_key",
    "sign_es256",
    "verify_es256",
    "verify_rs256",
]
