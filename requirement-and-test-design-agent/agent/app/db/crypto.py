"""Transparent encryption-at-rest for secret columns (org LLM/Jira/Confluence
credentials) stored in the multi-tenant database.

Uses Fernet (AES-128-CBC + HMAC) symmetric encryption, keyed by APP_ENCRYPTION_KEY.
If that env var isn't set, a key is auto-generated on first use and persisted to
output/.encryption_key so data stays decryptable across restarts in dev — but this
is NOT suitable for production (the key must come from a real secret store there,
so it survives host/disk loss independently of the app's local filesystem).
"""
from __future__ import annotations

import logging
import os
import threading
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.types import Text, TypeDecorator

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_fernet: Fernet | None = None


def _dev_key_file() -> Path:
    return Path(os.getenv("APP_ENCRYPTION_KEY_FILE", "output/.encryption_key"))


def _load_or_create_dev_key() -> bytes:
    key_file = _dev_key_file()
    if key_file.exists():
        return key_file.read_bytes().strip()
    key = Fernet.generate_key()
    key_file.parent.mkdir(parents=True, exist_ok=True)
    key_file.write_bytes(key)
    logger.warning(
        "APP_ENCRYPTION_KEY not set — auto-generated a dev-only encryption key at %s. "
        "Set APP_ENCRYPTION_KEY explicitly (from a real secret store) before deploying to production.",
        key_file,
    )
    return key


def _get_fernet() -> Fernet:
    global _fernet
    if _fernet is None:
        with _lock:
            if _fernet is None:
                env_key = os.getenv("APP_ENCRYPTION_KEY", "").strip()
                key = env_key.encode() if env_key else _load_or_create_dev_key()
                _fernet = Fernet(key)
    return _fernet


def reset_fernet_cache_for_tests() -> None:
    """Test-only hook: forces the next _get_fernet() call to re-read the key."""
    global _fernet
    _fernet = None


class EncryptedString(TypeDecorator):
    """A Text column that's transparently encrypted at rest (Text, not a fixed-length
    String, since Fernet ciphertext runs ~35% longer than the plaintext it wraps and
    fixed-length VARCHARs are enforced by Postgres, unlike SQLite). Reads of
    pre-encryption legacy plaintext values fall back to returning them as-is
    (rather than raising) so upgrading an existing deployment doesn't break
    previously-saved credentials; the next save re-encrypts them properly."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if not value:
            return value
        return _get_fernet().encrypt(value.encode()).decode()

    def process_result_value(self, value, dialect):
        if not value:
            return value
        try:
            return _get_fernet().decrypt(value.encode()).decode()
        except (InvalidToken, ValueError):
            return value


_ENCRYPTED_ORG_SETTINGS_COLUMNS = ("openai_api_key", "jira_api_token", "confluence_api_token")


def _looks_encrypted(value: str) -> bool:
    try:
        _get_fernet().decrypt(value.encode())
        return True
    except (InvalidToken, ValueError):
        return False


def reencrypt_legacy_org_secrets(session) -> int:
    """One-time, idempotent upgrade pass: re-persists any org_settings secret column
    still stored as legacy plaintext (from before encryption-at-rest was introduced)
    so it's encrypted immediately, rather than waiting on that org's next incidental
    settings save. Safe to call on every startup — already-encrypted/empty values are
    left untouched and cost just one cheap SELECT when there's nothing to do."""
    from sqlalchemy import text as sql_text

    column_list = ", ".join(("org_id",) + _ENCRYPTED_ORG_SETTINGS_COLUMNS)
    rows = session.execute(sql_text(f"SELECT {column_list} FROM org_settings")).fetchall()

    migrated = 0
    for row in rows:
        org_id = row[0]
        updates = {}
        for col, value in zip(_ENCRYPTED_ORG_SETTINGS_COLUMNS, row[1:]):
            if value and not _looks_encrypted(value):
                updates[col] = _get_fernet().encrypt(value.encode()).decode()
        if updates:
            set_clause = ", ".join(f"{col} = :{col}" for col in updates)
            session.execute(
                sql_text(f"UPDATE org_settings SET {set_clause} WHERE org_id = :org_id"),
                {**updates, "org_id": org_id},
            )
            migrated += 1
    if migrated:
        session.commit()
        logger.info("Encrypted %d org(s)' previously-plaintext secret(s) at rest.", migrated)
    return migrated
