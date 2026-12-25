"""Confluence integration: pulls a page's title + body text via the
Confluence Cloud REST API, for use as requirement context alongside or
instead of Jira/free text/uploaded documents.

Requires CONFLUENCE_BASE_URL, CONFLUENCE_EMAIL, and CONFLUENCE_API_TOKEN —
these default to the Jira credentials if Confluence lives on the same
Atlassian Cloud site and no separate override is set.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional
from urllib.parse import parse_qs, urlparse

import re

import requests

from app.config import settings
from app.ingestion.attachment_utils import AttachmentContent, extract_text_from_attachment_bytes
from app.ingestion.html_utils import html_to_text
from app.request_context import current_org_credentials


def _effective_confluence_base_url() -> str:
    creds = current_org_credentials()
    return creds.confluence_base_url if creds else settings.confluence_base_url


def _effective_confluence_email() -> str:
    creds = current_org_credentials()
    return creds.confluence_email if creds else settings.confluence_email


def _effective_confluence_api_token() -> str:
    creds = current_org_credentials()
    return creds.confluence_api_token if creds else settings.confluence_api_token


def _effective_confluence_configured() -> bool:
    return bool(_effective_confluence_base_url() and _effective_confluence_email() and _effective_confluence_api_token())


class ConfluenceNotConfiguredError(RuntimeError):
    pass


class ConfluenceRequestError(RuntimeError):
    pass


@dataclass
class ConfluencePageContent:
    page_id: str
    title: str
    space_key: str
    text: str

    def to_requirement_text(self) -> str:
        lines = [f"Confluence page: {self.title}"]
        if self.space_key:
            lines.append(f"Space: {self.space_key}")
        lines += ["", self.text or "(page has no body content)"]
        return "\n".join(lines)


_PAGE_ID_PATH_RE = re.compile(r"/pages/(\d+)")


def parse_page_id(identifier: str) -> Optional[str]:
    """Extracts a numeric Confluence page ID from a page URL, or returns the
    identifier unchanged if it already looks like a bare page ID."""
    identifier = identifier.strip()
    if identifier.isdigit():
        return identifier
    parsed = urlparse(identifier)
    match = _PAGE_ID_PATH_RE.search(parsed.path)
    if match:
        return match.group(1)
    query_id = parse_qs(parsed.query).get("pageId")
    if query_id:
        return query_id[0]
    return None


def _session() -> requests.Session:
    if not _effective_confluence_configured():
        raise ConfluenceNotConfiguredError(
            "Confluence is not configured. Set CONFLUENCE_BASE_URL, CONFLUENCE_EMAIL, and "
            "CONFLUENCE_API_TOKEN (or JIRA_EMAIL/JIRA_API_TOKEN if on the same Atlassian site) "
            "in your .env file."
        )
    s = requests.Session()
    s.auth = (_effective_confluence_email(), _effective_confluence_api_token())
    s.headers.update({"Accept": "application/json"})
    return s


def fetch_confluence_page(identifier: str) -> ConfluencePageContent:
    """Fetches a Confluence page's title + body text, given either a full page
    URL (e.g. .../wiki/spaces/SPACE/pages/12345/Title) or a bare page ID."""
    page_id = parse_page_id(identifier)
    if not page_id:
        raise ConfluenceRequestError(
            f"Could not determine a Confluence page ID from '{identifier}'. Pass a page URL "
            "(e.g. https://yoursite.atlassian.net/wiki/spaces/SPACE/pages/12345/Title) or a bare page ID."
        )
    session = _session()
    url = f"{_effective_confluence_base_url().rstrip('/')}/rest/api/content/{page_id}"
    resp = session.get(url, params={"expand": "body.storage,space"})
    if resp.status_code != 200:
        raise ConfluenceRequestError(
            f"Confluence request for page {page_id} failed: {resp.status_code} {resp.text[:300]}"
        )
    data = resp.json()
    storage_html = data.get("body", {}).get("storage", {}).get("value", "")
    return ConfluencePageContent(
        page_id=page_id,
        title=data.get("title", ""),
        space_key=data.get("space", {}).get("key", ""),
        text=html_to_text(storage_html),
    )


def _confluence_site_root() -> str:
    """Confluence attachment download links are relative to the site root, not the
    `/wiki`-suffixed REST base URL — strip a trailing `/wiki` if present."""
    base = _effective_confluence_base_url().rstrip("/")
    return base[: -len("/wiki")] if base.endswith("/wiki") else base


def fetch_page_attachments(identifier: str) -> List[AttachmentContent]:
    """Downloads and extracts text from a Confluence page's file attachments
    (PDF/DOCX/xlsx/csv/txt/image). Off by default in the pipeline — callers opt in
    explicitly. Unsupported attachment types are returned with `text=None` so callers
    can report what was skipped instead of silently dropping them."""
    page_id = parse_page_id(identifier)
    if not page_id:
        raise ConfluenceRequestError(
            f"Could not determine a Confluence page ID from '{identifier}'. Pass a page URL "
            "(e.g. https://yoursite.atlassian.net/wiki/spaces/SPACE/pages/12345/Title) or a bare page ID."
        )
    session = _session()
    url = f"{_effective_confluence_base_url().rstrip('/')}/rest/api/content/{page_id}/child/attachment"
    resp = session.get(url, params={"limit": 50})
    if resp.status_code != 200:
        raise ConfluenceRequestError(
            f"Confluence attachment list for page {page_id} failed: {resp.status_code} {resp.text[:300]}"
        )
    results: List[AttachmentContent] = []
    for item in resp.json().get("results", []):
        filename = item.get("title", "attachment")
        download_path = item.get("_links", {}).get("download")
        if not download_path:
            continue
        download_url = download_path if download_path.startswith("http") else _confluence_site_root() + download_path
        att_resp = session.get(download_url)
        if att_resp.status_code != 200:
            results.append(AttachmentContent(filename=filename, text=None))
            continue
        results.append(AttachmentContent(filename=filename, text=extract_text_from_attachment_bytes(filename, att_resp.content)))
    return results
