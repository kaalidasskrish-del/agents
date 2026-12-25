"""Combines any subset of free text, uploaded documents, a Jira issue, a
Confluence page, and a generic link into a single RequirementInput — so a
requirement can be built from one source or any mix of them. Jira (and
Confluence) are purely optional; a user who doesn't want to connect either
can still generate test cases from just text/files/a link.
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable, List, Optional

from app.ingestion.confluence_client import fetch_confluence_page, fetch_page_attachments
from app.ingestion.file_parser import extract_text
from app.ingestion.jira_client import fetch_hierarchy_attachments, fetch_jira_hierarchy
from app.ingestion.link_fetcher import fetch_text_from_url
from app.pipeline.context import RequirementInput


class NoRequirementSourceError(ValueError):
    pass


def build_combined_requirement(
    *,
    text: Optional[str] = None,
    file_paths: Optional[List[Path]] = None,
    jira_key: Optional[str] = None,
    confluence_page: Optional[str] = None,
    link: Optional[str] = None,
    title: Optional[str] = None,
    jira_max_siblings: Optional[int] = None,
    include_jira_attachments: bool = False,
    include_confluence_attachments: bool = False,
    on_progress: Optional[Callable[[str], None]] = None,
) -> RequirementInput:
    """Fetches/extracts whichever sources are provided and combines them into
    one RequirementInput. Raises NoRequirementSourceError if none are given.

    When exactly one source is provided, behavior/labeling matches using that
    source alone (e.g. source_type "Text", or "Document (<name>)"). When more
    than one is combined, each is labeled with a section header and
    source_type becomes "Combined (A + B + ...)".
    """
    file_paths = list(file_paths or [])
    text = (text or "").strip()

    if not any([text, file_paths, jira_key, confluence_page, link]):
        raise NoRequirementSourceError(
            "Provide at least one of: text, file(s), a Jira issue, a Confluence page, or a link."
        )

    def notify(message: str) -> None:
        if on_progress:
            on_progress(message)

    sections: List[str] = []
    source_labels: List[str] = []
    related_jira_keys: List[str] = []
    resolved_title = title

    if jira_key:
        notify(f"Fetching Jira issue {jira_key} and its parent/sibling context...")
        hierarchy = fetch_jira_hierarchy(jira_key, max_siblings=jira_max_siblings)
        notify(f"  Found {len(hierarchy.ancestors)} parent(s) and {len(hierarchy.siblings)} sibling issue(s).")
        sections.append(hierarchy.to_requirement_text())
        source_labels.append(f"Jira ({hierarchy.primary.issue_type})")
        related_jira_keys = hierarchy.all_keys
        resolved_title = resolved_title or hierarchy.primary.summary
        if include_jira_attachments:
            # Business docs may be attached at the Epic/parent level, or on any sibling
            # card under the same parent, rather than on the specific issue being worked —
            # so pull attachments from the primary issue, every ancestor, AND every sibling.
            notify(f"  Reading attached file(s) across {jira_key} and its parent/sibling issues...")
            for source_key, attachments in fetch_hierarchy_attachments(hierarchy).items():
                for att in attachments:
                    if att.text:
                        sections.append(f"=== Jira Attachment: {att.filename} (from {source_key}) ===\n{att.text}")
                    else:
                        notify(f"  Skipped unsupported/unreadable attachment: {att.filename} (from {source_key})")

    if confluence_page:
        notify(f"Fetching Confluence page {confluence_page}...")
        page = fetch_confluence_page(confluence_page)
        sections.append(f"=== Confluence Page: {page.title} ===\n{page.to_requirement_text()}")
        source_labels.append(f"Confluence ({page.space_key or page.title})")
        resolved_title = resolved_title or page.title
        if include_confluence_attachments:
            notify(f"  Reading attached file(s) on {page.title}...")
            for att in fetch_page_attachments(confluence_page):
                if att.text:
                    sections.append(f"=== Confluence Attachment: {att.filename} ===\n{att.text}")
                else:
                    notify(f"  Skipped unsupported/unreadable attachment: {att.filename}")

    for path in file_paths:
        path = Path(path)
        notify(f"Extracting text from {path.name}...")
        extracted = extract_text(path)
        sections.append(f"=== Uploaded Document: {path.name} ===\n{extracted}")
        source_labels.append(f"Document ({path.name})")

    if link:
        notify(f"Fetching linked content from {link}...")
        extracted = fetch_text_from_url(link)
        sections.append(f"=== Linked Content: {link} ===\n{extracted}")
        source_labels.append("Link")

    if text:
        if sections:
            sections.append(f"=== Additional Notes ===\n{text}")
        else:
            sections.append(text)
        source_labels.append("Text")

    combined_text = "\n\n".join(sections)
    source_type = source_labels[0] if len(source_labels) == 1 else "Combined (" + " + ".join(source_labels) + ")"

    return RequirementInput(
        text=combined_text,
        source_type=source_type,
        title=resolved_title or "",
        related_jira_keys=related_jira_keys,
    )
