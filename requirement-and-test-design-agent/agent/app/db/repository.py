"""Org-scoped data access layer — every function here takes an explicit org_id
(or resolves one) so tenants' data is always isolated. Mirrors the shape of the
old usage_tracker.py functions where practical, to keep the migration simple.
"""
from __future__ import annotations

import hashlib
import json
import secrets
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import ApiKey, GenerationJob, LlmCallUsage, Organization, OrgSettings, Run, Subscription, User


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


# --- Organizations & Users -------------------------------------------------

def get_or_create_organization_by_domain(session: Session, domain: str, name: Optional[str] = None) -> Organization:
    org = session.scalar(select(Organization).where(Organization.domain == domain))
    if org:
        return org
    org = Organization(name=name or domain, domain=domain)
    session.add(org)
    session.flush()
    session.add(OrgSettings(org_id=org.id))
    return org


def get_user_by_email(session: Session, email: str) -> Optional[User]:
    return session.scalar(select(User).where(User.email == email.lower()))


def get_user_by_google_sub(session: Session, google_sub: str) -> Optional[User]:
    return session.scalar(select(User).where(User.google_sub == google_sub))


def create_user(session: Session, org: Organization, email: str, name: str, google_sub: Optional[str] = None) -> User:
    # The first user to join a brand-new org becomes its admin.
    is_first_user = session.scalar(select(User).where(User.org_id == org.id)) is None
    user = User(
        org_id=org.id,
        email=email.lower(),
        name=name,
        role="admin" if is_first_user else "member",
        google_sub=google_sub,
        last_login_at=_utcnow(),
    )
    session.add(user)
    session.flush()
    return user


def touch_login(session: Session, user: User) -> None:
    user.last_login_at = _utcnow()


# --- Org settings ------------------------------------------------------------

def get_org_settings(session: Session, org_id: int) -> OrgSettings:
    settings = session.get(OrgSettings, org_id)
    if settings is None:
        settings = OrgSettings(org_id=org_id)
        session.add(settings)
        session.flush()
    return settings


def update_org_settings(session: Session, org_id: int, **fields: str) -> OrgSettings:
    settings = get_org_settings(session, org_id)
    for key, value in fields.items():
        if value:  # blank means "leave unchanged", consistent with the old Settings UI behavior
            setattr(settings, key, value)
    return settings


# --- API keys ----------------------------------------------------------------

def _hash_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def create_api_key(session: Session, org_id: int, created_by_user_id: Optional[int], name: str) -> tuple[str, ApiKey]:
    """Returns (raw_key, ApiKey). The raw key is only ever available here — only
    its hash is persisted, matching how GitHub/Stripe API keys behave."""
    raw_key = f"sk_{secrets.token_urlsafe(32)}"
    record = ApiKey(
        org_id=org_id,
        created_by_user_id=created_by_user_id,
        name=name,
        key_hash=_hash_key(raw_key),
        prefix=raw_key[:12],
    )
    session.add(record)
    session.flush()
    return raw_key, record


def verify_api_key(session: Session, raw_key: str) -> Optional[ApiKey]:
    record = session.scalar(select(ApiKey).where(ApiKey.key_hash == _hash_key(raw_key)))
    if record is None or record.revoked_at is not None:
        return None
    record.last_used_at = _utcnow()
    return record


# --- Subscriptions (Stripe billing) ------------------------------------------

def get_or_create_subscription(session: Session, org_id: int) -> Subscription:
    sub = session.get(Subscription, org_id)
    if sub is None:
        sub = Subscription(org_id=org_id)
        session.add(sub)
        session.flush()
    return sub


def get_subscription_by_stripe_customer_id(session: Session, stripe_customer_id: str) -> Optional[Subscription]:
    return session.scalar(select(Subscription).where(Subscription.stripe_customer_id == stripe_customer_id))


def upsert_subscription_from_stripe(
    session: Session,
    org_id: int,
    *,
    stripe_customer_id: Optional[str] = None,
    stripe_subscription_id: Optional[str] = None,
    plan: Optional[str] = None,
    status: Optional[str] = None,
    current_period_end: Optional[datetime] = None,
    cancel_at_period_end: Optional[bool] = None,
) -> Subscription:
    """Applies whichever fields a Stripe webhook event provided; called from the
    webhook handler as the single place subscription state changes."""
    sub = get_or_create_subscription(session, org_id)
    if stripe_customer_id is not None:
        sub.stripe_customer_id = stripe_customer_id
    if stripe_subscription_id is not None:
        sub.stripe_subscription_id = stripe_subscription_id
    if plan is not None:
        sub.plan = plan
    if status is not None:
        sub.status = status
    if current_period_end is not None:
        sub.current_period_end = current_period_end
    if cancel_at_period_end is not None:
        sub.cancel_at_period_end = cancel_at_period_end
    return sub


# --- Usage / run tracking (org-scoped) ---------------------------------------

