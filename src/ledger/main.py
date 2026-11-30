import sys

import uvicorn

from ledger.config import get_settings


def run() -> None:
    settings = get_settings()
    uvicorn.run(
        "ledger.api.app:app",
        host=settings.host,
        port=settings.port,
        reload=False,
    )


def enroll_totp() -> None:
    from ledger.db.engine import init_db, session_scope
    from ledger.services.auth import FactorKeyMissing, enroll_totp as store_totp

    try:
        init_db()
        with session_scope() as db:
            print(store_totp(db))
    except (FactorKeyMissing, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from exc


def init_reader_role_cmd() -> None:
    from ledger.db.engine import init_db
    from ledger.services.db_lock import ReaderRoleError, init_reader_role

    try:
        init_db()
        role = init_reader_role()
        print(f"Role {role} is ready (NOLOGIN until an authenticator code unlocks it).")
    except (ReaderRoleError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from exc


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == "enroll-totp":
        enroll_totp()
        return
    if len(sys.argv) > 1 and sys.argv[1] == "init-reader-role":
        init_reader_role_cmd()
        return
    run()


if __name__ == "__main__":
    main()
