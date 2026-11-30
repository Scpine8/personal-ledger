"""Enable and disable the ledger_reader Postgres role around a TOTP unlock."""

from __future__ import annotations

import re
import secrets
from datetime import datetime, timezone
from urllib.parse import quote, urlparse, urlunparse

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from ledger.config import get_settings
from ledger.db.engine import (
    configure_reader_engine,
    dispose_reader_engine,
    get_owner_engine,
)
from ledger.db.models import AuthSession
from ledger.services.auth import _encrypt

_ROLE_RE = re.compile(r"^[a-z_][a-z0-9_]*$")


class DatabaseLocked(Exception):
    pass


class ReaderRoleError(Exception):
    pass


def _role_name() -> str:
    role = get_settings().reader_role.strip().lower()
    if not _ROLE_RE.fullmatch(role):
        raise ReaderRoleError(f"Invalid reader role name: {role!r}")
    return role


def _owner_postgres_url() -> str:
    from ledger.db.engine import _require_postgres

    return _require_postgres(get_settings().owner_database_url)


def reader_database_url(password: str) -> str:
    """Same host and database as the owner URL, as ledger_reader with this password."""
    raw = _owner_postgres_url()
    # urlparse needs a standard scheme
    parsed = urlparse(raw.replace("postgresql+psycopg://", "postgresql://", 1))
    host = parsed.hostname or ""
    if not host:
        raise ReaderRoleError("Owner database URL is missing a host")
    port = f":{parsed.port}" if parsed.port else ""
    database = (parsed.path or "/").lstrip("/") or "neondb"
    query = f"?{parsed.query}" if parsed.query else ""
    user = _role_name()
    return (
        f"postgresql+psycopg://{quote(user, safe='')}:{quote(password, safe='')}"
        f"@{host}{port}/{database}{query}"
    )


def _expires_at(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _active_sessions(db: Session) -> list[AuthSession]:
    now = datetime.now(timezone.utc)
    rows = list(db.scalars(select(AuthSession)).all())
    return [row for row in rows if _expires_at(row.expires_at) > now]


def _sql_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def enable_reader_role(password: str) -> None:
    role = _role_name()
    # Postgres does not accept bound parameters for ROLE passwords.
    statement = f"ALTER ROLE {role} LOGIN PASSWORD {_sql_literal(password)}"
    with get_owner_engine().begin() as connection:
        connection.execute(text(statement))


def disable_reader_role() -> None:
    role = _role_name()
    try:
        with get_owner_engine().begin() as connection:
            connection.execute(text(f"ALTER ROLE {role} NOLOGIN"))
    finally:
        dispose_reader_engine()


def lock_database_if_idle(db: Session) -> None:
    if _active_sessions(db):
        return
    disable_reader_role()


def unlock_database(db: Session, *, expires_at: datetime) -> str:
    """Turn on ledger_reader, sync the password onto every live session, open the reader pool."""
    password = secrets.token_urlsafe(32)
    enable_reader_role(password)
    encrypted = _encrypt(password)
    for row in _active_sessions(db):
        row.reader_password_encrypted = encrypted
    configure_reader_engine(reader_database_url(password))
    return encrypted


def activate_reader_from_sessions(db: Session) -> bool:
    """Configure the reader pool from a live session, or lock and return False."""
    active = sorted(_active_sessions(db), key=lambda row: _expires_at(row.expires_at), reverse=True)
    for row in active:
        if not row.reader_password_encrypted:
            continue
        from ledger.services.auth import _decrypt

        password = _decrypt(row.reader_password_encrypted)
        configure_reader_engine(reader_database_url(password))
        return True
    lock_database_if_idle(db)
    return False


def init_reader_role() -> str:
    """Create ledger_reader (NOLOGIN) and grant rights on current ledger tables."""
    role = _role_name()
    owner_url = _owner_postgres_url()
    parsed = urlparse(owner_url.replace("postgresql+psycopg://", "postgresql://", 1))
    database = (parsed.path or "/").lstrip("/") or "neondb"
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", database):
        raise ReaderRoleError(f"Unsafe database name: {database!r}")

    engine = get_owner_engine()
    with engine.begin() as connection:
        connection.execute(
            text(
                f"""
                DO $$ BEGIN
                    CREATE ROLE {role} NOLOGIN;
                EXCEPTION WHEN duplicate_object THEN
                    NULL;
                END $$;
                """
            )
        )
        connection.execute(text(f"ALTER ROLE {role} NOLOGIN"))
        connection.execute(text(f"GRANT CONNECT ON DATABASE {database} TO {role}"))
        connection.execute(text(f"GRANT USAGE ON SCHEMA public TO {role}"))
        connection.execute(
            text(
                f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {role}"
            )
        )
        connection.execute(
            text(f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {role}")
        )
        connection.execute(
            text(
                f"ALTER DEFAULT PRIVILEGES IN SCHEMA public "
                f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {role}"
            )
        )
        connection.execute(
            text(
                f"ALTER DEFAULT PRIVILEGES IN SCHEMA public "
                f"GRANT USAGE, SELECT ON SEQUENCES TO {role}"
            )
        )
    return role
