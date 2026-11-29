---
name: crapload-stripe-billing
description: Use this skill when implementing Stripe Checkout, subscriptions, one-time payments, prepaid credits, metered usage, webhooks, or Entitlement guards in Crapload.
---

# Stay Sane Implementing Stripe (`crapload.billing`)

Follow the Benploni / Theo `stripe-recommendations` anti-split-brain architecture implemented in `crapload.billing`:

1. **Eager Customer Creation Before Checkout**:
   - Always call `get_or_create_stripe_customer(owner_id, email, *, workspace_id=None, db=..., stripe_client=...)` (handled automatically by `BillingCheckoutView`) BEFORE creating a Checkout Session. Pass `customer=stripe_customer_id`; never allow anonymous guest customers.
2. **Single Source of Truth (`sync_stripe_data_to_db`)**:
   - Never spread partial webhook payload mutations across handlers. Route all subscription updates through `await sync_stripe_data_to_db(stripe_customer_id, db=..., redis=..., stripe_client=...)`.
   - It fetches live subscription + payment method state directly from Stripe, atomically upserts `Subscription` + `Entitlement`, and caches the snapshot in Valkey (`crapload:stripe:customer:<id>`).
3. **Race-Free Checkout Return (`BillingSuccessSyncView`)**:
   - Configure Checkout `success_url` to point at `/api/billing/success?return_to=/...`. It runs `sync_stripe_data_to_db` before redirecting, eliminating the webhook arrival race, and rejects non-relative `return_to` paths against open redirects.
4. **Verified Allowlisted Webhook Funnel (`StripeWebhookView`)**:
   - Verifies `Stripe-Signature` HMAC + timestamp replay tolerance, deduplicates via `InboundWebhookEvent`, checks `ALLOWED_STRIPE_EVENTS`, updates idempotent one-time/credit/refund ledgers (`Order`, `CreditTransaction`), and funnels every allowed event through `sync_stripe_data_to_db`.
5. **Enforce Access via CBV Permissions**:
   - Gate premium endpoints with `HasEntitlement("feature_key")` and usage caps with `WithinQuota("quota_key", counter_fn)`.
