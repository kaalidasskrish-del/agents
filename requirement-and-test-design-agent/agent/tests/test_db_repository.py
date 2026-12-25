from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db import repository as repo
from app.db.base import Base
from app.db import models  # noqa: F401  (registers tables on Base.metadata)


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


def test_get_or_create_organization_creates_default_settings(session):
    org = repo.get_or_create_organization_by_domain(session, "acme.com", name="Acme")
    session.flush()

    assert org.domain == "acme.com"
    settings = repo.get_org_settings(session, org.id)
    assert settings.org_id == org.id
    assert settings.openai_api_key == ""


def test_get_or_create_organization_is_idempotent_by_domain(session):
    org1 = repo.get_or_create_organization_by_domain(session, "acme.com")
    org2 = repo.get_or_create_organization_by_domain(session, "acme.com")
    assert org1.id == org2.id


def test_first_user_becomes_admin_rest_become_members(session):
    org = repo.get_or_create_organization_by_domain(session, "acme.com")
    session.flush()

    alice = repo.create_user(session, org, "alice@acme.com", "Alice")
    bob = repo.create_user(session, org, "bob@acme.com", "Bob")

    assert alice.role == "admin"
    assert bob.role == "member"


def test_update_org_settings_ignores_blank_fields(session):
    org = repo.get_or_create_organization_by_domain(session, "acme.com")
    session.flush()

    repo.update_org_settings(session, org.id, openai_api_key="sk-123", openai_model="gpt-4o")
    repo.update_org_settings(session, org.id, openai_api_key="", openai_model=None)

    settings = repo.get_org_settings(session, org.id)
    assert settings.openai_api_key == "sk-123"
    assert settings.openai_model == "gpt-4o"


def test_api_key_create_and_verify_roundtrip(session):
    org = repo.get_or_create_organization_by_domain(session, "acme.com")
    session.flush()

    raw_key, record = repo.create_api_key(session, org.id, None, "CI key")
    session.flush()

    verified = repo.verify_api_key(session, raw_key)
    assert verified is not None
    assert verified.id == record.id
    assert repo.verify_api_key(session, "wrong-key") is None


def test_revoked_api_key_fails_verification(session):
    org = repo.get_or_create_organization_by_domain(session, "acme.com")
    session.flush()
    raw_key, record = repo.create_api_key(session, org.id, None, "CI key")
    record.revoked_at = datetime.now(timezone.utc)
    session.flush()

    assert repo.verify_api_key(session, raw_key) is None


def test_record_run_computes_tokens_from_usage_window(session):
    org = repo.get_or_create_organization_by_domain(session, "acme.com")
    session.flush()

    started_at = datetime.now(timezone.utc)
    repo.record_llm_call(session, org.id, "gpt-4o", 100, 50, 150)
    repo.record_llm_call(session, org.id, "gpt-4o", 200, 80, 280)
    session.flush()

    run = repo.record_run(
        session, org.id, None, started_at=started_at, title="Login Spec", source_type="Text", model="gpt-4o",
        test_scenarios=3, test_cases=10, duplicates_skipped=0,
    )

    assert run.tokens == 430
    assert run.llm_calls == 2


def test_dashboard_summary_is_isolated_per_organization(session):
    org_a = repo.get_or_create_organization_by_domain(session, "acme.com")
    org_b = repo.get_or_create_organization_by_domain(session, "globex.com")
    session.flush()

    repo.record_run(
        session, org_a.id, None, started_at=datetime.now(timezone.utc), title="Acme Run", source_type="Text",
        model="gpt-4o", test_scenarios=1, test_cases=5, duplicates_skipped=0,
    )
    repo.record_run(
        session, org_b.id, None, started_at=datetime.now(timezone.utc), title="Globex Run", source_type="Text",
        model="gpt-4o", test_scenarios=1, test_cases=99, duplicates_skipped=0,
    )

    summary_a = repo.get_dashboard_summary(session, org_a.id)
    summary_b = repo.get_dashboard_summary(session, org_b.id)

    assert summary_a["totals"]["runs"] == 1
    assert summary_a["totals"]["test_cases"] == 5
    assert summary_b["totals"]["test_cases"] == 99
    assert summary_a["recent_runs"][0]["title"] == "Acme Run"
    assert summary_b["recent_runs"][0]["title"] == "Globex Run"


def test_dashboard_summary_range_filter(session):
    org = repo.get_or_create_organization_by_domain(session, "acme.com")
    session.flush()

    old_time = datetime.now(timezone.utc) - timedelta(days=400)
    repo.record_run(
        session, org.id, None, started_at=old_time, title="Old Run", source_type="Text", model="gpt-4o",
        test_scenarios=1, test_cases=2, duplicates_skipped=0,
    )
    # Manually backdate started_at post-insert since record_run always timestamps "now" for usage lookup;
    # started_at itself is whatever we pass in.
    recent = repo.record_run(
        session, org.id, None, started_at=datetime.now(timezone.utc), title="Recent Run", source_type="Text",
        model="gpt-4o", test_scenarios=1, test_cases=3, duplicates_skipped=0,
    )

    summary_all = repo.get_dashboard_summary(session, org.id, range_key="all")
    summary_year = repo.get_dashboard_summary(session, org.id, range_key="year")

    assert summary_all["totals"]["runs"] == 2
    assert summary_year["totals"]["runs"] == 1
    assert summary_year["recent_runs"][0]["title"] == "Recent Run"


def test_generation_job_lifecycle(session):
    org = repo.get_or_create_organization_by_domain(session, "acme.com", name="Acme")
    session.flush()

    repo.create_generation_job(session, "job-1", org.id, None)
    repo.append_generation_job_message(session, "job-1", "Stage 1...")
    repo.append_generation_job_message(session, "job-1", "Stage 2...")

    job = repo.get_generation_job(session, "job-1")
    assert job.status == "running"
    assert repo.generation_job_messages(job) == ["Stage 1...", "Stage 2..."]

    repo.finish_generation_job(session, "job-1", status="done")
    job = repo.get_generation_job(session, "job-1")
    assert job.status == "done"
    assert job.error is None


def test_generation_job_records_error(session):
    org = repo.get_or_create_organization_by_domain(session, "acme.com", name="Acme")
    session.flush()

    repo.create_generation_job(session, "job-err", org.id, None)
    repo.finish_generation_job(session, "job-err", status="error", error="LLM not configured")

    job = repo.get_generation_job(session, "job-err")
    assert job.status == "error"
    assert job.error == "LLM not configured"


def test_generation_job_operations_are_noops_for_unknown_id(session):
    """append/finish on a job_id that doesn't exist must not raise — defensive
    against a stray write racing a (hypothetical) job-row cleanup elsewhere."""
    repo.append_generation_job_message(session, "ghost-job", "should be ignored")
    repo.finish_generation_job(session, "ghost-job", status="done")
    assert repo.get_generation_job(session, "ghost-job") is None
