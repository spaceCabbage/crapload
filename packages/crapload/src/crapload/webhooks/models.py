"""ORM models for inbound and outbound webhooks."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from crapload.orm import BaseModel, Field, ForeignKey, JSONField


class InboundWebhookEvent(BaseModel):
    """Persisted inbound webhook event with per-provider deduplication key."""

    provider: str = Field(max_length=64, index=True, python_type=str)
    event_id: str = Field(max_length=255, index=True, python_type=str)
    event_type: str = Field(max_length=128, index=True, python_type=str)
    payload: dict[str, Any] = JSONField(default_factory=dict, python_type=dict)
    signature_valid: bool = Field(default=True, python_type=bool)
    processed_at: datetime | None = Field(nullable=True, default=None, python_type=datetime)
    status: str = Field(max_length=32, default="received", index=True, python_type=str)

    class Meta:
        indexes = [
            {"columns": ["provider", "event_id"], "unique": True},
        ]


class WebhookEndpoint(BaseModel):
    """Customer-configured outbound webhook destination."""

    workspace_id: str | None = Field(
        nullable=True, default=None, max_length=26, index=True, python_type=str
    )
    owner_id: str | None = Field(
        nullable=True, default=None, max_length=26, index=True, python_type=str
    )
    url: str = Field(max_length=2048, python_type=str)
    secret: str = Field(max_length=255, python_type=str)
    events: list[str] = JSONField(default_factory=list, python_type=list)
    is_active: bool = Field(default=True, index=True, python_type=bool)
    description: str = Field(default="", max_length=500, python_type=str)

    def subscribes_to(self, event_type: str) -> bool:
        """Return True if this endpoint should receive ``event_type``."""
        if not self.is_active:
            return False
        if not self.events:
            return True
        for pattern in self.events:
            if pattern == "*" or pattern == event_type:
                return True
            if pattern.endswith(".*") and event_type.startswith(pattern[:-1]):
                return True
        return False


class WebhookDelivery(BaseModel):
    """Outbound webhook delivery attempt and retry state."""

    endpoint: WebhookEndpoint = ForeignKey(WebhookEndpoint, on_delete="CASCADE")
    event_type: str = Field(max_length=128, index=True, python_type=str)
    payload: dict[str, Any] = JSONField(default_factory=dict, python_type=dict)
    status_code: int | None = Field(nullable=True, default=None, python_type=int)
    attempts: int = Field(default=0, python_type=int)
    success: bool = Field(default=False, index=True, python_type=bool)
    response_body: str = Field(default="", python_type=str)
    next_retry_at: datetime | None = Field(
        nullable=True, default=None, index=True, python_type=datetime
    )


__all__ = [
    "InboundWebhookEvent",
    "WebhookDelivery",
    "WebhookEndpoint",
]
