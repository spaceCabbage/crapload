"""Authoritative Stripe sync, eager customer binding, entitlements, credits, and permissions."""

from __future__ import annotations

import contextlib
import inspect
import json
import os
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from crapload.billing.models import (
    CreditTransaction,
    Entitlement,
    Plan,
    StripeCustomer,
    Subscription,
    UsageEvent,
)
from crapload.billing.stripe import StripeClient
from crapload.cbv import BasePermission
from crapload.logging import get_logger
from crapload.orm.fields import utc_now
from crapload.orm.queryset import get_default_db
from crapload.workspaces.models import WorkspaceMember

if TYPE_CHECKING:
    from crapload.db.pool import DatabasePool
    from crapload.http.request import Request

_logger = get_logger("billing.sync")

_ACTIVE_SUB_STATUSES = ("active", "trialing")
_NORMALIZED_STATUSES = frozenset(
    {"active", "trialing", "past_due", "canceled", "unpaid", "incomplete", "paused", "none"}
)
STRIPE_CACHE_KEY_PREFIX = "crapload:stripe:customer:"

ALLOWED_STRIPE_EVENTS: frozenset[str] = frozenset(
    {
        "checkout.session.completed",
        "customer.subscription.created",
        "customer.subscription.updated",
        "customer.subscription.deleted",
        "customer.subscription.paused",
        "customer.subscription.resumed",
        "customer.subscription.pending_update_applied",
        "customer.subscription.pending_update_expired",
        "invoice.paid",
        "invoice.payment_failed",
        "invoice.payment_action_required",
        "invoice.upcoming",
        "invoice.marked_uncollectible",
        "invoice.payment_succeeded",
        "payment_intent.succeeded",
        "payment_intent.payment_failed",
        "payment_intent.canceled",
        "charge.refunded",
    }
)

type QuotaCounterFn = Callable[["Request", StripeCustomer, "DatabasePool"], int | Awaitable[int]]


class InsufficientCreditsError(ValueError):
    """Raised when a credit debit would reduce a customer's balance below zero."""


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _ts_to_dt(raw: Any) -> datetime | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return datetime.fromtimestamp(float(raw), tz=UTC)
    return None


def _normalize_status(raw_status: Any) -> str:
    val = str(raw_status or "none").strip().lower()
    if val in _NORMALIZED_STATUSES:
        return val
    if val == "incomplete_expired":
        return "canceled"
    return "none"


def _customer_id(customer: StripeCustomer | str) -> str:
    if isinstance(customer, StripeCustomer):
        if not customer.pk:
            raise ValueError("StripeCustomer must be saved before use")
        return str(customer.pk)
    return str(customer)


def _resolve_db(db: DatabasePool | None) -> DatabasePool:
    return db if db is not None else get_default_db()


def _resolve_request_db(request: Request) -> DatabasePool | None:
    if request.app is not None and request.app.db is not None:
        return request.app.db
    try:
        return get_default_db()
    except RuntimeError:
        return None


async def resolve_customer_for_request(
    request: Request,
    db: DatabasePool | None = None,
) -> StripeCustomer | None:
    """Resolve the ``StripeCustomer`` for the request's active workspace or user."""
    pool = db or _resolve_request_db(request)
    if pool is None:
        return None

    ws = request.state.get("workspace")
    if ws is not None and getattr(ws, "pk", None):
        cust = await StripeCustomer.objects.filter(workspace_id=str(ws.pk)).first(db=pool)
        if cust is not None:
            return cust

    user = request.user
    if user is not None and getattr(user, "pk", None):
        return await StripeCustomer.objects.filter(user_id=str(user.pk)).first(db=pool)

    return None


@contextlib.asynccontextmanager
async def _maybe_transaction(db: DatabasePool) -> Any:
    tx_fn = getattr(db, "transaction", None)
    if callable(tx_fn):
        async with tx_fn():
            yield
    else:
        yield


