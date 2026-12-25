from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.auth.org_resolution import resolve_or_create_user
from app.db import models  # noqa: F401
from app.db.base import Base


@pytest.fixture
def session():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
    s = SessionLocal()
    try:
        yield s
    finally:
        s.close()


def test_company_domain_users_share_one_organization(session):
    alice = resolve_or_create_user(session, "alice@acme.com", "Alice", "google-sub-1")
    session.flush()
    bob = resolve_or_create_user(session, "bob@acme.com", "Bob", "google-sub-2")
    session.flush()

    assert alice.org_id == bob.org_id
    assert alice.role == "admin"
    assert bob.role == "member"


def test_personal_gmail_users_get_separate_private_orgs(session):
    user1 = resolve_or_create_user(session, "random.person1@gmail.com", "Person One", "google-sub-a")
    session.flush()
    user2 = resolve_or_create_user(session, "random.person2@gmail.com", "Person Two", "google-sub-b")
    session.flush()

    assert user1.org_id != user2.org_id
    # Each is the sole (and therefore admin) member of their own private org.
    assert user1.role == "admin"
    assert user2.role == "admin"


def test_logging_in_again_returns_the_same_user_not_a_duplicate(session):
    first = resolve_or_create_user(session, "alice@acme.com", "Alice", "google-sub-1")
    session.flush()
    second = resolve_or_create_user(session, "alice@acme.com", "Alice", "google-sub-1")

    assert first.id == second.id


@pytest.mark.parametrize("domain", ["gmail.com", "outlook.com", "yahoo.com", "icloud.com"])
def test_known_public_providers_are_treated_as_personal(session, domain):
    user = resolve_or_create_user(session, f"someone@{domain}", "Someone", f"sub-{domain}")
    session.flush()

    assert user.organization.domain is None  # personal org, not grouped by public provider domain
