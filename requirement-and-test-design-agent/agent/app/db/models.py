"""Multi-tenant schema: every table (except Organization itself) is scoped by
org_id, so one deployment can serve many customer organizations with fully
isolated data/config/usage — the foundation for the hosted SaaS offering.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import List, Optional

from sqlalchemy import CheckConstraint, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.db.crypto import EncryptedString


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Organization(Base):
    __tablename__ = "organizations"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    # The email domain (e.g. "acme.com") new users auto-join this org by, mirroring
    # how Slack/Notion-style "sign in with your org email" onboarding works.
    domain: Mapped[Optional[str]] = mapped_column(String(255), unique=True, index=True, nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=_utcnow)

    users: Mapped[List["User"]] = relationship(back_populates="organization", cascade="all, delete-orphan")
    settings: Mapped[Optional["OrgSettings"]] = relationship(
        back_populates="organization", uselist=False, cascade="all, delete-orphan"
    )
    api_keys: Mapped[List["ApiKey"]] = relationship(back_populates="organization", cascade="all, delete-orphan")
    subscription: Mapped[Optional["Subscription"]] = relationship(
        back_populates="organization", uselist=False, cascade="all, delete-orphan"
    )
    runs: Mapped[List["Run"]] = relationship(back_populates="organization", cascade="all, delete-orphan")


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("role in ('admin', 'member')", name="ck_user_role"),
        UniqueConstraint("email", name="uq_user_email"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    email: Mapped[str] = mapped_column(String(320))
    name: Mapped[str] = mapped_column(String(200), default="")
    # First user from a new email domain becomes the org's admin (can manage settings,
    # API keys, and other members); everyone after that joins as a member.
    role: Mapped[str] = mapped_column(String(20), default="member")
    # Google's stable per-account identifier, set on first OAuth login.
    google_sub: Mapped[Optional[str]] = mapped_column(String(255), unique=True, index=True, nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=_utcnow)
    last_login_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)

    organization: Mapped["Organization"] = relationship(back_populates="users")


class OrgSettings(Base):
    """Per-organization equivalent of the old global Settings singleton: each org
    brings its own LLM provider/API key and optional Jira/Confluence credentials."""

    __tablename__ = "org_settings"

    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), primary_key=True)

    # LLM/Jira/Confluence credentials are encrypted at rest (see app.db.crypto) —
    # transparent to every other part of the app, which still just sees plain strings.
    openai_api_key: Mapped[str] = mapped_column(EncryptedString, default="")
    openai_base_url: Mapped[str] = mapped_column(String(500), default="https://api.openai.com/v1")
    openai_model: Mapped[str] = mapped_column(String(200), default="gpt-4o")

    jira_base_url: Mapped[str] = mapped_column(String(500), default="")
    jira_email: Mapped[str] = mapped_column(String(320), default="")
    jira_api_token: Mapped[str] = mapped_column(EncryptedString, default="")

    confluence_base_url: Mapped[str] = mapped_column(String(500), default="")
    confluence_email: Mapped[str] = mapped_column(String(320), default="")
    confluence_api_token: Mapped[str] = mapped_column(EncryptedString, default="")

    organization: Mapped["Organization"] = relationship(back_populates="settings")


class ApiKey(Base):
    """A long-lived credential an org can use to call the API from their own
    tools/CI, instead of (or alongside) interactive browser login."""

    __tablename__ = "api_keys"

    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    created_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    # Only a salted hash is stored — the raw key is shown once at creation time, like
    # GitHub/Stripe API keys, and can never be retrieved again afterward.
    key_hash: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    prefix: Mapped[str] = mapped_column(String(12))  # shown in the UI so admins can tell keys apart
    created_at: Mapped[datetime] = mapped_column(default=_utcnow)
    last_used_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)

    organization: Mapped["Organization"] = relationship(back_populates="api_keys")


class Subscription(Base):
    """One org's Stripe subscription state. The Stripe dashboard/webhooks are the
    source of truth; this row is a local cache kept in sync via webhook events so
    access checks don't need to call Stripe's API on every request."""

    __tablename__ = "subscriptions"

    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), primary_key=True)
    stripe_customer_id: Mapped[Optional[str]] = mapped_column(String(255), unique=True, nullable=True)
    stripe_subscription_id: Mapped[Optional[str]] = mapped_column(String(255), unique=True, nullable=True)
    plan: Mapped[str] = mapped_column(String(50), default="free")
    # active | trialing | past_due | canceled | incomplete | inactive (no subscription yet)
    status: Mapped[str] = mapped_column(String(30), default="inactive")
    current_period_end: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    cancel_at_period_end: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=_utcnow, onupdate=_utcnow)

    organization: Mapped["Organization"] = relationship(back_populates="subscription")

    @property
    def is_active(self) -> bool:
        return self.status in ("active", "trialing")


class Run(Base):
    """One completed (or failed) generation run — the org-scoped, DB-backed
    replacement for the old shared runs_log.jsonl audit trail."""

    __tablename__ = "runs"
    __table_args__ = (Index("ix_runs_org_started", "org_id", "started_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)

    started_at: Mapped[datetime] = mapped_column(index=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    title: Mapped[str] = mapped_column(String(500), default="")
    source_type: Mapped[str] = mapped_column(String(200), default="")
    model: Mapped[str] = mapped_column(String(200), default="")

    test_scenarios: Mapped[int] = mapped_column(default=0)
    test_cases: Mapped[int] = mapped_column(default=0)
    duplicates_skipped: Mapped[int] = mapped_column(default=0)

    status: Mapped[str] = mapped_column(String(20), default="done")
    error: Mapped[Optional[str]] = mapped_column(String(2000), nullable=True)

    tokens: Mapped[int] = mapped_column(default=0)
    prompt_tokens: Mapped[int] = mapped_column(default=0)
    completion_tokens: Mapped[int] = mapped_column(default=0)
    tokens_estimated: Mapped[bool] = mapped_column(default=False)
    llm_calls: Mapped[int] = mapped_column(default=0)

    organization: Mapped["Organization"] = relationship(back_populates="runs")


class LlmCallUsage(Base):
    """One raw LLM API call's token usage, org-scoped — the DB-backed replacement
    for the old shared usage_log.jsonl."""

    __tablename__ = "llm_call_usage"
    __table_args__ = (Index("ix_usage_org_timestamp", "org_id", "timestamp"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    timestamp: Mapped[datetime] = mapped_column(index=True)
    model: Mapped[str] = mapped_column(String(200), default="")
    prompt_tokens: Mapped[int] = mapped_column(default=0)
    completion_tokens: Mapped[int] = mapped_column(default=0)
    total_tokens: Mapped[int] = mapped_column(default=0)
    estimated: Mapped[bool] = mapped_column(default=False)


class GenerationJob(Base):
    """Durable record of a background generation job's status/progress log, so job
    polling/access-control survives a server restart (or a different worker process
    handling the HTTP request than the one that started the job) — the actual
    deliverable content stays on disk as the existing output/{job_id}/* artifact
    files; this table only tracks lightweight status, not the heavy payload."""

    __tablename__ = "generation_jobs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    org_id: Mapped[Optional[int]] = mapped_column(ForeignKey("organizations.id"), nullable=True, index=True)
    user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="running")  # running | done | error
    error: Mapped[Optional[str]] = mapped_column(String(2000), nullable=True)
    # JSON-encoded list[str] of progress messages, in order.
    messages_json: Mapped[str] = mapped_column(Text, default="[]")
    created_at: Mapped[datetime] = mapped_column(default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=_utcnow, onupdate=_utcnow)