async def get_or_create_stripe_customer(
    owner_id: str | None,
    email: str = "",
    *,
    workspace_id: str | None = None,
    db: DatabasePool | None = None,
    stripe_client: StripeClient | None = None,
) -> StripeCustomer:
    """Eagerly resolve or create a ``StripeCustomer`` bound in Postgres before checkout."""
    pool = _resolve_db(db)
    if workspace_id:
        existing = await StripeCustomer.objects.filter(workspace_id=workspace_id).first(db=pool)
        if existing is not None:
            return existing
    elif owner_id:
        existing = await StripeCustomer.objects.filter(user_id=owner_id).first(db=pool)
        if existing is not None:
            return existing

    client = stripe_client or StripeClient(api_key=os.environ.get("STRIPE_API_KEY", ""))
    metadata: dict[str, Any] = {}
    if workspace_id:
        metadata["workspace_id"] = workspace_id
    if owner_id:
        metadata["user_id"] = owner_id

    created = await client.create_customer(email=email, metadata=metadata)
    return await StripeCustomer.objects.create(
        db=pool,
        user_id=None if workspace_id else owner_id,
        workspace_id=workspace_id,
        stripe_customer_id=str(created["id"]),
        email=email,
    )


async def _write_stripe_cache(
    redis: Any,
    stripe_customer_id: str,
    snapshot: dict[str, Any],
) -> None:
    if redis is None:
        return
    try:
        key = f"{STRIPE_CACHE_KEY_PREFIX}{stripe_customer_id}"
        res = redis.set(key, json.dumps(snapshot, separators=(",", ":")))
        if inspect.isawaitable(res):
            await res
    except Exception:
        _logger.warning(
            "Failed to update Valkey Stripe snapshot cache",
            extra={"stripe_customer_id": stripe_customer_id},
        )


def _extract_payment_method(sub_data: dict[str, Any]) -> tuple[str, str, dict[str, str] | None]:
    default_pm = sub_data.get("default_payment_method")
    if isinstance(default_pm, dict):
        card = default_pm.get("card")
        if isinstance(card, dict):
            brand = str(card.get("brand") or "")
            last4 = str(card.get("last4") or "")
            if brand or last4:
                return brand, last4, {"brand": brand, "last4": last4}
    return "", "", None


