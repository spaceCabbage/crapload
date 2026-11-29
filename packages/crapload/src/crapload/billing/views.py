"""CBVs for billing plans, checkout, success sync, portal, status, and Stripe webhooks."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

from crapload.billing.entitlements import (
    ALLOWED_STRIPE_EVENTS,
    EntitlementService,
    get_or_create_stripe_customer,
    resolve_customer_for_request,
    sync_stripe_data_to_db,
)
from crapload.billing.models import (
    Entitlement,
    Order,
    Plan,
    StripeCustomer,
    Subscription,
)
from crapload.billing.stripe import StripeClient, StripeSignatureError, verify_stripe_signature
from crapload.cbv import AllowAny, APIView, IsAuthenticated, Schema
from crapload.http.exceptions import (
    BadRequestError,
    NotFoundError,
    ServiceUnavailableError,
    UnauthorizedError,
)
from crapload.http.response import JSONResponse, RedirectResponse, Response
from crapload.logging import get_logger
from crapload.orm.fields import utc_now
from crapload.orm.queryset import get_default_db
from crapload.webhooks.models import InboundWebhookEvent

if TYPE_CHECKING:
    from crapload.db.pool import DatabasePool
    from crapload.http.request import Request

_logger = get_logger("billing.views")


def _require_db(request: Request) -> DatabasePool:
    if request.app is not None and request.app.db is not None:
        return request.app.db
    try:
        return get_default_db()
    except RuntimeError as exc:
        raise ServiceUnavailableError("Database is not configured") from exc


def _resolve_redis(request: Request) -> Any:
    return getattr(request.app, "redis", None) if request.app is not None else None


def _resolve_stripe_client(view: Any, request: Request) -> StripeClient:
    client = getattr(view, "stripe_client", None)
    if client is not None:
        return client
    if request.app is not None:
        app_client = getattr(request.app, "stripe_client", None)
        if app_client is not None:
            return app_client

    settings = request.app.settings if request.app is not None else None
    api_key = (
        getattr(settings, "stripe_api_key", "") if settings is not None else ""
    ) or os.environ.get("STRIPE_API_KEY", "")
    webhook_secret = (
        getattr(settings, "stripe_webhook_secret", "") if settings is not None else ""
    ) or os.environ.get("STRIPE_WEBHOOK_SECRET", "")
    return StripeClient(api_key=api_key, webhook_secret=webhook_secret)


def _validate_safe_return_to(raw_path: str | None) -> str:
    """Validate that ``return_to`` is a safe relative ``/`` path (prevent open redirects)."""
    if raw_path is None or raw_path == "":
        return "/"
    candidate = raw_path.strip()
    if (
        not candidate.startswith("/")
        or candidate.startswith("//")
        or candidate.startswith("/\\")
        or "\\" in candidate
        or "\r" in candidate
        or "\n" in candidate
        or "://" in candidate
    ):
        raise BadRequestError("return_to must be a safe relative path starting with '/'")
    return candidate


def _serialize_plan(plan: Plan) -> dict[str, Any]:
    return {
        "id": plan.pk,
        "slug": plan.slug,
        "name": plan.name,
        "stripe_product_id": plan.stripe_product_id,
        "stripe_price_id": plan.stripe_price_id,
        "billing_mode": plan.billing_mode,
        "interval": plan.interval,
        "unit_amount_cents": plan.unit_amount_cents,
        "currency": plan.currency,
        "trial_days": plan.trial_days,
        "entitlements": dict(plan.entitlements or {}),
        "is_active": bool(plan.is_active),
    }


def _serialize_subscription(sub: Subscription) -> dict[str, Any]:
    pm = (
        {"brand": sub.payment_method_brand, "last4": sub.payment_method_last4}
        if (sub.payment_method_brand or sub.payment_method_last4)
        else None
    )
    return {
        "id": sub.pk,
        "plan_id": sub.plan_id,
        "stripe_subscription_id": sub.stripe_subscription_id,
        "status": sub.status,
        "quantity": sub.quantity,
        "cancel_at_period_end": bool(sub.cancel_at_period_end),
        "current_period_start": (
            sub.current_period_start.isoformat() if sub.current_period_start else None
        ),
        "current_period_end": (
            sub.current_period_end.isoformat() if sub.current_period_end else None
        ),
        "trial_end": sub.trial_end.isoformat() if sub.trial_end else None,
        "payment_method": pm,
    }


def _serialize_order(order: Order) -> dict[str, Any]:
    return {
        "id": order.pk,
        "plan_id": order.plan_id,
        "stripe_session_id": order.stripe_session_id,
        "stripe_payment_intent_id": order.stripe_payment_intent_id,
        "amount_cents": order.amount_cents,
        "currency": order.currency,
        "status": order.status,
        "invoice_url": order.invoice_url,
        "created_at": order.created_at.isoformat() if order.created_at else None,
    }


class CheckoutRequestSchema(Schema):
    plan_slug: str
    success_url: str
    cancel_url: str
    quantity: int = 1
    allow_promotion_codes: bool = True


class PortalRequestSchema(Schema):
    return_url: str


class BillingPlansView(APIView):
    """Publicly list active billing plans."""

    permission_classes = (AllowAny,)

    async def get(self, request: Request, **kwargs: Any) -> Response:
        db = _require_db(request)
        plans = await Plan.objects.filter(is_active=True).order_by("unit_amount_cents").all(db=db)
        return JSONResponse({"items": [_serialize_plan(p) for p in plans]})


class BillingCheckoutView(APIView):
    """Eagerly bind a Stripe Customer and create a Stripe Checkout Session."""

    permission_classes = (IsAuthenticated,)
    stripe_client: StripeClient | None = None
    input_schema = CheckoutRequestSchema

    async def post(self, request: Request, **kwargs: Any) -> Response:
        db = _require_db(request)
        payload = CheckoutRequestSchema.validate(await request.json())
        if payload.quantity < 1:
            raise BadRequestError("quantity must be >= 1")

        plan = await Plan.objects.filter(slug=payload.plan_slug, is_active=True).first(db=db)
        if plan is None:
            raise NotFoundError("Billing plan not found")
        if not plan.stripe_price_id:
            raise BadRequestError("Plan does not have a configured stripe_price_id")

        stripe_client = _resolve_stripe_client(self, request)
        ws = request.state.get("workspace")
        workspace_id = str(ws.pk) if ws is not None and getattr(ws, "pk", None) else None
        user_id = str(request.user.pk) if request.user is not None else None
        email = str(getattr(request.user, "email", "") or "")

        customer = await get_or_create_stripe_customer(
            user_id,
            email,
            workspace_id=workspace_id,
            db=db,
            stripe_client=stripe_client,
        )

        mode = "payment" if plan.billing_mode in ("one_time", "credits") else "subscription"
        session_meta: dict[str, Any] = {
            "plan_id": str(plan.pk),
            "plan_slug": plan.slug,
            "customer_id": str(customer.pk),
        }
        if workspace_id:
            session_meta["workspace_id"] = workspace_id
        if user_id:
            session_meta["user_id"] = user_id

        session = await stripe_client.create_checkout_session(
            mode=mode,
            success_url=payload.success_url,
            cancel_url=payload.cancel_url,
            customer=customer.stripe_customer_id,
            price_id=plan.stripe_price_id,
            quantity=payload.quantity,
            trial_period_days=plan.trial_days if mode == "subscription" else None,
            allow_promotion_codes=payload.allow_promotion_codes,
            metadata=session_meta,
        )

        if mode == "payment":
            await Order.objects.create(
                db=db,
                customer=customer,
                plan=plan,
                stripe_session_id=str(session.get("id", "")),
                stripe_payment_intent_id=str(session.get("payment_intent") or ""),
                amount_cents=int(plan.unit_amount_cents) * int(payload.quantity),
                currency=plan.currency,
                status="pending",
            )

        return JSONResponse(
            {
                "session_id": session.get("id"),
                "url": session.get("url"),
                "mode": mode,
                "stripe_customer_id": customer.stripe_customer_id,
            }
        )


class BillingSuccessSyncView(APIView):
    """Race-free checkout return endpoint syncing live Stripe state before redirect."""

    permission_classes = (IsAuthenticated,)
    stripe_client: StripeClient | None = None

    async def get(self, request: Request, **kwargs: Any) -> Response:
        db = _require_db(request)
        return_to = _validate_safe_return_to(request.query_params.get("return_to"))

        customer = await resolve_customer_for_request(request, db=db)
        if customer is None:
            raise NotFoundError("No billing customer found")

        stripe_client = _resolve_stripe_client(self, request)
        await sync_stripe_data_to_db(
            customer.stripe_customer_id,
            db=db,
            redis=_resolve_redis(request),
            stripe_client=stripe_client,
        )
        return RedirectResponse(return_to, status_code=302)


class BillingPortalView(APIView):
    """Create a Stripe Billing Portal session for the authenticated customer."""

    permission_classes = (IsAuthenticated,)
    stripe_client: StripeClient | None = None
    input_schema = PortalRequestSchema

    async def post(self, request: Request, **kwargs: Any) -> Response:
        db = _require_db(request)
        payload = PortalRequestSchema.validate(await request.json())
        customer = await resolve_customer_for_request(request, db=db)
        if customer is None:
            raise NotFoundError("No billing customer found")

        stripe_client = _resolve_stripe_client(self, request)
        portal = await stripe_client.create_portal_session(
            customer=customer.stripe_customer_id,
            return_url=payload.return_url,
        )
        return JSONResponse({"url": portal.get("url")})


class BillingStatusView(APIView):
    """Return current subscription, orders, credit balance, and active entitlements."""

    permission_classes = (IsAuthenticated,)

    async def get(self, request: Request, **kwargs: Any) -> Response:
        db = _require_db(request)
        customer = await resolve_customer_for_request(request, db=db)
        if customer is None:
            return JSONResponse(
                {
                    "customer": None,
                    "subscription": None,
                    "orders": [],
                    "credit_balance": 0,
                    "entitlements": {},
                }
            )

        subs = (
            await Subscription.objects.filter(customer=customer.pk)
            .order_by("-created_at")
            .all(db=db)
        )
        active_sub = next((s for s in subs if s.status in ("active", "trialing")), None)
        current_sub = active_sub or (subs[0] if subs else None)

        orders = await Order.objects.filter(customer=customer.pk).order_by("-created_at").all(db=db)
        credit_balance = await EntitlementService.get_credit_balance(customer, db=db)

        now = utc_now()
        ents = await Entitlement.objects.filter(customer=customer.pk).all(db=db)
        active_ents: dict[str, Any] = {}
        for ent in ents:
            if ent.expires_at is None or ent.expires_at > now:
                active_ents[ent.key] = ent.value_json

        return JSONResponse(
            {
                "customer": {
                    "id": customer.pk,
                    "stripe_customer_id": customer.stripe_customer_id,
                    "email": customer.email,
                    "user_id": customer.user_id,
                    "workspace_id": customer.workspace_id,
                },
                "subscription": _serialize_subscription(current_sub) if current_sub else None,
                "orders": [_serialize_order(o) for o in orders],
                "credit_balance": credit_balance,
                "entitlements": active_ents,
            }
        )


class StripeWebhookView(APIView):
    """Verified, deduplicated, allowlisted Stripe webhook receiver."""

    permission_classes = (AllowAny,)
    stripe_client: StripeClient | None = None
    webhook_secret: str = ""

    def _get_webhook_secret(self, request: Request) -> str:
        if self.webhook_secret:
            return self.webhook_secret
        return _resolve_stripe_client(self, request).webhook_secret

    async def _resolve_or_create_customer(
        self,
        stripe_cust_id: str,
        metadata: dict[str, Any],
        email: str,
        db: DatabasePool,
    ) -> StripeCustomer | None:
        if not stripe_cust_id:
            return None
        existing = await StripeCustomer.objects.filter(stripe_customer_id=stripe_cust_id).first(
            db=db
        )
        if existing is not None:
            return existing
        return await StripeCustomer.objects.create(
            db=db,
            stripe_customer_id=stripe_cust_id,
            user_id=metadata.get("user_id"),
            workspace_id=metadata.get("workspace_id"),
            email=email,
        )

    async def _resolve_plan(
        self,
        *,
        plan_id: str | None = None,
        price_id: str | None = None,
        db: DatabasePool,
    ) -> Plan | None:
        if plan_id:
            plan = await Plan.objects.filter(id=plan_id).first(db=db)
            if plan is not None:
                return plan
        if price_id:
            return await Plan.objects.filter(stripe_price_id=price_id).first(db=db)
        return None

    async def _record_one_time_ledger(
        self,
        event_id: str,
        event_type: str,
        obj: dict[str, Any],
        db: DatabasePool,
    ) -> None:
        stripe_cust_id = str(obj.get("customer") or "")
        metadata = dict(obj.get("metadata") or {})

        if event_type == "checkout.session.completed" and str(obj.get("mode") or "") == "payment":
            email = str(
                obj.get("customer_email") or (obj.get("customer_details") or {}).get("email") or ""
            )
            customer = await self._resolve_or_create_customer(stripe_cust_id, metadata, email, db)
            if customer is None:
                return
            plan = await self._resolve_plan(plan_id=metadata.get("plan_id"), db=db)
            session_id = str(obj.get("id") or "")
            payment_intent = str(obj.get("payment_intent") or "")
            order = (
                await Order.objects.filter(stripe_session_id=session_id).first(db=db)
                if session_id
                else None
            )
            if order is not None:
                order.status = "paid"
                if payment_intent:
                    order.stripe_payment_intent_id = payment_intent
                await order.save(db=db)
            elif plan is not None:
                await Order.objects.create(
                    db=db,
                    customer=customer,
                    plan=plan,
                    stripe_session_id=session_id,
                    stripe_payment_intent_id=payment_intent,
                    amount_cents=int(obj.get("amount_total") or plan.unit_amount_cents),
                    currency=str(obj.get("currency") or plan.currency),
                    status="paid",
                )
            if plan is not None:
                await EntitlementService.grant_from_plan(customer, plan, db=db)
                if plan.billing_mode == "credits":
                    credits_raw = metadata.get("credits") or (plan.entitlements or {}).get(
                        "credits", 0
                    )
                    credits_amt = int(credits_raw or 0)
                    if credits_amt > 0:
                        ref_key = (
                            f"stripe_session:{session_id}" if session_id else f"stripe:{event_id}"
                        )
                        await EntitlementService.adjust_credits(
                            customer,
                            credits_amt,
                            f"Purchase: {plan.name}",
                            reference_id=ref_key,
                            db=db,
                        )
            return

        if event_type == "payment_intent.succeeded":
            payment_intent = str(obj.get("id") or "")
            if payment_intent:
                order = await Order.objects.filter(stripe_payment_intent_id=payment_intent).first(
                    db=db
                )
                if order is not None and order.status != "paid":
                    order.status = "paid"
                    await order.save(db=db)
            return

        if event_type in ("payment_intent.payment_failed", "payment_intent.canceled"):
            payment_intent = str(obj.get("id") or "")
            if payment_intent:
                order = await Order.objects.filter(stripe_payment_intent_id=payment_intent).first(
                    db=db
                )
                if order is not None and order.status != "refunded":
                    order.status = "failed"
                    await order.save(db=db)
            return

        if event_type == "charge.refunded":
            payment_intent = str(obj.get("payment_intent") or "")
            if payment_intent:
                order = await Order.objects.filter(stripe_payment_intent_id=payment_intent).first(
                    db=db
                )
                if order is not None:
                    order.status = "refunded"
                    await order.save(db=db)

    async def post(self, request: Request, **kwargs: Any) -> Response:
        """Verify Stripe-Signature, dedupe, filter allowlist, and funnel to ``sync_stripe_data_to_db``."""
        raw_body = await request.body()
        sig_header = request.headers.get("stripe-signature", "")
        secret = self._get_webhook_secret(request)
        try:
            event = verify_stripe_signature(raw_body, sig_header, secret)
        except StripeSignatureError as exc:
            raise UnauthorizedError(str(exc), code="invalid_stripe_signature") from exc

        db = _require_db(request)
        event_id = str(event.get("id") or "")
        event_type = str(event.get("type") or "")
        if not event_id or not event_type:
            raise BadRequestError("Malformed Stripe event payload")

        existing = await InboundWebhookEvent.objects.filter(
            provider="stripe",
            event_id=event_id,
        ).first(db=db)
        if existing is not None:
            return JSONResponse(
                {
                    "received": True,
                    "duplicate": True,
                    "event_id": event_id,
                    "event_type": event_type,
                }
            )

        if event_type not in ALLOWED_STRIPE_EVENTS:
            await InboundWebhookEvent.objects.create(
                db=db,
                provider="stripe",
                event_id=event_id,
                event_type=event_type,
                payload=event,
                signature_valid=True,
                status="ignored",
            )
            return JSONResponse(
                {
                    "received": True,
                    "duplicate": False,
                    "ignored": True,
                    "event_id": event_id,
                    "event_type": event_type,
                }
            )

        record = await InboundWebhookEvent.objects.create(
            db=db,
            provider="stripe",
            event_id=event_id,
            event_type=event_type,
            payload=event,
            signature_valid=True,
            status="received",
        )

        obj = dict((event.get("data") or {}).get("object") or {})
        stripe_cust_id = str(obj.get("customer") or "")
        stripe_client = _resolve_stripe_client(self, request)
        synced_snapshot: dict[str, Any] | None = None

        try:
            await self._record_one_time_ledger(event_id, event_type, obj, db)
            if stripe_cust_id and stripe_client.api_key:
                synced_snapshot = await sync_stripe_data_to_db(
                    stripe_cust_id,
                    db=db,
                    redis=_resolve_redis(request),
                    stripe_client=stripe_client,
                )

            record.status = "processed"
            record.processed_at = utc_now()
            await record.save(db=db)
        except Exception:
            record.status = "failed"
            await record.save(db=db)
            raise

        return JSONResponse(
            {
                "received": True,
                "duplicate": False,
                "event_id": event_id,
                "event_type": event_type,
                "status": record.status,
                "synced": synced_snapshot is not None,
            }
        )


__all__ = [
    "BillingCheckoutView",
    "BillingPlansView",
    "BillingPortalView",
    "BillingStatusView",
    "BillingSuccessSyncView",
    "CheckoutRequestSchema",
    "PortalRequestSchema",
    "StripeWebhookView",
]
