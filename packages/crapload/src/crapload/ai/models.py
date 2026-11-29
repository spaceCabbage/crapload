"""ORM models for AI/LLM token and cost usage tracking."""

from __future__ import annotations

from typing import Any

from crapload.orm import BaseModel, Field, JSONField


class AIUsageRecord(BaseModel):
    """Per-user / per-workspace AI completion usage and microcent cost ledger."""

    user_id: str | None = Field(
        nullable=True, default=None, max_length=26, index=True, python_type=str
    )
    workspace_id: str | None = Field(
        nullable=True, default=None, max_length=26, index=True, python_type=str
    )
    provider: str = Field(max_length=64, index=True, python_type=str)
    model: str = Field(max_length=128, index=True, python_type=str)
    prompt_tokens: int = Field(default=0, python_type=int)
    completion_tokens: int = Field(default=0, python_type=int)
    total_tokens: int = Field(default=0, python_type=int)
    cost_microcents: int = Field(default=0, python_type=int)
    metadata: dict[str, Any] = JSONField(default_factory=dict, python_type=dict)


__all__ = ["AIUsageRecord"]
