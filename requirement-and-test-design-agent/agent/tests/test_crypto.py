from __future__ import annotations

import os

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy import text as sql_text
from sqlalchemy.orm import sessionmaker

from app.db import crypto
from app.db.base import Base
from app.db.models import Organization, OrgSettings


@pytest.fixture(autouse=True)
def isolated_encryption_key(monkeypatch, tmp_path):
    """Every test gets its own encryption key so tests never depend on (or
    pollute) a developer's real output/.encryption_key file."""
    monkeypatch.setenv("APP_ENCRYPTION_KEY_FILE", str(tmp_path / ".encryption_key"))
    monkeypatch.delenv("APP_ENCRYPTION_KEY", raising=False)
    crypto.reset_fernet_cache_for_tests()
    yield
    crypto.reset_fernet_cache_for_tests()


def test_round_trips_through_encrypt_and_decrypt():
    fernet = crypto._get_fernet()
    encrypted = fernet.encrypt(b"super-secret-api-key")
    assert fernet.decrypt(encrypted) == b"super-secret-api-key"


def test_encrypted_string_stores_ciphertext_not_plaintext_in_raw_db_column():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine)
    session = SessionLocal()

    org = Organization(name="Acme")
    session.add(org)
    session.flush()
    settings_row = OrgSettings(org_id=org.id, openai_api_key="sk-plaintext-secret-123")
    session.add(settings_row)
    session.commit()

    raw = session.execute(
        sql_text("SELECT openai_api_key FROM org_settings WHERE org_id = :oid"), {"oid": org.id}
    ).scalar_one()
    assert raw != "sk-plaintext-secret-123"
    assert "sk-plaintext-secret-123" not in raw

    session.expire_all()
    reloaded = session.scalar(select(OrgSettings).where(OrgSettings.org_id == org.id))
    assert reloaded.openai_api_key == "sk-plaintext-secret-123"


def test_encrypted_string_falls_back_to_legacy_plaintext_on_read():
    """Rows saved before encryption was introduced must still load correctly —
    not crash — so upgrading a live deployment doesn't break existing settings."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine)
    session = SessionLocal()

    org = Organization(name="Acme")
    session.add(org)
    session.flush()
    # Bypass the ORM/TypeDecorator to simulate a legacy plaintext row already in the DB.
    # Python-side `default=""` only applies via the ORM, so this raw INSERT must supply
    # every NOT NULL column explicitly.
    session.execute(
        sql_text(
            "INSERT INTO org_settings "
            "(org_id, openai_api_key, openai_base_url, openai_model, "
            "jira_base_url, jira_email, jira_api_token, "
            "confluence_base_url, confluence_email, confluence_api_token) "
            "VALUES (:oid, :val, '', '', '', '', '', '', '', '')"
        ),
        {"oid": org.id, "val": "legacy-plaintext-value"},
    )
    session.commit()
    session.expire_all()

    reloaded = session.scalar(select(OrgSettings).where(OrgSettings.org_id == org.id))
    assert reloaded.openai_api_key == "legacy-plaintext-value"


def test_empty_string_is_not_encrypted_or_mangled():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine)
    session = SessionLocal()

    org = Organization(name="Acme")
    session.add(org)
    session.flush()
    session.add(OrgSettings(org_id=org.id, openai_api_key=""))
    session.commit()
    session.expire_all()

    reloaded = session.scalar(select(OrgSettings).where(OrgSettings.org_id == org.id))
    assert reloaded.openai_api_key == ""


def test_auto_generated_dev_key_persists_across_fernet_resets(tmp_path, monkeypatch):
    key_file = tmp_path / ".encryption_key"
    monkeypatch.setenv("APP_ENCRYPTION_KEY_FILE", str(key_file))
    monkeypatch.delenv("APP_ENCRYPTION_KEY", raising=False)
    crypto.reset_fernet_cache_for_tests()

    fernet1 = crypto._get_fernet()
    encrypted = fernet1.encrypt(b"data")
    assert key_file.exists()

    crypto.reset_fernet_cache_for_tests()
    fernet2 = crypto._get_fernet()
    assert fernet2.decrypt(encrypted) == b"data"


def test_reencrypt_legacy_org_secrets_migrates_plaintext_and_skips_already_encrypted():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine)
    session = SessionLocal()

    org_legacy = Organization(name="Legacy Co")
    org_fresh = Organization(name="Fresh Co")
    session.add_all([org_legacy, org_fresh])
    session.flush()

    # Legacy row: written via raw SQL to simulate pre-encryption data.
    session.execute(
        sql_text(
            "INSERT INTO org_settings "
            "(org_id, openai_api_key, openai_base_url, openai_model, "
            "jira_base_url, jira_email, jira_api_token, "
            "confluence_base_url, confluence_email, confluence_api_token) "
            "VALUES (:oid, 'plaintext-key', '', '', '', '', 'plaintext-token', '', '', '')"
        ),
        {"oid": org_legacy.id},
    )
    # Fresh row: written via the ORM, so it's already encrypted.
    session.add(OrgSettings(org_id=org_fresh.id, openai_api_key="already-fresh-key"))
    session.commit()

    migrated_count = crypto.reencrypt_legacy_org_secrets(session)
    assert migrated_count == 1  # only the legacy org needed migrating

    raw_legacy = session.execute(
        sql_text("SELECT openai_api_key, jira_api_token FROM org_settings WHERE org_id = :oid"), {"oid": org_legacy.id}
    ).fetchone()
    assert raw_legacy[0].startswith("gAAAAA")
    assert raw_legacy[1].startswith("gAAAAA")

    session.expire_all()
    reloaded = session.scalar(select(OrgSettings).where(OrgSettings.org_id == org_legacy.id))
    assert reloaded.openai_api_key == "plaintext-key"
    assert reloaded.jira_api_token == "plaintext-token"

    # Running it again should be a no-op (idempotent).
    assert crypto.reencrypt_legacy_org_secrets(session) == 0
