from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.ingestion import requirement_builder as rb


def test_raises_when_no_source_provided():
    with pytest.raises(rb.NoRequirementSourceError):
        rb.build_combined_requirement()


def test_single_text_source_matches_legacy_behavior():
    requirement = rb.build_combined_requirement(text="Users should log in with email and password.")
    assert requirement.text == "Users should log in with email and password."
    assert requirement.source_type == "Text"
    assert requirement.related_jira_keys == []


def test_single_file_source_labels_with_filename(tmp_path):
    doc = tmp_path / "spec.txt"
    doc.write_text("Upload a driver license.", encoding="utf-8")

    requirement = rb.build_combined_requirement(file_paths=[doc])

    assert "Upload a driver license." in requirement.text
    assert requirement.source_type == "Document (spec.txt)"


def test_single_jira_source_matches_legacy_behavior(monkeypatch):
    fake_hierarchy = SimpleNamespace(
        to_requirement_text=lambda: "Jira requirement text",
        primary=SimpleNamespace(issue_type="Story", summary="Login story"),
        ancestors=[],
        siblings=[],
        all_keys=["PROJ-1"],
    )
    monkeypatch.setattr(rb, "fetch_jira_hierarchy", lambda key, max_siblings=None: fake_hierarchy)

    requirement = rb.build_combined_requirement(jira_key="PROJ-1")

    assert requirement.text == "Jira requirement text"
    assert requirement.source_type == "Jira (Story)"
    assert requirement.title == "Login story"
    assert requirement.related_jira_keys == ["PROJ-1"]


def test_jira_attachments_are_not_fetched_by_default(monkeypatch):
    fake_hierarchy = SimpleNamespace(
        to_requirement_text=lambda: "Jira requirement text",
        primary=SimpleNamespace(issue_type="Story", summary="Login story"),
        ancestors=[],
        siblings=[],
        all_keys=["PROJ-1"],
    )
    monkeypatch.setattr(rb, "fetch_jira_hierarchy", lambda key, max_siblings=None: fake_hierarchy)

    def _should_not_be_called(hierarchy):
        raise AssertionError("fetch_hierarchy_attachments should not be called unless explicitly enabled")

    monkeypatch.setattr(rb, "fetch_hierarchy_attachments", _should_not_be_called)

    requirement = rb.build_combined_requirement(jira_key="PROJ-1")

    assert requirement.text == "Jira requirement text"


def test_jira_attachments_included_when_explicitly_enabled(monkeypatch):
    fake_hierarchy = SimpleNamespace(
        to_requirement_text=lambda: "Jira requirement text",
        primary=SimpleNamespace(issue_type="Story", summary="Login story"),
        ancestors=[],
        siblings=[],
        all_keys=["PROJ-1"],
    )
    monkeypatch.setattr(rb, "fetch_jira_hierarchy", lambda key, max_siblings=None: fake_hierarchy)
    monkeypatch.setattr(
        rb,
        "fetch_hierarchy_attachments",
        lambda hierarchy: {"PROJ-1": [SimpleNamespace(filename="spec.pdf", text="Attached PDF content.")]},
    )

    requirement = rb.build_combined_requirement(jira_key="PROJ-1", include_jira_attachments=True)

    assert "Attached PDF content." in requirement.text


def test_jira_attachments_fetched_from_ancestors_and_siblings_too(monkeypatch):
    """A business doc attached to a parent Epic, or to a sibling card under the same
    parent, must still surface when generating from a child Story/Task — not just when
    generating from the issue it's actually attached to."""
    fake_epic = SimpleNamespace(key="EPIC-1")
    fake_sibling = SimpleNamespace(key="SIB-1")
    fake_hierarchy = SimpleNamespace(
        to_requirement_text=lambda: "Jira requirement text",
        primary=SimpleNamespace(issue_type="Task", summary="Child task"),
        ancestors=[fake_epic],
        siblings=[fake_sibling],
        all_keys=["PROJ-1", "EPIC-1", "SIB-1"],
    )
    monkeypatch.setattr(rb, "fetch_jira_hierarchy", lambda key, max_siblings=None: fake_hierarchy)

    received_hierarchy = []

    def _fake_fetch_hierarchy_attachments(hierarchy):
        received_hierarchy.append(hierarchy)
        return {
            "EPIC-1": [SimpleNamespace(filename="business_rules.pdf", text="Points expire after 18 months.")],
            "SIB-1": [SimpleNamespace(filename="sibling_spec.pdf", text="Retry backoff is 250ms base delay.")],
        }

    monkeypatch.setattr(rb, "fetch_hierarchy_attachments", _fake_fetch_hierarchy_attachments)

    requirement = rb.build_combined_requirement(jira_key="PROJ-1", include_jira_attachments=True)

    assert "Points expire after 18 months." in requirement.text
    assert "Retry backoff is 250ms base delay." in requirement.text
    assert received_hierarchy == [fake_hierarchy]


