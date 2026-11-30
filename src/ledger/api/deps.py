from collections.abc import Generator

from fastapi import Depends, Header, HTTPException, status
from sqlalchemy.orm import Session

from ledger.db.engine import get_reader_session, get_session
from ledger.providers.base import FinanceProvider
from ledger.providers.factory import get_provider
from ledger.services.auth import session_is_active


def owner_session() -> Generator[Session, None, None]:
    session = get_session()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def db_session() -> Generator[Session, None, None]:
    """Ledger data session. Requires a prior unlock (require_api_key or unlock path)."""
    try:
        session = get_reader_session()
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def require_api_key(
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    session: Session = Depends(owner_session),
) -> None:
    if not session_is_active(session, x_api_key):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing API key",
        )


def provider() -> FinanceProvider:
    return get_provider()
