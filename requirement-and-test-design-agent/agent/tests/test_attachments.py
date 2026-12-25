from __future__ import annotations

from types import SimpleNamespace

from app.ingestion import confluence_client, jira_client


class FakeResponse:
    def __init__(self, status_code: int, payload: dict | None = None, content: bytes = b"", text: str = ""):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self.content = content
        self.text = text or str(payload)

    def json(self):
        return self._payload


class FakeJiraSession:
    def __init__(self, issue_payload: dict, downloads: dict):
        self.issue_payload = issue_payload
        self.downloads = downloads

    def get(self, url, params=None):
        if url in self.downloads:
            return FakeResponse(200, content=self.downloads[url])
        return FakeResponse(200, self.issue_payload)


def test_fetch_issue_attachments_extracts_supported_and_skips_unsupported(monkeypatch):
    issue_payload = {
        "key": "PROJ-1",
        "fields": {
            "attachment": [
                {"filename": "notes.txt", "content": "https://fake.atlassian.net/attachments/1"},
                {"filename": "archive.zip", "content": "https://fake.atlassian.net/attachments/2"},
            ]
        },
    }
    downloads = {
        "https://fake.atlassian.net/attachments/1": b"Important requirement detail.",
        "https://fake.atlassian.net/attachments/2": b"binary-zip-bytes",
    }
    fake_session = FakeJiraSession(issue_payload, downloads)
    monkeypatch.setattr(jira_client, "settings", SimpleNamespace(jira_base_url="https://fake.atlassian.net"))
    monkeypatch.setattr(jira_client, "_session", lambda: fake_session)

    results = jira_client.fetch_issue_attachments("PROJ-1")

    assert len(results) == 2
    txt_result = next(r for r in results if r.filename == "notes.txt")
    zip_result = next(r for r in results if r.filename == "archive.zip")
    assert txt_result.text == "Important requirement detail."
    assert zip_result.text is None


class FakeConfluenceSession:
    def __init__(self, attachment_list: dict, downloads: dict):
        self.attachment_list = attachment_list
        self.downloads = downloads

    def get(self, url, params=None):
        if url.endswith("/child/attachment"):
            return FakeResponse(200, self.attachment_list)
        if url in self.downloads:
            return FakeResponse(200, content=self.downloads[url])
        return FakeResponse(404, {}, text="not found")


def test_fetch_page_attachments_extracts_supported_and_skips_unsupported(monkeypatch):
    attachment_list = {
        "results": [
            {"title": "spec.txt", "_links": {"download": "/download/attachments/123/spec.txt"}},
            {"title": "archive.zip", "_links": {"download": "/download/attachments/123/archive.zip"}},
            {"title": "missing.txt", "_links": {"download": "/download/attachments/123/missing.txt"}},
        ]
    }
    downloads = {
        "https://fake.atlassian.net/download/attachments/123/spec.txt": b"Spec file content.",
        "https://fake.atlassian.net/download/attachments/123/archive.zip": b"binary-zip-bytes",
    }
    fake_session = FakeConfluenceSession(attachment_list, downloads)
    monkeypatch.setattr(
        confluence_client,
        "settings",
        SimpleNamespace(confluence_base_url="https://fake.atlassian.net/wiki"),
    )
    monkeypatch.setattr(confluence_client, "_session", lambda: fake_session)

    results = confluence_client.fetch_page_attachments("123")

    assert next(r for r in results if r.filename == "spec.txt").text == "Spec file content."
    # unsupported extension -> extraction skipped (text=None)
    assert next(r for r in results if r.filename == "archive.zip").text is None
    # download 404s -> recorded as unreadable (text=None)
    assert next(r for r in results if r.filename == "missing.txt").text is None
