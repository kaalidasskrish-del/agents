"""Fetches a generic URL and extracts plain text from it, for use as
requirement context. A direct link to a document (pdf/docx/xlsx/csv/txt/image,
detected by extension or Content-Type) is parsed with the same logic as an
uploaded file; anything else is treated as a webpage and its visible text is
extracted.
"""
from __future__ import annotations

import tempfile
from pathlib import Path
from urllib.parse import urlparse

import requests

from app.ingestion.file_parser import SUPPORTED_EXTENSIONS, extract_text
from app.ingestion.html_utils import html_to_text

_CONTENT_TYPE_TO_SUFFIX = {
    "application/pdf": ".pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "application/vnd.ms-excel": ".xls",
    "text/csv": ".csv",
    "text/plain": ".txt",
    "image/png": ".png",
    "image/jpeg": ".jpg",
}


class LinkFetchError(RuntimeError):
    pass


def fetch_text_from_url(url: str, timeout: float = 30.0) -> str:
    """Downloads `url` and extracts text from it (document or webpage)."""
    try:
        resp = requests.get(url, timeout=timeout, headers={"User-Agent": "ai-qa-test-design-agent/1.0"})
    except requests.RequestException as exc:
        raise LinkFetchError(f"Could not fetch '{url}': {exc}") from exc
    if resp.status_code != 200:
        raise LinkFetchError(f"Fetching '{url}' failed: HTTP {resp.status_code}")

    suffix = Path(urlparse(url).path).suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        content_type = resp.headers.get("Content-Type", "").split(";")[0].strip().lower()
        suffix = _CONTENT_TYPE_TO_SUFFIX.get(content_type, "")

    if suffix in SUPPORTED_EXTENSIONS:
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
            tmp.write(resp.content)
            tmp_path = Path(tmp.name)
        try:
            return extract_text(tmp_path)
        finally:
            tmp_path.unlink(missing_ok=True)

    return html_to_text(resp.text)
