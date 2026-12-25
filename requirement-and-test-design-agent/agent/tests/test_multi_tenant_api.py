from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import api as api_module
from app.auth.oauth import get_current_user_optional
from app.db import models  # noqa: F401
from app.db import repository as db_repo
from app.db.base import Base
from app.db.database import get_session


@pytest.fixture
def oauth_configured(monkeypatch):
    """Simulates an admin having configured Google OAuth, flipping the app into
    multi-tenant/login-required mode for these tests."""
    monkeypatch.setattr(api_module.app_settings, "google_client_id", "test-client-id")
    monkeypatch.setattr(api_module.app_settings, "google_client_secret", "test-secret")
    monkeypatch.setattr(api_module.app_settings, "session_secret_key", "test-session-key")


@pytest.fixture
def test_db_session():
    """An isolated in-memory DB, wired in as the app's get_session dependency so
    these tests never touch the real output/app.db file."""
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

    api_module.app.dependency_overrides[get_current_user_optional] = lambda: user
    yield user
    api_module.app.dependency_overrides.pop(get_current_user_optional, None)


def test_settings_requires_login_when_oauth_configured(oauth_configured, test_db_session):
    client = TestClient(api_module.app)
    resp = client.get("/api/settings")
    assert resp.status_code == 401


def test_dashboard_requires_login_when_oauth_configured(oauth_configured, test_db_session):
    client = TestClient(api_module.app)
    resp = client.get("/api/dashboard")
    assert resp.status_code == 401


def test_generate_start_requires_login_when_oauth_configured(oauth_configured, test_db_session):
    client = TestClient(api_module.app)
    resp = client.post("/api/generate/start", data={"text": "Users should log in."})
    assert resp.status_code == 401


def test_logged_in_user_gets_org_scoped_settings(oauth_configured, logged_in_user):
    client = TestClient(api_module.app)

    post_resp = client.post("/api/settings", data={"openai_model": "gemini-2.5-flash"})
    assert post_resp.status_code == 200
    assert post_resp.json()["openai_model"] == "gemini-2.5-flash"

    get_resp = client.get("/api/settings")
    assert get_resp.status_code == 200
    assert get_resp.json()["openai_model"] == "gemini-2.5-flash"


def test_logged_in_user_gets_org_scoped_dashboard(oauth_configured, logged_in_user, test_db_session):
    db_repo.record_run(
        test_db_session, logged_in_user.org_id, logged_in_user.id,
        started_at=db_repo._utcnow(), title="Acme Run", source_type="Text", model="gpt-4o",
        test_scenarios=2, test_cases=5, duplicates_skipped=0,
    )
    test_db_session.flush()

    client = TestClient(api_module.app)
    resp = client.get("/api/dashboard")

    assert resp.status_code == 200
    data = resp.json()
    assert data["totals"]["runs"] == 1
    assert data["recent_runs"][0]["title"] == "Acme Run"


def test_second_org_cannot_see_first_orgs_job(oauth_configured, test_db_session):
    org_a = db_repo.get_or_create_organization_by_domain(test_db_session, "acme.com")
    org_b = db_repo.get_or_create_organization_by_domain(test_db_session, "globex.com")
    test_db_session.flush()
    user_a = db_repo.create_user(test_db_session, org_a, "alice@acme.com", "Alice")
    user_b = db_repo.create_user(test_db_session, org_b, "bob@globex.com", "Bob")
    test_db_session.flush()

    # Manually register a job "owned" by org A, as start_generate would.
    job = api_module.Job(id="job-a", org_id=org_a.id, user_id=user_a.id, status="done")
    api_module.JOBS[job.id] = job

    api_module.app.dependency_overrides[get_current_user_optional] = lambda: user_b
    client = TestClient(api_module.app)
    resp = client.get(f"/api/jobs/{job.id}/result")
    api_module.app.dependency_overrides.pop(get_current_user_optional, None)

    assert resp.status_code == 404


def test_api_key_lifecycle_create_list_revoke(oauth_configured, logged_in_user):
    client = TestClient(api_module.app)

    create_resp = client.post("/api/settings/api-keys", data={"name": "forge-integration"})
    assert create_resp.status_code == 200
    created = create_resp.json()
    assert created["api_key"].startswith("sk_")
    assert created["prefix"] == created["api_key"][:12]

    list_resp = client.get("/api/settings/api-keys")
    assert list_resp.status_code == 200
    keys = list_resp.json()
    assert len(keys) == 1
    assert keys[0]["name"] == "forge-integration"
    assert keys[0]["revoked"] is False
    assert "api_key" not in keys[0]  # raw key is never returned again

    revoke_resp = client.delete(f"/api/settings/api-keys/{created['id']}")
    assert revoke_resp.status_code == 200

    list_after_revoke = client.get("/api/settings/api-keys").json()
    assert list_after_revoke[0]["revoked"] is True


def test_api_key_management_requires_login(oauth_configured, test_db_session):
    client = TestClient(api_module.app)
    assert client.get("/api/settings/api-keys").status_code == 401
    assert client.post("/api/settings/api-keys", data={"name": "x"}).status_code == 401


def test_second_org_cannot_see_or_revoke_first_orgs_api_key(oauth_configured, test_db_session):
    org_a = db_repo.get_or_create_organization_by_domain(test_db_session, "acme.com")
    org_b = db_repo.get_or_create_organization_by_domain(test_db_session, "globex.com")
    test_db_session.flush()
    user_a = db_repo.create_user(test_db_session, org_a, "alice@acme.com", "Alice")
    user_b = db_repo.create_user(test_db_session, org_b, "bob@globex.com", "Bob")
    test_db_session.flush()
    _, key_a = db_repo.create_api_key(test_db_session, org_a.id, user_a.id, "org-a-key")
    test_db_session.flush()

    api_module.app.dependency_overrides[get_current_user_optional] = lambda: user_b
    client = TestClient(api_module.app)
    list_resp = client.get("/api/settings/api-keys")
    revoke_resp = client.delete(f"/api/settings/api-keys/{key_a.id}")
    api_module.app.dependency_overrides.pop(get_current_user_optional, None)

    assert list_resp.json() == []  # org B sees none of org A's keys
    assert revoke_resp.status_code == 404