def record_llm_call(
    session: Session, org_id: int, model: str, prompt_tokens: int, completion_tokens: int, total_tokens: int,
    estimated: bool = False,
) -> None:
    session.add(
        LlmCallUsage(
            org_id=org_id, timestamp=_utcnow(), model=model, prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens, total_tokens=total_tokens, estimated=estimated,
        )
    )


def _usage_between(session: Session, org_id: int, start: datetime, end: datetime) -> dict:
    rows = session.scalars(
        select(LlmCallUsage).where(
            LlmCallUsage.org_id == org_id, LlmCallUsage.timestamp >= start, LlmCallUsage.timestamp <= end
        )
    ).all()
    return {
        "calls": len(rows),
        "prompt_tokens": sum(r.prompt_tokens for r in rows),
        "completion_tokens": sum(r.completion_tokens for r in rows),
        "total_tokens": sum(r.total_tokens for r in rows),
        "estimated": any(r.estimated for r in rows),
    }


def record_run(
    session: Session, org_id: int, user_id: Optional[int], *, started_at: datetime, title: str, source_type: str,
    model: str, test_scenarios: int, test_cases: int, duplicates_skipped: int, status: str = "done",
    error: Optional[str] = None,
) -> Run:
    finished_at = _utcnow()
    usage = _usage_between(session, org_id, started_at, finished_at)
    run = Run(
        org_id=org_id, user_id=user_id, started_at=started_at, finished_at=finished_at, title=title,
        source_type=source_type, model=model, test_scenarios=test_scenarios, test_cases=test_cases,
        duplicates_skipped=duplicates_skipped, status=status, error=error, tokens=usage["total_tokens"],
        prompt_tokens=usage["prompt_tokens"], completion_tokens=usage["completion_tokens"],
        tokens_estimated=usage["estimated"], llm_calls=usage["calls"],
    )
    session.add(run)
    session.flush()
    return run


# --- Generation jobs (durable background-job status, see app.db.models.GenerationJob) ---

def create_generation_job(session: Session, job_id: str, org_id: Optional[int], user_id: Optional[int]) -> GenerationJob:
    job = GenerationJob(id=job_id, org_id=org_id, user_id=user_id, status="running", messages_json="[]")
    session.add(job)
    session.flush()
    return job


def append_generation_job_message(session: Session, job_id: str, message: str) -> None:
    job = session.get(GenerationJob, job_id)
    if job is None:
        return
    messages = json.loads(job.messages_json)
    messages.append(message)
    job.messages_json = json.dumps(messages)


def finish_generation_job(session: Session, job_id: str, *, status: str, error: Optional[str] = None) -> None:
    job = session.get(GenerationJob, job_id)
    if job is None:
        return
    job.status = status
    job.error = error


def get_generation_job(session: Session, job_id: str) -> Optional[GenerationJob]:
    return session.get(GenerationJob, job_id)


def generation_job_messages(job: GenerationJob) -> List[str]:
    return json.loads(job.messages_json)


_RANGE_WINDOWS = {"day": timedelta(days=1), "month": timedelta(days=30), "6months": timedelta(days=182), "year": timedelta(days=365)}


def get_dashboard_summary(session: Session, org_id: int, range_key: str = "all", recent_limit: int = 50) -> dict:
    query = select(Run).where(Run.org_id == org_id)
    window = _RANGE_WINDOWS.get(range_key)
    if window is not None:
        query = query.where(Run.started_at >= _utcnow() - window)
    runs = list(session.scalars(query.order_by(Run.started_at.desc())))
    completed = [r for r in runs if r.status == "done"]
    run_count = len(runs) or 1

    totals = {
        "runs": len(runs),
        "test_scenarios": sum(r.test_scenarios for r in completed),
        "test_cases": sum(r.test_cases for r in completed),
        "duplicates_skipped": sum(r.duplicates_skipped for r in completed),
        "tokens": sum(r.tokens for r in runs),
        "prompt_tokens": sum(r.prompt_tokens for r in runs),
        "completion_tokens": sum(r.completion_tokens for r in runs),
    }
    averages = {
        "avg_test_cases_per_run": round(totals["test_cases"] / run_count, 1),
        "avg_tokens_per_run": round(totals["tokens"] / run_count, 1),
    }

    by_model: Dict[str, dict] = {}
    for r in runs:
        bucket = by_model.setdefault(r.model or "unknown", {"runs": 0, "tokens": 0, "test_cases": 0})
        bucket["runs"] += 1
        bucket["tokens"] += r.tokens
        bucket["test_cases"] += r.test_cases

    recent = [
        {
            "started_at": r.started_at.isoformat(), "title": r.title, "source_type": r.source_type, "model": r.model,
            "test_scenarios": r.test_scenarios, "test_cases": r.test_cases, "tokens": r.tokens,
            "tokens_estimated": r.tokens_estimated, "status": r.status, "error": r.error,
        }
        for r in runs[:recent_limit]
    ]
    return {"range": range_key, "totals": totals, "averages": averages, "by_model": by_model, "recent_runs": recent}
