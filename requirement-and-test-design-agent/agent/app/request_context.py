"""Per-request credential override, for the multi-tenant web app: lets a single
request temporarily use one organization's Jira/Confluence credentials instead
of the global `.env`-configured singleton, without any risk of one org's
credentials leaking into a concurrent request for a different org.

Safe because it's only ever set/reset around synchronous code running in the
same request-handling context (never across a spawned background thread).
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Iterator, Optional


@dataclass
class OrgCredentials:
    jira_base_url: str = ""
    jira_email: str = ""
    jira_api_token: str = ""
    confluence_base_url: str = ""
    confluence_email: str = ""
    confluence_api_token: str = ""


_org_credentials: ContextVar[Optional[OrgCredentials]] = ContextVar("org_credentials", default=None)


@contextmanager
def use_org_credentials(creds: OrgCredentials) -> Iterator[None]:
    token = _org_credentials.set(creds)
    try:
        yield
    finally:
        _org_credentials.reset(token)


def current_org_credentials() -> Optional[OrgCredentials]:
    return _org_credentials.get()
