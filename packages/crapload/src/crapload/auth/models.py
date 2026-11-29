"""Authentication ORM models: sessions, personal access tokens, email tokens, passkeys, OAuth."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from crapload.orm import BaseModel, Field, ForeignKey, JSONField
from crapload.orm.fields import utc_now
from crapload.rbac.models import User


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class Session(BaseModel):
    """Server-side authenticated session storing only SHA-256 token digests."""

    user: User = ForeignKey(User, on_delete="CASCADE")
    token_hash: str = Field(unique=True, max_length=64, python_type=str)
    csrf_secret: str = Field(max_length=128, default="", python_type=str)
    ip_address: str = Field(max_length=64, default="", python_type=str)
    user_agent: str = Field(max_length=512, default="", python_type=str)
    expires_at: datetime = Field(index=True, python_type=datetime)
    revoked_at: datetime | None = Field(nullable=True, default=None, python_type=datetime)
    last_seen_at: datetime | None = Field(nullable=True, default=None, python_type=datetime)

    def is_active(self, now: datetime | None = None) -> bool:
        """Return True if this session is unrevoked and unexpired."""
        if self.revoked_at is not None:
            return False
        if self.expires_at is None:
            return False
        current = _ensure_utc(now or utc_now())
        return _ensure_utc(self.expires_at) > current


class PersonalAccessToken(BaseModel):
    """Scoped API personal access token storing only SHA-256 token digests."""

    user: User = ForeignKey(User, on_delete="CASCADE")
    name: str = Field(max_length=100, python_type=str)
    prefix: str = Field(max_length=16, index=True, python_type=str)
    token_hash: str = Field(unique=True, max_length=64, python_type=str)
    scopes: list[str] = JSONField(default_factory=list, python_type=list)
    expires_at: datetime | None = Field(nullable=True, default=None, python_type=datetime)
    last_used_at: datetime | None = Field(nullable=True, default=None, python_type=datetime)
    revoked_at: datetime | None = Field(nullable=True, default=None, python_type=datetime)

    def is_active(self, now: datetime | None = None) -> bool:
        """Return True if this PAT is unrevoked and unexpired."""
        if self.revoked_at is not None:
            return False
        if self.expires_at is not None:
            current = _ensure_utc(now or utc_now())
            if _ensure_utc(self.expires_at) <= current:
                return False
        return True


class EmailToken(BaseModel):
    """Single-use hashed token for email verification, password resets, and magic links."""

    user: User = ForeignKey(User, on_delete="CASCADE")
    purpose: str = Field(
        max_length=32,
        choices=("verify_email", "password_reset", "magic_link"),
        python_type=str,
    )
    token_hash: str = Field(unique=True, max_length=64, python_type=str)
    expires_at: datetime = Field(index=True, python_type=datetime)
    used_at: datetime | None = Field(nullable=True, default=None, python_type=datetime)

    def is_valid(self, now: datetime | None = None) -> bool:
        """Return True if this token is unused and unexpired."""
        if self.used_at is not None or self.expires_at is None:
            return False
        current = _ensure_utc(now or utc_now())
        return _ensure_utc(self.expires_at) > current


class WebAuthnCredential(BaseModel):
    """Registered FIDO2/WebAuthn passkey credential."""

    user: User = ForeignKey(User, on_delete="CASCADE")
    credential_id: str = Field(unique=True, max_length=512, python_type=str)
    public_key_cbor: str = Field(python_type=str)
    sign_count: int = Field(default=0, python_type=int)
    name: str = Field(max_length=100, default="Passkey", python_type=str)
    transports: list[str] = JSONField(default_factory=list, python_type=list)
    last_used_at: datetime | None = Field(nullable=True, default=None, python_type=datetime)


class OAuthAccount(BaseModel):
    """Linked external OAuth2/OIDC provider identity."""

    user: User = ForeignKey(User, on_delete="CASCADE")
    provider: str = Field(max_length=50, index=True, python_type=str)
    provider_user_id: str = Field(max_length=255, index=True, python_type=str)
    email: str = Field(max_length=254, default="", python_type=str)
    raw_profile: dict[str, Any] = JSONField(default_factory=dict, python_type=dict)


__all__ = [
    "EmailToken",
    "OAuthAccount",
    "PersonalAccessToken",
    "Session",
    "WebAuthnCredential",
]
