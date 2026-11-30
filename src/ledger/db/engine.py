from collections.abc import Generator
from contextlib import contextmanager

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from ledger.config import get_settings
from ledger.db.models import Base

_owner_engine: Engine | None = None
_OwnerSessionLocal: sessionmaker[Session] | None = None
_reader_engine: Engine | None = None
_ReaderSessionLocal: sessionmaker[Session] | None = None


def _normalize_database_url(url: str) -> str:
    """Neon copies a postgresql:// URL. SQLAlchemy needs the psycopg driver named."""
    stripped = url.strip()
    lowered = stripped.lower()
    if lowered.startswith("postgresql+psycopg://"):
        prefix = "postgresql+psycopg://"
    elif lowered.startswith("postgres://"):
        prefix = "postgres://"
    elif lowered.startswith("postgresql://"):
        prefix = "postgresql://"
    else:
        return stripped
    return "postgresql+psycopg://" + stripped[len(prefix) :]


def _require_postgres(url: str) -> str:
    normalized = _normalize_database_url(url)
    if not normalized.startswith("postgresql+psycopg://"):
        raise RuntimeError("LEDGER_OWNER_DATABASE_URL must be a Postgres URL")
    return normalized


def _make_engine(url: str) -> Engine:
    return create_engine(
        url,
        future=True,
        pool_pre_ping=True,
        pool_size=2,
        max_overflow=0,
        connect_args={"prepare_threshold": None},
    )


def get_owner_engine() -> Engine:
    global _owner_engine, _OwnerSessionLocal
    if _owner_engine is not None:
        return _owner_engine

    settings = get_settings()
    url = _require_postgres(settings.owner_database_url)
    _owner_engine = _make_engine(url)
    _OwnerSessionLocal = sessionmaker(
        bind=_owner_engine, autoflush=False, autocommit=False, future=True
    )
    return _owner_engine


def get_engine() -> Engine:
    """Owner engine (schema, TOTP, unlock). Prefer get_owner_engine in new code."""
    return get_owner_engine()


def configure_reader_engine(url: str) -> Engine:
    global _reader_engine, _ReaderSessionLocal
    dispose_reader_engine()
    _reader_engine = _make_engine(_require_postgres(url))
    _ReaderSessionLocal = sessionmaker(
        bind=_reader_engine, autoflush=False, autocommit=False, future=True
    )
    return _reader_engine


def dispose_reader_engine() -> None:
    global _reader_engine, _ReaderSessionLocal
    if _reader_engine is not None:
        _reader_engine.dispose()
    _reader_engine = None
    _ReaderSessionLocal = None


def get_reader_engine() -> Engine:
    if _reader_engine is None:
        raise RuntimeError("Database is locked")
    return _reader_engine


def reset_engine() -> None:
    global _owner_engine, _OwnerSessionLocal
    dispose_reader_engine()
    if _owner_engine is not None:
        _owner_engine.dispose()
    _owner_engine = None
    _OwnerSessionLocal = None


def _ensure_account_columns(engine: Engine) -> None:
    """create_all does not add columns to a table that already exists."""
    inspector = inspect(engine)
    if not inspector.has_table("accounts"):
        return
    names = {column["name"] for column in inspector.get_columns("accounts")}
    statements = []
    if "status" not in names:
        statements.append(
            "ALTER TABLE accounts ADD COLUMN status VARCHAR(32) NOT NULL DEFAULT 'open'"
        )
    if "closed_at" not in names:
        statements.append("ALTER TABLE accounts ADD COLUMN closed_at TIMESTAMP WITH TIME ZONE")
    if not statements:
        return
    with engine.begin() as connection:
        for statement in statements:
            connection.execute(text(statement))


def _ensure_session_columns(engine: Engine) -> None:
    inspector = inspect(engine)
    if not inspector.has_table("sessions"):
        return
    names = {column["name"] for column in inspector.get_columns("sessions")}
    if "reader_password_encrypted" in names:
        return
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE sessions ADD COLUMN reader_password_encrypted TEXT"))


def init_db() -> None:
    engine = get_owner_engine()
    Base.metadata.create_all(engine)
    _ensure_account_columns(engine)
    _ensure_session_columns(engine)


def get_session() -> Session:
    """Owner session."""
    if _OwnerSessionLocal is None:
        get_owner_engine()
    assert _OwnerSessionLocal is not None
    return _OwnerSessionLocal()


def get_reader_session() -> Session:
    if _ReaderSessionLocal is None:
        raise RuntimeError("Database is locked")
    return _ReaderSessionLocal()


@contextmanager
def session_scope() -> Generator[Session, None, None]:
    session = get_session()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


@contextmanager
def reader_session_scope() -> Generator[Session, None, None]:
    session = get_reader_session()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