def test_confluence_attachments_are_not_fetched_by_default(monkeypatch):
    fake_page = SimpleNamespace(title="Login Spec", space_key="QA", to_requirement_text=lambda: "Confluence body text")
    monkeypatch.setattr(rb, "fetch_confluence_page", lambda identifier: fake_page)

    def _should_not_be_called(identifier):
        raise AssertionError("fetch_page_attachments should not be called unless explicitly enabled")

    monkeypatch.setattr(rb, "fetch_page_attachments", _should_not_be_called)

    requirement = rb.build_combined_requirement(confluence_page="12345")

    assert "Confluence body text" in requirement.text


def test_confluence_attachments_included_when_explicitly_enabled(monkeypatch):
    fake_page = SimpleNamespace(title="Login Spec", space_key="QA", to_requirement_text=lambda: "Confluence body text")
    monkeypatch.setattr(rb, "fetch_confluence_page", lambda identifier: fake_page)
    monkeypatch.setattr(
        rb,
        "fetch_page_attachments",
        lambda identifier: [SimpleNamespace(filename="notes.docx", text="Attached DOCX content.")],
    )

    requirement = rb.build_combined_requirement(confluence_page="12345", include_confluence_attachments=True)

    assert "Attached DOCX content." in requirement.text


def test_single_confluence_source(monkeypatch):
    fake_page = SimpleNamespace(
        title="Login Spec",
        space_key="QA",
        to_requirement_text=lambda: "Confluence body text",
    )
    monkeypatch.setattr(rb, "fetch_confluence_page", lambda identifier: fake_page)

    requirement = rb.build_combined_requirement(confluence_page="12345")

    assert "Confluence body text" in requirement.text
    assert requirement.source_type == "Confluence (QA)"
    assert requirement.title == "Login Spec"


def test_single_link_source(monkeypatch):
    monkeypatch.setattr(rb, "fetch_text_from_url", lambda url, timeout=30.0: "Scraped page text")

    requirement = rb.build_combined_requirement(link="https://example.com/spec")

    assert "Scraped page text" in requirement.text
    assert requirement.source_type == "Link"


def test_combining_multiple_sources_labels_as_combined(monkeypatch, tmp_path):
    fake_hierarchy = SimpleNamespace(
        to_requirement_text=lambda: "Jira requirement text",
        primary=SimpleNamespace(issue_type="Story", summary="Login story"),
        ancestors=[],
        siblings=[],
        all_keys=["PROJ-1"],
    )
    monkeypatch.setattr(rb, "fetch_jira_hierarchy", lambda key, max_siblings=None: fake_hierarchy)

    doc = tmp_path / "notes.docx"
    doc.write_text("placeholder", encoding="utf-8")
    monkeypatch.setattr(rb, "extract_text", lambda path: "Extra notes from doc")

    requirement = rb.build_combined_requirement(
        jira_key="PROJ-1",
        file_paths=[doc],
        text="Also consider SSO users.",
    )

    assert "Jira requirement text" in requirement.text
    assert "Extra notes from doc" in requirement.text
    assert "Also consider SSO users." in requirement.text
    assert requirement.source_type == "Combined (Jira (Story) + Document (notes.docx) + Text)"
    assert requirement.related_jira_keys == ["PROJ-1"]


def test_progress_callback_is_invoked(monkeypatch):
    messages = []
    monkeypatch.setattr(rb, "fetch_text_from_url", lambda url, timeout=30.0: "page text")

    rb.build_combined_requirement(link="https://example.com/spec", on_progress=messages.append)

    assert any("Fetching linked content" in m for m in messages)
