"""Stripe billing routes: start/manage a subscription, and the webhook that
keeps our local Subscription row in sync with Stripe's state.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.auth.oauth import get_current_org_id, get_current_user
from app.billing import stripe_client
from app.billing.stripe_client import BillingNotConfiguredError
from app.config import settings
from app.db.database import get_session
from app.db import repository as db_repo
from app.db.models import User

router = APIRouter(prefix="/api/billing")


def _require_billing_enabled() -> None:
    if not settings.billing_enabled:
        raise HTTPException(503, "Billing is not configured on this server.")


@router.get("/status")
def billing_status(
    org_id: Optional[int] = Depends(get_current_org_id),
    session: Session = Depends(get_session),
):
    """Current org's plan/status — safe to call via session login OR an API key
    (e.g. a future Jira Forge panel showing plan state inside Jira)."""
    if org_id is None:
        raise HTTPException(401, "Login required.")
    if not settings.billing_enabled:
        return JSONResponse({"billing_enabled": False, "plan": "free", "status": "inactive", "is_active": True})
    sub = db_repo.get_or_create_subscription(session, org_id)
    return JSONResponse(
        {
            "billing_enabled": True,
            "plan": sub.plan,
            "status": sub.status,
            "is_active": sub.is_active,
            "current_period_end": sub.current_period_end.isoformat() if sub.current_period_end else None,
            "cancel_at_period_end": sub.cancel_at_period_end,
        }
    )


@router.post("/checkout")
def start_checkout(
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
):
    """Creates a Stripe Checkout session and returns the URL to redirect the
    browser to. Requires an actual logged-in browser session (not an API key) —
    Checkout is an interactive, browser-redirect flow."""
    _require_billing_enabled()
    sub = db_repo.get_or_create_subscription(session, current_user.org_id)
    customer_id = stripe_client.get_or_create_stripe_customer(
        sub.stripe_customer_id, current_user.organization.name, current_user.email
    )
    if sub.stripe_customer_id != customer_id:
        db_repo.upsert_subscription_from_stripe(session, current_user.org_id, stripe_customer_id=customer_id)
    url = stripe_client.create_checkout_session(customer_id, current_user.org_id)
    return JSONResponse({"url": url})


@router.post("/portal")
def open_billing_portal(
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
):
    """Creates a Stripe Billing Portal session (manage payment method, cancel,
    view invoices — Stripe-hosted, no custom UI needed)."""
    _require_billing_enabled()
    sub = db_repo.get_or_create_subscription(session, current_user.org_id)
    if not sub.stripe_customer_id:
        raise HTTPException(400, "No billing account yet — start a subscription first.")
    url = stripe_client.create_billing_portal_session(sub.stripe_customer_id)
    return JSONResponse({"url": url})


@router.post("/webhook")
async def stripe_webhook(request: Request, session: Session = Depends(get_session)):
    """Stripe calls this directly (no browser/session involved) — authenticity is
    verified via the signed payload, not login state."""
    _require_billing_enabled()
    payload = await request.body()
    signature = request.headers.get("stripe-signature", "")
    try:
        event = stripe_client.construct_webhook_event(payload, signature)
    except (ValueError, Exception) as exc:  # noqa: BLE001 - surface any verification failure as 400
        raise HTTPException(400, f"Invalid webhook payload: {exc}")

    data = event["data"]["object"]
    event_type = event["type"]

    if event_type in ("customer.subscription.created", "customer.subscription.updated"):
        org_id = _org_id_from_subscription_metadata(data)
        if org_id is not None:
            fields = stripe_client.extract_subscription_fields(data)
            db_repo.upsert_subscription_from_stripe(session, org_id, stripe_customer_id=data.get("customer"), **fields)
    elif event_type == "customer.subscription.deleted":
        org_id = _org_id_from_subscription_metadata(data)
        if org_id is not None:
            db_repo.upsert_subscription_from_stripe(session, org_id, status="canceled")
    elif event_type == "checkout.session.completed":
        org_id_raw = data.get("client_reference_id")
        if org_id_raw:
            db_repo.upsert_subscription_from_stripe(
                session, int(org_id_raw), stripe_customer_id=data.get("customer")
            )

    return JSONResponse({"received": True})


def _org_id_from_subscription_metadata(subscription: dict) -> Optional[int]:
    org_id_raw = (subscription.get("metadata") or {}).get("org_id")
    return int(org_id_raw) if org_id_raw else None