async def sync_stripe_data_to_db(
    stripe_customer_id: str,
    *,
    db: DatabasePool | None = None,
    redis: Any = None,
    stripe_client: StripeClient | None = None,
) -> dict[str, Any]:
    """Fetch live Stripe subscription state and atomically sync Postgres + optional Valkey."""
    if not stripe_customer_id:
        raise ValueError("stripe_customer_id is required")

    pool = _resolve_db(db)
    client = stripe_client or StripeClient(api_key=os.environ.get("STRIPE_API_KEY", ""))
    response = await client.list_subscriptions(
        stripe_customer_id,
        limit=1,
        status="all",
        expand=("data.default_payment_method",),
    )
    subs_data = list(response.get("data") or [])

    customer = await StripeCustomer.objects.filter(stripe_customer_id=stripe_customer_id).first(
        db=pool
    )
    if customer is None:
        customer = await StripeCustomer.objects.create(
            db=pool,
            stripe_customer_id=stripe_customer_id,
        )

    if not subs_data:
        async with _maybe_transaction(pool):
            existing_subs = await Subscription.objects.filter(customer=customer.pk).all(db=pool)
            for existing_sub in existing_subs:
                if existing_sub.status != "canceled":
                    existing_sub.status = "canceled"
                    existing_sub.cancel_at_period_end = False
                    await existing_sub.save(db=pool)

        snapshot: dict[str, Any] = {
            "stripe_customer_id": stripe_customer_id,
            "status": "none",
            "subscription_id": None,
            "price_id": None,
            "plan_slug": None,
            "quantity": 0,
            "cancel_at_period_end": False,
            "current_period_start": None,
            "current_period_end": None,
            "trial_end": None,
            "payment_method": None,
        }
        await _write_stripe_cache(redis, stripe_customer_id, snapshot)
        return snapshot

    sub_data = dict(subs_data[0])
    stripe_sub_id = str(sub_data.get("id") or "")
    status = _normalize_status(sub_data.get("status"))
    cancel_at_period_end = bool(sub_data.get("cancel_at_period_end", False))

    items_data = (sub_data.get("items") or {}).get("data") or []
    first_item = items_data[0] if items_data else {}
    price_obj = first_item.get("price") or {}
    price_id = str(price_obj.get("id") or "")
    quantity = int(first_item.get("quantity") or sub_data.get("quantity") or 1)

    period_start_dt = _ts_to_dt(sub_data.get("current_period_start"))
    period_end_dt = _ts_to_dt(sub_data.get("current_period_end"))
    trial_end_dt = _ts_to_dt(sub_data.get("trial_end"))
    pm_brand, pm_last4, pm_dict = _extract_payment_method(sub_data)

    metadata = dict(sub_data.get("metadata") or {})
    plan: Plan | None = None
    if price_id:
        plan = await Plan.objects.filter(stripe_price_id=price_id).first(db=pool)
    if plan is None and metadata.get("plan_id"):
        plan = await Plan.objects.filter(id=str(metadata["plan_id"])).first(db=pool)
    if plan is None and metadata.get("plan_slug"):
        plan = await Plan.objects.filter(slug=str(metadata["plan_slug"])).first(db=pool)

    sub_model_status = "canceled" if status == "none" else status
    async with _maybe_transaction(pool):
        existing_sub = await Subscription.objects.filter(
            stripe_subscription_id=stripe_sub_id
        ).first(db=pool)
        if existing_sub is None:
            if plan is not None:
                await Subscription.objects.create(
                    db=pool,
                    customer=customer,
                    plan=plan,
                    stripe_subscription_id=stripe_sub_id,
                    status=sub_model_status,
                    quantity=quantity,
                    cancel_at_period_end=cancel_at_period_end,
                    current_period_start=period_start_dt,
                    current_period_end=period_end_dt,
                    trial_end=trial_end_dt,
                    payment_method_brand=pm_brand,
                    payment_method_last4=pm_last4,
                )
        else:
            if plan is not None:
                existing_sub.plan = plan
            existing_sub.status = sub_model_status
            existing_sub.quantity = quantity
            existing_sub.cancel_at_period_end = cancel_at_period_end
            existing_sub.current_period_start = period_start_dt
            existing_sub.current_period_end = period_end_dt
            existing_sub.trial_end = trial_end_dt
            existing_sub.payment_method_brand = pm_brand
            existing_sub.payment_method_last4 = pm_last4
            await existing_sub.save(db=pool)

        if plan is not None and status in _ACTIVE_SUB_STATUSES:
            await EntitlementService.grant_from_plan(
                customer,
                plan,
                db=pool,
                expires_at=period_end_dt,
            )

    snapshot = {
        "stripe_customer_id": stripe_customer_id,
        "status": status,
        "subscription_id": stripe_sub_id or None,
        "price_id": price_id or None,
        "plan_slug": plan.slug if plan is not None else None,
        "quantity": quantity,
        "cancel_at_period_end": cancel_at_period_end,
        "current_period_start": period_start_dt.isoformat() if period_start_dt else None,
        "current_period_end": period_end_dt.isoformat() if period_end_dt else None,
        "trial_end": trial_end_dt.isoformat() if trial_end_dt else None,
        "payment_method": pm_dict,
    }
    await _write_stripe_cache(redis, stripe_customer_id, snapshot)
    return snapshot


def _extract_entitlement_bool(value_json: dict[str, Any]) -> bool:
    if "enabled" in value_json:
        return bool(value_json["enabled"])
    if "value" in value_json:
        return bool(value_json["value"])
    if "limit" in value_json:
        return bool(value_json["limit"])
    return bool(value_json)


def _extract_entitlement_quota(value_json: dict[str, Any], default: int = 0) -> int:
    for field_name in ("limit", "quota", "value"):
        if field_name in value_json:
            raw = value_json[field_name]
            if isinstance(raw, bool):
                return int(raw)
            if isinstance(raw, (int, float)):
                return int(raw)
    return default


