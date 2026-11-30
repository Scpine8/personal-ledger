from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from ledger.api.deps import owner_session
from ledger.schemas import SessionRequest, SessionResponse
from ledger.services.auth import (
    AuthenticatorNotEnrolled,
    FactorKeyMissing,
    InvalidCode,
    accept_code,
    issue_session,
)
from ledger.services.db_lock import ReaderRoleError

router = APIRouter(prefix="/v1", tags=["session"])


@router.post("/session", response_model=SessionResponse)
def create_session(
    body: SessionRequest,
    db: Session = Depends(owner_session),
) -> SessionResponse:
    try:
        accept_code(db, body.code)
        token, expires_at = issue_session(db)
    except InvalidCode as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc
    except (AuthenticatorNotEnrolled, FactorKeyMissing, ReaderRoleError) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    return SessionResponse(api_key=token, expires_at=expires_at)
