"""Stripe wrapper: all direct Stripe SDK calls live here so the rest of the app
only deals with plain Python values, never Stripe's own objects.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

import stripe

from app.config import settings


class BillingNotConfiguredError(RuntimeError):
    pass


def _client() -> None:
    if not settings.billing_enabled:
        raise BillingNotConfiguredError(
            "Stripe billing is not configured. Set STRIPE_SECRET_KEY and STRIPE_PRICE_ID."
        )
    stripe.api_key = settings.stripe_secret_key


def get_or_create_stripe_customer(existing_customer_id: Optional[str], org_name: str, user_email: str) -> str:
    """Returns a Stripe customer ID, creating one the first time an org checks out."""
    _client()
    if existing_customer_id:
        return existing_customer_id
    customer = stripe.Customer.create(name=org_name, email=user_email)
    return customer.id


def create_checkout_session(customer_id: str, org_id: int) -> str:
    """Returns the Stripe-hosted Checkout URL to redirect the browser to."""
    _client()
    session = stripe.checkout.Session.create(
        customer=customer_id,
        mode="subscription",
        line_items=[{"price": settings.stripe_price_id, "quantity": 1}],
        success_url=f"{settings.app_base_url}/?billing=success",
        cancel_url=f"{settings.app_base_url}/?billing=cancelled",
        client_reference_id=str(org_id),
        subscription_data={"metadata": {"org_id": str(org_id)}},
    )
    return session.url


def create_billing_portal_session(customer_id: str) -> str:
    """Returns the Stripe-hosted Customer Portal URL (manage payment method,
    cancel, view invoices — self-service, no custom UI needed)."""
    _client()
    portal = stripe.billing_portal.Session.create(
        customer=customer_id,
        return_url=f"{settings.app_base_url}/",
    )
    return portal.url


def construct_webhook_event(payload: bytes, signature_header: str) -> stripe.Event:
    """Verifies the webhook signature so forged requests can't fake billing state."""
    _client()
    return stripe.Webhook.construct_event(payload, signature_header, settings.stripe_webhook_secret)


def _unix_to_datetime(value: Optional[int]) -> Optional[datetime]:
    return datetime.fromtimestamp(value, tz=timezone.utc) if value else None


def extract_subscription_fields(subscription: dict) -> dict:
    """Normalizes the handful of fields we care about out of a Stripe Subscription
    object (whether it arrived via a webhook event or a direct API response)."""
    item = (subscription.get("items", {}).get("data") or [{}])[0]
    price_id = item.get("price", {}).get("id") if item else None
    return {
        "stripe_subscription_id": subscription.get("id"),
        "status": subscription.get("status"),
        "plan": "pro" if price_id == settings.stripe_price_id else (price_id or "unknown"),
        "current_period_end": _unix_to_datetime(subscription.get("current_period_end")),
        "cancel_at_period_end": bool(subscription.get("cancel_at_period_end")),
    }
