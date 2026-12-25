from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.ingestion import confluence_client


class FakeResponse:
    def __init__(self, status_code: int, payload: dict | None = None, text: str = ""):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self.text = text or str(payload)

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, pages: dict):
        self.pages = pages

    def get(self, url, params=None):
        page_id = url.rsplit("/", 1)[-1]
        if page_id in self.pages:
            return FakeResponse(200, self.pages[page_id])
        return FakeResponse(404, {}, text="not found")


def _patch(monkeypatch, fake_session):
    monkeypatch.setattr(
        confluence_client,
        "settings",
        SimpleNamespace(
            confluence_base_url="https://fake.atlassian.net/wiki",
            confluence_email="qa@fake.com",
            confluence_api_token="token",
            confluence_configured=True,
        ),
    )
    monkeypatch.setattr(confluence_client, "_session", lambda: fake_session)


@pytest.mark.parametrize(
    "identifier,expected",
    [
        ("12345", "12345"),
        ("https://fake.atlassian.net/wiki/spaces/QA/pages/67890/Login+Spec", "67890"),
        ("https://fake.atlassian.net/wiki/pages/viewpage.action?pageId=99999", "99999"),
        ("not-a-page", None),
    ],
)
def test_parse_page_id(identifier, expected):
    assert confluence_client.parse_page_id(identifier) == expected


def test_fetch_confluence_page_returns_title_space_and_flattened_text(monkeypatch):
    page_payload = {
        "title": "Login Spec",
        "space": {"key": "QA"},
        "body": {"storage": {"value": "<p>Users must log in with <b>email</b> and password.</p>"}},
    }
    fake_session = FakeSession({"12345": page_payload})
    _patch(monkeypatch, fake_session)

    page = confluence_client.fetch_confluence_page("12345")

    assert page.title == "Login Spec"
    assert page.space_key == "QA"
    assert "Users must log in with email and password." in page.text
    assert "Login Spec" in page.to_requirement_text()
    assert "Space: QA" in page.to_requirement_text()


def test_fetch_confluence_page_raises_on_request_failure(monkeypatch):
    fake_session = FakeSession({})
    _patch(monkeypatch, fake_session)

    with pytest.raises(confluence_client.ConfluenceRequestError):
        confluence_client.fetch_confluence_page("99999")


def test_fetch_confluence_page_raises_when_page_id_cannot_be_parsed(monkeypatch):
    fake_session = FakeSession({})
    _patch(monkeypatch, fake_session)

    with pytest.raises(confluence_client.ConfluenceRequestError):
        confluence_client.fetch_confluence_page("https://fake.atlassian.net/wiki/spaces/QA/overview")


def test_fetch_confluence_page_raises_when_not_configured(monkeypatch):
    monkeypatch.setattr(
        confluence_client,
        "settings",
        SimpleNamespace(confluence_base_url="", confluence_email="", confluence_api_token="", confluence_configured=False),
    )
    with pytest.raises(confluence_client.ConfluenceNotConfiguredError):
        confluence_client.fetch_confluence_page("12345")
