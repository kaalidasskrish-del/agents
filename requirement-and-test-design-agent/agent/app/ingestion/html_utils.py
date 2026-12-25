"""Lightweight HTML-to-text conversion shared by the Confluence and generic
link ingestion modules. Avoids pulling in a full HTML-parsing dependency for
what is ultimately best-effort plain-text extraction for LLM context.
"""
from __future__ import annotations

import html
import re

_SCRIPT_STYLE_RE = re.compile(r"<(script|style)[^>]*>.*?</\1>", re.IGNORECASE | re.DOTALL)
_BLOCK_TAGS_RE = re.compile(
    r"</?(p|br|div|li|tr|h[1-6]|table|ul|ol|blockquote)[^>]*>", re.IGNORECASE
)
_TAG_RE = re.compile(r"<[^>]+>")
_INLINE_WS_RE = re.compile(r"[ \t]+")
_BLANK_LINES_RE = re.compile(r"\n{3,}")


def html_to_text(raw_html: str) -> str:
    """Best-effort flatten of HTML/XHTML (e.g. Confluence storage format, or a
    fetched webpage) into readable plain text."""
    if not raw_html:
        return ""
    text = _SCRIPT_STYLE_RE.sub(" ", raw_html)
    text = _BLOCK_TAGS_RE.sub("\n", text)
    text = _TAG_RE.sub("", text)
    text = html.unescape(text)
    text = _INLINE_WS_RE.sub(" ", text)
    text = _BLANK_LINES_RE.sub("\n\n", text)
    return text.strip()
