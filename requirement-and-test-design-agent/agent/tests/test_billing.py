from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import api as api_module
from app.auth.oauth import get_current_org_id, get_current_user, get_current_user_optional
from app.billing import stripe_client
from app.db import models  # noqa: F401
from app.db import repository as db_repo
from app.db.base import Base
from app.db.database import get_session


@pytest.fixture
def test_db_session():
    # StaticPool forces every connection (even from a different thread, which the
    # TestClient's sync route dispatch can use) to share the exact same in-memory
    # SQLite database instead of each getting its own empty one.
    engine = create_engine(
        "sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
    session = SessionLocal()

    def _override_get_session():
        yield session

    api_module.app.dependency_overrides[get_session] = _override_get_session
    yield session
    session.close()
    api_module.app.dependency_overrides.pop(get_session, None)


@pytest.fixture
def logged_in_user(test_db_session):
    org = db_repo.get_or_create_organization_by_domain(test_db_session, "acme.com")
    test_db_session.flush()
    user = db_repo.create_user(test_db_session, org, "alice@acme.com", "Alice")
    test_db_session.flush()

    api_module.app.dependency_overrides[get_current_user] = lambda: user
    api_module.app.dependency_overrides[get_current_user_optional] = lambda: user
    api_module.app.dependency_overrides[get_current_org_id] = lambda: user.org_id
    yield user
    for dep in (get_current_user, get_current_user_optional, get_current_org_id):
        api_module.app.dependency_overrides.pop(dep, None)


@pytest.fixture
def billing_configured(monkeypatch):
    monkeypatch.setattr(api_module.app_settings, "stripe_secret_key", "sk_test_fake")
    monkeypatch.setattr(api_module.app_settings, "stripe_price_id", "price_fake123")


def test_billing_status_without_login_returns_401(test_db_session):
    client = TestClient(api_module.app)
    resp = client.get("/api/billing/status")
    assert resp.status_code == 401


def test_billing_status_defaults_to_unmetered_when_not_configured(logged_in_user):
    client = TestClient(api_module.app)
    resp = client.get("/api/billing/status")
    assert resp.status_code == 200
    data = resp.json()
    assert data["billing_enabled"] is False
    assert data["is_active"] is True  # nothing blocked when billing isn't configured


def test_billing_status_via_api_key_instead_of_session(test_db_session):
    """Proves the Forge-ready path: an org's API key authenticates this endpoint
    with no browser session/cookie involved at all."""
    org = db_repo.get_or_create_organization_by_domain(test_db_session, "acme.com")
    test_db_session.flush()
    raw_key, _ = db_repo.create_api_key(test_db_session, org.id, None, "forge-integration")
    test_db_session.commit()

    client = TestClient(api_module.app)
    resp = client.get("/api/billing/status", headers={"Authorization": f"Bearer {raw_key}"})
    assert resp.status_code == 200
    assert resp.json()["billing_enabled"] is False


def test_billing_status_rejects_invalid_api_key(test_db_session):
    client = TestClient(api_module.app)
    resp = client.get("/api/billing/status", headers={"Authorization": "Bearer sk_not_a_real_key"})
    assert resp.status_code == 401


def test_checkout_requires_billing_configured(logged_in_user):
    client = TestClient(api_module.app)
    resp = client.post("/api/billing/checkout")
    assert resp.status_code == 503


def test_checkout_creates_stripe_customer_and_session(logged_in_user, billing_configured):
    with patch.object(stripe_client, "get_or_create_stripe_customer", return_value="cus_123") as mock_customer, \
         patch.object(stripe_client, "create_checkout_session", return_value="https://checkout.stripe.com/fake") as mock_checkout:
        client = TestClient(api_module.app)
        resp = client.post("/api/billing/checkout")

    assert resp.status_code == 200
    assert resp.json()["url"] == "https://checkout.stripe.com/fake"
    mock_customer.assert_called_once()
    mock_checkout.assert_called_once_with("cus_123", logged_in_user.org_id)


def test_billing_portal_requires_existing_customer(logged_in_user, billing_configured):
    client = TestClient(api_module.app)
    resp = client.post("/api/billing/portal")
    assert resp.status_code == 400


def test_webhook_subscription_updated_activates_org(test_db_session, billing_configured):
    org = db_repo.get_or_create_organization_by_domain(test_db_session, "acme.com")
    test_db_session.flush()
    test_db_session.commit()

    fake_event = {
        "type": "customer.subscription.updated",
        "data": {
            "object": {
                "id": "sub_123",
                "customer": "cus_123",
                "status": "active",
                "cancel_at_period_end": False,
                "current_period_end": int(datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp()),
                "metadata": {"org_id": str(org.id)},
                "items": {"data": [{"price": {"id": "price_fake123"}}]},
            }
        },
    }
    with patch.object(stripe_client, "construct_webhook_event", return_value=fake_event):
        client = TestClient(api_module.app)
        resp = client.post("/api/billing/webhook", content=b"{}", headers={"stripe-signature": "fake"})

    assert resp.status_code == 200
    sub = db_repo.get_or_create_subscription(test_db_session, org.id)
    assert sub.status == "active"
    assert sub.plan == "pro"
    assert sub.stripe_subscription_id == "sub_123"


def test_webhook_subscription_deleted_marks_canceled(test_db_session, billing_configured):
    org = db_repo.get_or_create_organization_by_domain(test_db_session, "acme.com")
    test_db_session.flush()
    db_repo.upsert_subscription_from_stripe(test_db_session, org.id, status="active", plan="pro")
    test_db_session.commit()

    fake_event = {
        "type": "customer.subscription.deleted",
        "data": {"object": {"id": "sub_123", "metadata": {"org_id": str(org.id)}}},
    }
    with patch.object(stripe_client, "construct_webhook_event", return_value=fake_event):
        client = TestClient(api_module.app)
        resp = client.post("/api/billing/webhook", content=b"{}", headers={"stripe-signature": "fake"})

    assert resp.status_code == 200
    sub = db_repo.get_or_create_subscription(test_db_session, org.id)
    assert sub.status == "canceled"


def test_extract_subscription_fields_maps_known_price_to_pro_plan(billing_configured):
    subscription = {
        "id": "sub_1",
        "status": "trialing",
        "cancel_at_period_end": True,
        "current_period_end": int(datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp()),
        "items": {"data": [{"price": {"id": "price_fake123"}}]},
    }
    fields = stripe_client.extract_subscription_fields(subscription)
    assert fields["plan"] == "pro"
    assert fields["status"] == "trialing"
    assert fields["cancel_at_period_end"] is True
