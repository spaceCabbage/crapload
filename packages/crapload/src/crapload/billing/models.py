"""ORM models for Stripe billing, subscriptions, orders, credits, usage, and entitlements."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from crapload.orm import BaseModel, Field, ForeignKey, JSONField
from crapload.orm.fields import utc_now


class StripeCustomer(BaseModel):
    """Mapping between a local user or workspace and a Stripe customer ID."""

    user_id: str | None = Field(
        nullable=True, default=None, max_length=26, index=True, python_type=str
    )
    workspace_id: str | None = Field(
        nullable=True, default=None, max_length=26, index=True, python_type=str
    )
    stripe_customer_id: str = Field(unique=True, max_length=128, python_type=str)
    email: str = Field(default="", max_length=254, python_type=str)


class Plan(BaseModel):
    """Product/price plan supporting one-time, subscription, seat, metered, or credit billing."""

    slug: str = Field(unique=True, max_length=120, python_type=str)
    name: str = Field(max_length=150, python_type=str)
    stripe_product_id: str = Field(default="", max_length=128, python_type=str)
    stripe_price_id: str = Field(default="", max_length=128, index=True, python_type=str)
    billing_mode: str = Field(
        default="subscription",
        max_length=32,
        choices=("one_time", "subscription", "seat", "metered", "credits"),
        python_type=str,
    )
    interval: str = Field(default="month", max_length=32, python_type=str)
    unit_amount_cents: int = Field(default=0, python_type=int)
    currency: str = Field(default="usd", max_length=12, python_type=str)
    trial_days: int = Field(default=0, python_type=int)
    entitlements: dict[str, Any] = JSONField(default_factory=dict, python_type=dict)
    is_active: bool = Field(default=True, index=True, python_type=bool)


class Subscription(BaseModel):
    """Synchronized Stripe subscription state."""

    customer: StripeCustomer = ForeignKey(StripeCustomer, on_delete="CASCADE")
    plan: Plan = ForeignKey(Plan, on_delete="RESTRICT")
    stripe_subscription_id: str = Field(unique=True, max_length=128, python_type=str)
    status: str = Field(
        default="active",
        max_length=32,
        choices=(
            "trialing",
            "active",
            "past_due",
            "canceled",
            "unpaid",
            "incomplete",
            "paused",
        ),
        index=True,
        python_type=str,
    )
    quantity: int = Field(default=1, python_type=int)
    cancel_at_period_end: bool = Field(default=False, python_type=bool)
    current_period_start: datetime | None = Field(nullable=True, default=None, python_type=datetime)
    current_period_end: datetime | None = Field(nullable=True, default=None, python_type=datetime)
    trial_end: datetime | None = Field(nullable=True, default=None, python_type=datetime)
    payment_method_brand: str = Field(default="", max_length=32, python_type=str)
    payment_method_last4: str = Field(default="", max_length=4, python_type=str)


class Order(BaseModel):
    """One-time purchase, credit pack, or invoice payment record."""

    customer: StripeCustomer = ForeignKey(StripeCustomer, on_delete="CASCADE")
    plan: Plan = ForeignKey(Plan, on_delete="RESTRICT")
    stripe_session_id: str = Field(default="", max_length=255, index=True, python_type=str)
    stripe_payment_intent_id: str = Field(default="", max_length=255, index=True, python_type=str)
    amount_cents: int = Field(default=0, python_type=int)
    currency: str = Field(default="usd", max_length=12, python_type=str)
    status: str = Field(
        default="pending",
        max_length=32,
        choices=("pending", "paid", "refunded", "failed"),
        index=True,
        python_type=str,
    )
    invoice_url: str = Field(default="", max_length=2048, python_type=str)


class CreditTransaction(BaseModel):
    """Append-only credit ledger entry (+ grants / - debits) with idempotency reference."""

    customer: StripeCustomer = ForeignKey(StripeCustomer, on_delete="CASCADE")
    amount: int = Field(python_type=int)
    balance_after: int = Field(python_type=int)
    reason: str = Field(max_length=255, python_type=str)
    reference_id: str = Field(default="", max_length=255, index=True, python_type=str)


class UsageEvent(BaseModel):
    """Idempotent metered usage event reported locally and optionally to Stripe."""

    customer: StripeCustomer = ForeignKey(StripeCustomer, on_delete="CASCADE")
    subscription: Subscription | None = ForeignKey(
        Subscription, on_delete="CASCADE", nullable=True, default=None
    )
    metric_name: str = Field(max_length=128, index=True, python_type=str)
    quantity: int = Field(python_type=int)
    idempotency_key: str = Field(unique=True, max_length=255, python_type=str)
    reported_at: datetime = Field(default_factory=utc_now, index=True, python_type=datetime)


class Entitlement(BaseModel):
    """Granted feature flag or numeric quota for a ``StripeCustomer``."""

    customer: StripeCustomer = ForeignKey(StripeCustomer, on_delete="CASCADE")
    key: str = Field(max_length=120, index=True, python_type=str)
    value_json: dict[str, Any] = JSONField(default_factory=dict, python_type=dict)
    expires_at: datetime | None = Field(
        nullable=True, default=None, index=True, python_type=datetime
    )

    class Meta:
        indexes = [
            {"columns": ["customer_id", "key"], "unique": True},
        ]


__all__ = [
    "CreditTransaction",
    "Entitlement",
    "Order",
    "Plan",
    "StripeCustomer",
    "Subscription",
    "UsageEvent",
]
