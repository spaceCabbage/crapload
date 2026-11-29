"""Pure-stdlib cryptographic helpers for passwords, tokens, and signed values."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import secrets
import time
from collections.abc import Sequence


class SignatureError(ValueError):
    """Raised when a signed value fails integrity verification or is malformed."""


class SignatureExpired(SignatureError):
    """Raised when a signed value is valid but older than ``max_age`` seconds."""


def hash_password(password: str, *, n: int = 2**14, r: int = 8, p: int = 1) -> str:
    """Hash a password with ``hashlib.scrypt`` and a 16-byte random salt."""
    if not isinstance(password, str) or not password:
        raise ValueError("Password must be a non-empty string")
    salt = secrets.token_bytes(16)
    maxmem = max(32 * 1024 * 1024, 256 * n * r)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=n,
        r=r,
        p=p,
        maxmem=maxmem,
        dklen=32,
    )
    b64_salt = base64.b64encode(salt).decode("ascii")
    b64_hash = base64.b64encode(derived).decode("ascii")
    return f"scrypt${n}${r}${p}${b64_salt}${b64_hash}"


def verify_password(password: str, encoded: str) -> bool:
    """Verify a plaintext password against an encoded ``scrypt`` password hash."""
    if not isinstance(password, str) or not password or not isinstance(encoded, str):
        return False
    parts = encoded.split("$")
    if len(parts) != 6 or parts[0] != "scrypt":
        return False
    _, n_str, r_str, p_str, b64_salt, b64_hash = parts
    try:
        n = int(n_str)
        r = int(r_str)
        p = int(p_str)
        if n <= 1 or r <= 0 or p <= 0:
            return False
        salt = base64.b64decode(b64_salt, validate=True)
        expected = base64.b64decode(b64_hash, validate=True)
        if not salt or not expected:
            return False
        maxmem = max(32 * 1024 * 1024, 256 * n * r)
        derived = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=n,
            r=r,
            p=p,
            maxmem=maxmem,
            dklen=len(expected),
        )
    except (ValueError, TypeError, binascii.Error):
        return False
    return hmac.compare_digest(derived, expected)


def generate_token(nbytes: int = 32) -> str:
    """Generate a URL-safe cryptographically random token."""
    return secrets.token_urlsafe(nbytes)


def sha256_hex(value: str | bytes) -> str:
    """Compute the lowercase hexadecimal SHA-256 digest of ``value``."""
    data = value.encode("utf-8") if isinstance(value, str) else value
    return hashlib.sha256(data).hexdigest()


def _derive_signing_key(secret: str, salt: str) -> bytes:
    return hmac.new(
        secret.encode("utf-8"),
        f"crapload.signer:{salt}".encode(),
        hashlib.sha256,
    ).digest()


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64url_decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def sign_value(value: str, secret: str, salt: str = "default") -> str:
    """Sign ``value`` with an embedded integer timestamp and HMAC-SHA256."""
    encoded_value = _b64url_encode(value.encode("utf-8"))
    timestamp = int(time.time())
    payload = f"{encoded_value}.{timestamp}"
    key = _derive_signing_key(secret, salt)
    signature = _b64url_encode(hmac.new(key, payload.encode("ascii"), hashlib.sha256).digest())
    return f"{payload}.{signature}"


def unsign_value(
    signed: str,
    secret: str,
    salt: str = "default",
    max_age: int | None = None,
) -> str:
    """Verify and decode a signed value, optionally enforcing ``max_age`` seconds."""
    if not isinstance(signed, str):
        raise SignatureError("Signed value must be a string")
    parts = signed.split(".")
    if len(parts) != 3:
        raise SignatureError("Malformed signed value")
    encoded_value, ts_str, provided_sig = parts
    if not ts_str or not provided_sig:
        raise SignatureError("Malformed signed value")

    payload = f"{encoded_value}.{ts_str}"
    key = _derive_signing_key(secret, salt)
    expected_sig = _b64url_encode(hmac.new(key, payload.encode("ascii"), hashlib.sha256).digest())
    if not hmac.compare_digest(provided_sig, expected_sig):
        raise SignatureError("Invalid signature")

    try:
        timestamp = int(ts_str)
    except ValueError as exc:
        raise SignatureError("Invalid timestamp in signed value") from exc

    if max_age is not None:
        age = int(time.time()) - timestamp
        if age > max_age:
            raise SignatureExpired(f"Signature expired ({age}s > {max_age}s)")

    try:
        raw = _b64url_decode(encoded_value)
        return raw.decode("utf-8")
    except (ValueError, UnicodeDecodeError, binascii.Error) as exc:
        raise SignatureError("Corrupted signed payload") from exc


def _derive_aead_keys(secret: str, salt: str) -> tuple[bytes, bytes]:
    if not secret:
        raise ValueError("Encryption secret must not be empty")
    master = hashlib.sha256(secret.encode("utf-8")).digest()
    enc_key = hmac.new(master, f"crapload.aead.enc:{salt}".encode(), hashlib.sha256).digest()
    mac_key = hmac.new(master, f"crapload.aead.mac:{salt}".encode(), hashlib.sha256).digest()
    return enc_key, mac_key


def _ctr_keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
    blocks: list[bytes] = []
    counter = 0
    remaining = length
    while remaining > 0:
        block_input = nonce + counter.to_bytes(4, "big")
        block = hmac.new(enc_key, block_input, hashlib.sha256).digest()
        take = min(len(block), remaining)
        blocks.append(block[:take])
        remaining -= take
        counter += 1
    return b"".join(blocks)


def _xor_bytes(data: bytes, keystream: bytes) -> bytes:
    return bytes(a ^ b for a, b in zip(data, keystream, strict=True))


def encrypt_value(plaintext: str, secret: str, *, salt: str = "field") -> str:
    """Encrypt ``plaintext`` with pure-stdlib Encrypt-then-MAC (HMAC-SHA256)."""
    if not isinstance(plaintext, str):
        raise TypeError("plaintext must be a str")
    enc_key, mac_key = _derive_aead_keys(secret, salt)
    nonce = secrets.token_bytes(16)
    pt_bytes = plaintext.encode("utf-8")
    ct_bytes = _xor_bytes(pt_bytes, _ctr_keystream(enc_key, nonce, len(pt_bytes)))
    mac_input = b"enc$v1|" + salt.encode("utf-8") + b"|" + nonce + ct_bytes
    tag = hmac.new(mac_key, mac_input, hashlib.sha256).digest()
    return f"enc$v1${_b64url_encode(nonce)}${_b64url_encode(ct_bytes)}${_b64url_encode(tag)}"


def decrypt_value(
    token: str,
    secret: str,
    *,
    salt: str = "field",
    fallback_secrets: Sequence[str] = (),
) -> str:
    """Verify and decrypt an ``enc$v1$...`` token created by ``encrypt_value``."""
    if not isinstance(token, str):
        raise SignatureError("Encrypted value must be a string")
    parts = token.split("$")
    if len(parts) != 5 or parts[0] != "enc" or parts[1] != "v1":
        raise SignatureError("Malformed encrypted token")
    try:
        nonce = _b64url_decode(parts[2])
        ct_bytes = _b64url_decode(parts[3])
        provided_tag = _b64url_decode(parts[4])
    except (ValueError, binascii.Error) as exc:
        raise SignatureError("Malformed base64 in encrypted token") from exc
    if len(nonce) != 16 or len(provided_tag) != 32:
        raise SignatureError("Invalid nonce or MAC tag length")

    candidates = [secret, *[s for s in fallback_secrets if s and s != secret]]
    mac_input = b"enc$v1|" + salt.encode("utf-8") + b"|" + nonce + ct_bytes
    for candidate in candidates:
        if not candidate:
            continue
        enc_key, mac_key = _derive_aead_keys(candidate, salt)
        expected_tag = hmac.new(mac_key, mac_input, hashlib.sha256).digest()
        if hmac.compare_digest(provided_tag, expected_tag):
            pt_bytes = _xor_bytes(ct_bytes, _ctr_keystream(enc_key, nonce, len(ct_bytes)))
            try:
                return pt_bytes.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise SignatureError("Decrypted payload is not valid UTF-8") from exc

    raise SignatureError("Invalid authentication tag or encryption key")
