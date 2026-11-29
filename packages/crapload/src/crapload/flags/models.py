"""ORM models for feature flags and dynamic runtime settings."""

from __future__ import annotations

from typing import Any

from crapload.orm import BaseModel, Field, JSONField, ValidationError


def _validate_rollout_percent(value: Any) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0 or value > 100:
        raise ValidationError("rollout_percent must be an integer between 0 and 100")


class FeatureFlag(BaseModel):
    """Toggleable feature flag with percentage rollout and targeting rules."""

    key: str = Field(unique=True, max_length=120, python_type=str)
    enabled: bool = Field(default=False, python_type=bool)
    description: str = Field(default="", python_type=str)
    rollout_percent: int = Field(
        default=100,
        validators=(_validate_rollout_percent,),
        python_type=int,
    )
    rules: dict[str, Any] = JSONField(default_factory=dict, python_type=dict)


class RuntimeSetting(BaseModel):
    """Dynamic zero-redeploy runtime configuration setting stored in PostgreSQL."""

    key: str = Field(unique=True, max_length=120, python_type=str)
    value: Any = JSONField(default=None, nullable=True, python_type=dict)
    description: str = Field(default="", python_type=str)
    is_secret: bool = Field(default=False, python_type=bool)


__all__ = ["FeatureFlag", "RuntimeSetting"]
