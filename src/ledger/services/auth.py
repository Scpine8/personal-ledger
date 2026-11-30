import hashlib
import secrets
import time
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pyotp
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select
from sqlalchemy.orm import Session

from ledger.config import get_settings
from ledger.db.models import AuthSession, TotpFactor

_FACTOR_ID = "primary"


class AuthError(Exception):
    pass


class FactorKeyMissing(AuthError):
    pass


class AuthenticatorNotEnrolled(AuthError):
    pass


class InvalidCode(AuthError):
    pass


def _fernet() -> Fernet:
    raw = get_settings().factor_key.strip()
    if not raw:
        raise FactorKeyMissing("LEDGER_FACTOR_KEY is not set")
    try:
        return Fernet(raw.encode())
    except (ValueError, TypeError) as exc:
        raise FactorKeyMissing("LEDGER_FACTOR_KEY is not a Fernet key") from exc


def _encrypt(secret: str) -> str:
    return _fernet().encrypt(secret.encode()).decode()


def _decrypt(stored: str) -> str:
    try:
        return _fernet().decrypt(stored.encode()).decode()
    except InvalidToken as exc:
        raise FactorKeyMissing("LEDGER_FACTOR_KEY cannot read the enrolled authenticator") from exc


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def enroll_totp(db: Session, *, secret: str | None = None) -> str:
    """Store one authenticator secret and return the otpauth URI to scan once."""
    existing = db.scalar(select(TotpFactor).where(TotpFactor.id == _FACTOR_ID))
    if existing is not None:
        raise RuntimeError("An authenticator is already enrolled")
    chosen = secret or pyotp.random_base32()
    db.add(
        TotpFactor(
            id=_FACTOR_ID,
            secret_encrypted=_encrypt(chosen),
            last_accepted_step=None,
        )
    )
    db.flush()
    return pyotp.TOTP(chosen).provisioning_uri(name="ledger", issuer_name="Personal Ledger")


def _matching_step(secret: str, code: str) -> int | None:
    totp = pyotp.TOTP(secret)
    cleaned = code.strip()
    current = int(time.time()) // totp.interval
    for offset in (-1, 0, 1):
        step = current + offset
        expected = totp.generate_otp(step)
        if len(expected) != len(cleaned):
            continue
        if secrets.compare_digest(expected, cleaned):
            return step
    return None


def accept_code(db: Session, code: str) -> None:
    factor = db.scalar(select(TotpFactor).where(TotpFactor.id == _FACTOR_ID))
    if factor is None:
        raise AuthenticatorNotEnrolled("No authenticator is enrolled")
    step = _matching_step(_decrypt(factor.secret_encrypted), code)
    if step is None:
        raise InvalidCode("Invalid authenticator code")
    if factor.last_accepted_step is not None and step <= factor.last_accepted_step:
        raise InvalidCode("Invalid authenticator code")
    factor.last_accepted_step = step


def issue_session(db: Session, *, ttl: timedelta | None = None) -> tuple[str, datetime]:
    from ledger.services.db_lock import unlock_database

    token = secrets.token_urlsafe(32)
    lifetime = ttl if ttl is not None else timedelta(seconds=get_settings().session_ttl_seconds)
    expires_at = datetime.now(timezone.utc) + lifetime
    encrypted = unlock_database(db, expires_at=expires_at)
    db.add(
        AuthSession(
            id=str(uuid4()),
            token_hash=hash_token(token),
            reader_password_encrypted=encrypted,
            expires_at=expires_at,
        )
    )
    db.flush()
    return token, expires_at


def session_is_active(db: Session, token: str | None) -> bool:
    from ledger.services.db_lock import activate_reader_from_sessions, lock_database_if_idle

    if not token:
        return False
    row = db.scalar(select(AuthSession).where(AuthSession.token_hash == hash_token(token)))
    if row is None:
        return False
    expires_at = row.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at <= datetime.now(timezone.utc):
        db.delete(row)
        lock_database_if_idle(db)
        db.flush()
        return False
    return activate_reader_from_sessions(db)