class EntitlementService:
    """Service managing plan entitlements, quotas, credits, usage, and seat sync."""

    @staticmethod
    async def grant_from_plan(
        customer: StripeCustomer | str,
        plan: Plan,
        db: DatabasePool | None = None,
        *,
        expires_at: datetime | None = None,
    ) -> list[Entitlement]:
        """Materialize ``plan.entitlements`` onto ``Entitlement`` records for ``customer``."""
        pool = _resolve_db(db)
        cid = _customer_id(customer)
        granted: list[Entitlement] = []

        for key, raw_val in (plan.entitlements or {}).items():
            value_json = dict(raw_val) if isinstance(raw_val, dict) else {"value": raw_val}
            existing = await Entitlement.objects.filter(customer=cid, key=key).first(db=pool)
            if existing is not None:
                existing.value_json = value_json
                existing.expires_at = expires_at
                await existing.save(db=pool)
                granted.append(existing)
            else:
                ent = await Entitlement.objects.create(
                    db=pool,
                    customer=cid,
                    key=str(key),
                    value_json=value_json,
                    expires_at=expires_at,
                )
                granted.append(ent)
        return granted

    @staticmethod
    async def has_entitlement(
        customer: StripeCustomer | str,
        key: str,
        db: DatabasePool | None = None,
    ) -> bool:
        """Return True if ``customer`` holds an active, truthy entitlement for ``key``."""
        pool = _resolve_db(db)
        cid = _customer_id(customer)
        now = utc_now()

        ent = await Entitlement.objects.filter(customer=cid, key=key).first(db=pool)
        if ent is not None:
            if ent.expires_at is not None and _ensure_utc(ent.expires_at) <= now:
                return False
            return _extract_entitlement_bool(ent.value_json)

        sub = (
            await Subscription.objects.filter(
                customer=cid,
                status__in=_ACTIVE_SUB_STATUSES,
            )
            .select_related("plan")
            .first(db=pool)
        )
        if sub is not None:
            plan = sub.plan
            if plan is None and sub.plan_id:
                plan = await Plan.objects.filter(id=sub.plan_id).first(db=pool)
            if plan is not None and key in (plan.entitlements or {}):
                raw_val = plan.entitlements[key]
                if isinstance(raw_val, dict):
                    return _extract_entitlement_bool(raw_val)
                return bool(raw_val)
        return False

    @staticmethod
    async def get_quota(
        customer: StripeCustomer | str,
        key: str,
        db: DatabasePool | None = None,
        *,
        default: int = 0,
    ) -> int:
        """Return the integer quota for ``key`` on ``customer`` (or ``default``)."""
        pool = _resolve_db(db)
        cid = _customer_id(customer)
        now = utc_now()

        ent = await Entitlement.objects.filter(customer=cid, key=key).first(db=pool)
        if ent is not None:
            if ent.expires_at is not None and _ensure_utc(ent.expires_at) <= now:
                return default
            return _extract_entitlement_quota(ent.value_json, default=default)

        sub = (
            await Subscription.objects.filter(
                customer=cid,
                status__in=_ACTIVE_SUB_STATUSES,
            )
            .select_related("plan")
            .first(db=pool)
        )
        if sub is not None:
            plan = sub.plan
            if plan is None and sub.plan_id:
                plan = await Plan.objects.filter(id=sub.plan_id).first(db=pool)
            if plan is not None and key in (plan.entitlements or {}):
                raw_val = plan.entitlements[key]
                if isinstance(raw_val, dict):
                    return _extract_entitlement_quota(raw_val, default=default)
                if isinstance(raw_val, (int, float)) and not isinstance(raw_val, bool):
                    return int(raw_val)
        return default

    @staticmethod
    async def get_credit_balance(
        customer: StripeCustomer | str,
        db: DatabasePool | None = None,
    ) -> int:
        """Return the current credit balance for ``customer``."""
        pool = _resolve_db(db)
        cid = _customer_id(customer)
        txs = await CreditTransaction.objects.filter(customer=cid).all(db=pool)
        return sum(int(tx.amount) for tx in txs)

    @staticmethod
    async def adjust_credits(
        customer: StripeCustomer | str,
        amount: int,
        reason: str,
        reference_id: str = "",
        db: DatabasePool | None = None,
    ) -> CreditTransaction:
        """Grant (+amount) or debit (-amount) credits idempotently by ``reference_id``."""
        pool = _resolve_db(db)
        cid = _customer_id(customer)
        delta = int(amount)

        async with _maybe_transaction(pool):
            if reference_id:
                existing = await CreditTransaction.objects.filter(
                    customer=cid,
                    reference_id=reference_id,
                ).first(db=pool)
                if existing is not None:
                    return existing

            current = await EntitlementService.get_credit_balance(cid, db=pool)
            new_balance = current + delta
            if new_balance < 0:
                raise InsufficientCreditsError(
                    f"Insufficient credits: balance {current} cannot cover debit {abs(delta)}"
                )

            return await CreditTransaction.objects.create(
                db=pool,
                customer=cid,
                amount=delta,
                balance_after=new_balance,
                reason=reason,
                reference_id=reference_id,
            )

    @staticmethod
    async def record_usage(
        customer: StripeCustomer | str,
        metric_name: str,
        quantity: int,
        idempotency_key: str,
        db: DatabasePool | None = None,
        *,
        subscription: Subscription | None = None,
        stripe_client: StripeClient | None = None,
    ) -> UsageEvent:
        """Record an idempotent metered usage event and optionally forward to Stripe."""
        pool = _resolve_db(db)
        cid = _customer_id(customer)

        existing = await UsageEvent.objects.filter(idempotency_key=idempotency_key).first(db=pool)
        if existing is not None:
            return existing

        resolved_sub = subscription
        if resolved_sub is None:
            resolved_sub = await Subscription.objects.filter(
                customer=cid,
                status__in=_ACTIVE_SUB_STATUSES,
            ).first(db=pool)

        event = await UsageEvent.objects.create(
            db=pool,
            customer=cid,
            subscription=resolved_sub,
            metric_name=metric_name,
            quantity=int(quantity),
            idempotency_key=idempotency_key,
            reported_at=utc_now(),
        )

        if stripe_client is not None:
            cust_obj = (
                customer
                if isinstance(customer, StripeCustomer)
                else await StripeCustomer.objects.filter(id=cid).first(db=pool)
            )
            if cust_obj is not None and cust_obj.stripe_customer_id:
                await stripe_client.create_meter_event(
                    event_name=metric_name,
                    stripe_customer_id=cust_obj.stripe_customer_id,
                    value=int(quantity),
                    identifier=idempotency_key,
                )

        return event

    @staticmethod
    async def sync_workspace_seats(
        workspace_id: str,
        db: DatabasePool | None = None,
        stripe_client: StripeClient | None = None,
    ) -> int:
        """Sync active ``WorkspaceMember`` count to the workspace's Stripe subscription."""
        pool = _resolve_db(db)
        seat_count = await WorkspaceMember.objects.filter(workspace=workspace_id).count(db=pool)

        cust = await StripeCustomer.objects.filter(workspace_id=workspace_id).first(db=pool)
        if cust is None:
            return seat_count

        sub = await Subscription.objects.filter(
            customer=cust.pk,
            status__in=_ACTIVE_SUB_STATUSES,
        ).first(db=pool)
        if sub is not None and sub.quantity != seat_count:
            sub.quantity = seat_count
            await sub.save(db=pool)
            if stripe_client is not None and sub.stripe_subscription_id:
                await stripe_client.update_subscription(
                    sub.stripe_subscription_id,
                    quantity=seat_count,
                )
        return seat_count


