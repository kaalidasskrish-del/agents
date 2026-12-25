"""Resolves which Organization a newly-logged-in user belongs to, based on their
email address.

Company/Workspace email domains (e.g. "acme.com") group coworkers into one
shared organization automatically — matching how Slack/Notion-style "sign in
with your org email" onboarding works. Public email providers (gmail.com,
outlook.com, etc.) must NOT be grouped this way — every personal-email user
gets their own private, single-person organization instead.
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from app.db.models import Organization, User
from app.db.repository import create_user, get_or_create_organization_by_domain

# Not exhaustive, but covers the common public/free email providers people sign up
# with personally — anyone on one of these must NOT be auto-grouped with strangers
# who happen to share the same provider.
PUBLIC_EMAIL_DOMAINS = {
    "gmail.com", "googlemail.com", "yahoo.com", "ymail.com", "outlook.com", "hotmail.com",
    "live.com", "msn.com", "icloud.com", "me.com", "mac.com", "aol.com", "protonmail.com",
    "proton.me", "gmx.com", "zoho.com", "yandex.com", "mail.com",
}


def _domain_of(email: str) -> str:
    return email.strip().lower().rsplit("@", 1)[-1]


def resolve_or_create_user(session: Session, email: str, name: str, google_sub: str) -> User:
    """Finds the existing user for this Google account/email, or provisions a new
    user (and, if needed, a new organization) for a first-time login."""
    from app.db.repository import get_user_by_email, get_user_by_google_sub, touch_login

    existing = get_user_by_google_sub(session, google_sub) or get_user_by_email(session, email)
    if existing is not None:
        touch_login(session, existing)
        return existing

    domain = _domain_of(email)
    if domain in PUBLIC_EMAIL_DOMAINS:
        # Personal account: a private org of one, keyed uniquely so it never merges
        # with another personal-email user even if domains collide (domain=None,
        # looked up by owner instead — see get_or_create_personal_organization).
        org = Organization(name=f"{name or email}'s workspace", domain=None)
        session.add(org)
        session.flush()
        from app.db.models import OrgSettings

        session.add(OrgSettings(org_id=org.id))
    else:
        org = get_or_create_organization_by_domain(session, domain, name=domain)

    user = create_user(session, org, email, name, google_sub=google_sub)
    return user
