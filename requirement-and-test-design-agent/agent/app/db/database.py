"""Database engine/session setup. Defaults to a local SQLite file for zero-setup
development; set DATABASE_URL to a postgresql:// connection string to switch to
real multi-tenant Postgres in production — no other code changes needed.
"""
from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./output/app.db")

_connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}
engine = create_engine(DATABASE_URL, connect_args=_connect_args, future=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)


def init_db() -> None:
    """Creates all tables that don't already exist, then encrypts any leftover
    legacy-plaintext org secrets. Safe to call on every startup."""
    from app.db import models  # noqa: F401  (ensures models are registered on Base.metadata)
    from app.db.base import Base
    from app.db.crypto import reencrypt_legacy_org_secrets

    if DATABASE_URL.startswith("sqlite"):
        os.makedirs(os.path.dirname(DATABASE_URL.replace("sqlite:///", "")) or ".", exist_ok=True)
    Base.metadata.create_all(bind=engine)

    session = SessionLocal()
    try:
        reencrypt_legacy_org_secrets(session)
    finally:
        session.close()


@contextmanager
def session_scope() -> Iterator[Session]:
    """Provides a transactional session; commits on success, rolls back on error."""
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_session() -> Iterator[Session]:
    """FastAPI dependency: yields a session, committing on success."""
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