class HasEntitlement(BasePermission):
    """CBV permission requiring an active entitlement ``key`` on the request customer."""

    def __init__(self, key: str) -> None:
        self.key = key

    async def has_permission(self, request: Request, view: Any) -> bool:
        db = _resolve_request_db(request)
        if db is None:
            return False
        customer = await resolve_customer_for_request(request, db=db)
        if customer is None:
            return False
        return await EntitlementService.has_entitlement(customer, self.key, db=db)


class WithinQuota(BasePermission):
    """CBV permission enforcing ``counter_fn(request, customer, db) < quota``."""

    def __init__(self, quota_key: str, counter_fn: QuotaCounterFn) -> None:
        self.quota_key = quota_key
        self.counter_fn = counter_fn

    async def has_permission(self, request: Request, view: Any) -> bool:
        db = _resolve_request_db(request)
        if db is None:
            return False
        customer = await resolve_customer_for_request(request, db=db)
        if customer is None:
            return False
        limit = await EntitlementService.get_quota(customer, self.quota_key, db=db)
        if limit <= 0:
            return False
        used = self.counter_fn(request, customer, db)
        if inspect.isawaitable(used):
            used = await used
        return int(used) < limit


__all__ = [
    "ALLOWED_STRIPE_EVENTS",
    "EntitlementService",
    "HasEntitlement",
    "InsufficientCreditsError",
    "STRIPE_CACHE_KEY_PREFIX",
    "WithinQuota",
    "get_or_create_stripe_customer",
    "resolve_customer_for_request",
    "sync_stripe_data_to_db",
]
