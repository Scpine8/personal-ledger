from collections.abc import Generator
from contextlib import contextmanager

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from ledger.config import get_settings
from ledger.db.models import Base

_engine: Engine | None = None
_SessionLocal: sessionmaker[Session] | None = None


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
    return "postgresql+psycopg://" + stripped[len(prefix):]


def _require_postgres(url: str) -> str:
    normalized = _normalize_database_url(url)
    if not normalized.startswith("postgresql+psycopg://"):
        raise RuntimeError("DATABASE_URL must be a Postgres URL")
    return normalized


def get_engine() -> Engine:
    global _engine, _SessionLocal
    if _engine is not None:
        return _engine

    settings = get_settings()
    url = _require_postgres(settings.database_url)
    _engine = create_engine(
        url,
        future=True,
        pool_pre_ping=True,
        pool_size=2,
        max_overflow=0,
        connect_args={"prepare_threshold": None},
    )
    _SessionLocal = sessionmaker(bind=_engine, autoflush=False, autocommit=False, future=True)
    return _engine


def reset_engine() -> None:
    global _engine, _SessionLocal
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _SessionLocal = None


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


def init_db() -> None:
    engine = get_engine()
    Base.metadata.create_all(engine)
    _ensure_account_columns(engine)


def get_session() -> Session:
    if _SessionLocal is None:
        get_engine()
    assert _SessionLocal is not None
    return _SessionLocal()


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
