"""Shared helper for downloading and extracting text from file attachments
(Jira issue attachments, Confluence page attachments), reusing the same
format support as directly uploaded files.
"""
from __future__ import annotations

import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from app.ingestion.file_parser import SUPPORTED_EXTENSIONS, UnsupportedFileTypeError, extract_text


@dataclass
class AttachmentContent:
    filename: str
    text: Optional[str]  # None if the attachment's type isn't supported / couldn't be read


def extract_text_from_attachment_bytes(filename: str, content: bytes) -> Optional[str]:
    """Returns extracted text for a supported attachment type, or None if the
    attachment's type isn't supported / extraction failed (caller should skip it
    and note it, rather than failing the whole requirement build)."""
    suffix = Path(filename).suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        return None
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        tmp.write(content)
        tmp_path = Path(tmp.name)
    try:
        return extract_text(tmp_path)
    except UnsupportedFileTypeError:
        return None
    finally:
        tmp_path.unlink(missing_ok=True)
