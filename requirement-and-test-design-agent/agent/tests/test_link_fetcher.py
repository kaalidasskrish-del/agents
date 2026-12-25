from __future__ import annotations

import pytest

from app.ingestion import link_fetcher


class FakeResponse:
    def __init__(self, status_code: int, content: bytes = b"", text: str = "", headers: dict | None = None):
        self.status_code = status_code
        self.content = content
        self.text = text
        self.headers = headers or {}


def test_fetch_text_from_url_treats_html_response_as_webpage(monkeypatch):
    def fake_get(url, timeout=None, headers=None):
        return FakeResponse(200, text="<html><body><p>Upload a <b>driver license</b>.</p></body></html>", headers={"Content-Type": "text/html; charset=utf-8"})

    monkeypatch.setattr(link_fetcher.requests, "get", fake_get)
    text = link_fetcher.fetch_text_from_url("https://example.com/requirements")
    assert "Upload a driver license." in text


def test_fetch_text_from_url_parses_direct_document_link_by_extension(monkeypatch):
    def fake_get(url, timeout=None, headers=None):
        return FakeResponse(200, content=b"col1,col2\nval1,val2\n", headers={"Content-Type": "application/octet-stream"})

    monkeypatch.setattr(link_fetcher.requests, "get", fake_get)
    text = link_fetcher.fetch_text_from_url("https://example.com/requirements.csv")
    assert "col1,col2" in text


def test_fetch_text_from_url_parses_direct_document_link_by_content_type(monkeypatch):
    def fake_get(url, timeout=None, headers=None):
        return FakeResponse(200, content=b"a,b\n1,2\n", headers={"Content-Type": "text/csv"})

    monkeypatch.setattr(link_fetcher.requests, "get", fake_get)
    text = link_fetcher.fetch_text_from_url("https://example.com/download?id=1")
    assert "a,b" in text


def test_fetch_text_from_url_raises_on_http_error(monkeypatch):
    def fake_get(url, timeout=None, headers=None):
        return FakeResponse(404)

    monkeypatch.setattr(link_fetcher.requests, "get", fake_get)
    with pytest.raises(link_fetcher.LinkFetchError):
        link_fetcher.fetch_text_from_url("https://example.com/missing")


def test_fetch_text_from_url_raises_on_network_error(monkeypatch):
    def fake_get(url, timeout=None, headers=None):
        raise link_fetcher.requests.RequestException("boom")

    monkeypatch.setattr(link_fetcher.requests, "get", fake_get)
    with pytest.raises(link_fetcher.LinkFetchError):
        link_fetcher.fetch_text_from_url("https://example.com/unreachable")
